"""Per-instance Docker environments.

Ref: docs/03-sandbox.md and issues #5 / #24.

- Multi-ecosystem env detection (Python, Node/TS, Go, Rust) delegated to
  the `ecosystems` registry - Python-first precedence for polyglot repos
- Cached image builds keyed on lockfile hash + language + runtime version
- Non-root user, CPU/memory caps, per-phase wall-clock timeouts
- Fresh container per phase; network off except dependency install

This is the known effort sink: fail fast and let the caller resample rejected
instances (``EnvBuildError``).
"""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.sandbox.ecosystems import (
    EnvBuildError,
    EnvSpec,
    by_language,
    detect_env,
)

__all__ = [
    "ContainerResult",
    "EnvBuildError",
    "EnvSpec",
    "build_image",
    "detect_env",
    "image_tag",
    "render_dockerfile",
    "run_in_container",
]


def image_tag(spec: EnvSpec, workspace: Path) -> str:
    """Cache key: lockfile content + runtime version + install recipe.
    The recipe is part of the key so recipe fixes invalidate stale images."""
    content = b""
    if spec.lockfile:
        content = (workspace / spec.lockfile).read_bytes()
    recipe = by_language(spec.language).install_command(spec).encode()
    digest = hashlib.sha256(
        content + spec.runtime_version.encode() + recipe
    ).hexdigest()[:16]
    return (
        f"puppy-bench/env:{spec.language}-{spec.package_manager}"
        f"-{spec.runtime_version}-{digest}"
    )


# -- image build ----------------------------------------------------------

def render_dockerfile(spec: EnvSpec) -> str:
    eco = by_language(spec.language)
    return f"""\
FROM {eco.base_image(spec.runtime_version)}
RUN useradd --create-home bench
WORKDIR /workspace
COPY . /workspace
RUN {eco.install_command(spec)}
RUN chown -R bench:bench /workspace
USER bench
"""


def _run(args: list[str], timeout: int | None = None, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, **kwargs)


def _image_exists(tag: str) -> bool:
    return _run(["docker", "image", "inspect", tag]).returncode == 0


def build_image(workspace: Path, spec: EnvSpec | None = None) -> str:
    """Build (or reuse) the cached env image for a workspace."""
    spec = spec or detect_env(workspace)
    tag = image_tag(spec, workspace)
    if _image_exists(tag):
        return tag
    # Dockerfile lives OUTSIDE the build context: writing it into the
    # workspace would bake a branded file into the image's /workspace layer.
    with tempfile.TemporaryDirectory() as tmp:
        dockerfile = Path(tmp) / "Dockerfile"
        dockerfile.write_text(render_dockerfile(spec))
        proc = _run(
            ["docker", "build", "-q", "-t", tag, "-f", str(dockerfile), str(workspace)],
            timeout=1800,
        )
    if proc.returncode != 0:
        raise EnvBuildError(f"docker build failed: {proc.stderr[-2000:]}")
    return tag


# -- per-phase containers -------------------------------------------------

@dataclass
class ContainerResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False


def run_in_container(
    image: str,
    command: list[str],
    workspace: Path,
    *,
    network: bool = False,
    timeout_seconds: int = 1800,
    env: dict[str, str] | None = None,
) -> ContainerResult:
    """Run one command in a fresh container. Fresh container per phase
    prevents cross-phase contamination (docs/03-sandbox.md)."""
    args = [
        "docker", "run", "--rm",
        "--cpus", str(settings.container_cpus),
        "--memory", settings.container_memory,
        "--user", "bench",
        # resolve(): a relative host path would silently become a named
        # volume, mounting an EMPTY dir over /workspace.
        "-v", f"{workspace.resolve()}:/workspace",
        "-w", "/workspace",
    ]
    if not network:
        args += ["--network", "none"]
    for key, value in (env or {}).items():
        args += ["-e", f"{key}={value}"]
    args.append(image)
    args += command
    try:
        proc = _run(args, timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        return ContainerResult(
            exit_code=124,
            stdout=(
                (exc.stdout or b"").decode()
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            ),
            stderr="wall-clock timeout",
            timed_out=True,
        )
    return ContainerResult(proc.returncode, proc.stdout, proc.stderr)
