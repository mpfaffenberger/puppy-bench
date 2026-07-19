"""Per-instance Docker environments.

Ref: docs/03-sandbox.md and issue #5.

- Python-only env detection: uv.lock > poetry.lock > Pipfile.lock >
  requirements*.txt > bare pyproject.toml
- Python version detection: pyproject.toml requires-python > .python-version >
  CI workflow config > default
- Cached image builds keyed on lockfile hash
- Non-root user, CPU/memory caps, per-phase wall-clock timeouts
- Fresh container per phase; network off except dependency install

This is the known effort sink: fail fast and let the caller resample rejected
instances (``EnvBuildError``).
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from puppy_bench.config import settings

DEFAULT_PYTHON = "3.12"


class EnvBuildError(RuntimeError):
    """Environment construction failed - reject and resample the instance."""


@dataclass(frozen=True)
class EnvSpec:
    package_manager: str  # uv | poetry | pipenv | pip | bare
    python_version: str
    lockfile: str | None  # workspace-relative path used for cache keying


# -- detection (pure, unit-testable) --------------------------------------

_LOCKFILE_PRECEDENCE: list[tuple[str, str]] = [
    ("uv.lock", "uv"),
    ("poetry.lock", "poetry"),
    ("Pipfile.lock", "pipenv"),
]


def detect_package_manager(workspace: Path) -> tuple[str, str | None]:
    for lockfile, manager in _LOCKFILE_PRECEDENCE:
        if (workspace / lockfile).exists():
            return manager, lockfile
    reqs = sorted(p.name for p in workspace.glob("requirements*.txt"))
    if reqs:
        return "pip", reqs[0]
    if (workspace / "pyproject.toml").exists():
        return "bare", "pyproject.toml"
    raise EnvBuildError("no recognizable Python packaging metadata")


_PY_REQ_RE = re.compile(r"requires-python\s*=\s*[\"']([^\"']+)[\"']")
_PY_VER_RE = re.compile(r"(3\.\d{1,2})")


def detect_python_version(workspace: Path) -> str:
    pyproject = workspace / "pyproject.toml"
    if pyproject.exists():
        m = _PY_REQ_RE.search(pyproject.read_text(errors="ignore"))
        if m:
            v = _PY_VER_RE.search(m.group(1))
            if v:
                return v.group(1)
    version_file = workspace / ".python-version"
    if version_file.exists():
        v = _PY_VER_RE.search(version_file.read_text())
        if v:
            return v.group(1)
    ci_dir = workspace / ".github" / "workflows"
    if ci_dir.is_dir():
        for wf in ci_dir.glob("*.y*ml"):
            m = re.search(r"python-version:\s*[\"']?(3\.\d{1,2})", wf.read_text(errors="ignore"))
            if m:
                return m.group(1)
    return DEFAULT_PYTHON


def detect_env(workspace: Path) -> EnvSpec:
    manager, lockfile = detect_package_manager(workspace)
    return EnvSpec(
        package_manager=manager,
        python_version=detect_python_version(workspace),
        lockfile=lockfile,
    )


def image_tag(spec: EnvSpec, workspace: Path) -> str:
    """Cache key: lockfile content hash (or pyproject) + python version."""
    content = b""
    if spec.lockfile:
        content = (workspace / spec.lockfile).read_bytes()
    digest = hashlib.sha256(content + spec.python_version.encode()).hexdigest()[:16]
    return f"puppy-bench/env:{spec.package_manager}-{spec.python_version}-{digest}"


# -- image build ----------------------------------------------------------

_INSTALL_COMMANDS = {
    "uv": (
        "pip install uv && uv sync --frozen --no-install-project"
        " || uv pip install --system -e . || true"
    ),
    "poetry": (
        "pip install poetry && poetry config virtualenvs.create false"
        " && poetry install --no-interaction || true"
    ),
    "pipenv": "pip install pipenv && pipenv install --system --deploy || true",
    "pip": "pip install -r {lockfile} && pip install -e . || true",
    "bare": "pip install -e . || true",
}


def render_dockerfile(spec: EnvSpec) -> str:
    install = _INSTALL_COMMANDS[spec.package_manager].format(lockfile=spec.lockfile)
    return f"""\
FROM python:{spec.python_version}-slim
RUN useradd --create-home bench
WORKDIR /workspace
COPY . /workspace
RUN pip install --no-cache-dir pytest && {install}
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
    dockerfile = workspace / ".puppy-bench.Dockerfile"
    dockerfile.write_text(render_dockerfile(spec))
    try:
        proc = _run(
            ["docker", "build", "-q", "-t", tag, "-f", str(dockerfile), str(workspace)],
            timeout=1800,
        )
    finally:
        dockerfile.unlink(missing_ok=True)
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
        "-v", f"{workspace}:/workspace",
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
