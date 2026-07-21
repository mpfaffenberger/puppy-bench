"""Language-ecosystem registry: detection, images, install, test discovery.

Ref: docs/03-sandbox.md and issue #24.

Each ecosystem answers five questions behind one small interface:

1. Is this workspace mine, and via which package manager / lockfile?
2. Which runtime version should the sandbox pin?
3. What base image and dependency-install command build the env?
4. What is the conventional test command (when CI reveals nothing)?
5. How do we coax JUnit XML out of that test run?

Detection precedence is Python-first (v1 behavior preserved), then Node,
Go, Rust; polyglot repos resolve to the first match. Ecosystems without a
native JUnit emitter simply return the command unchanged - the test runner
synthesizes a suite-level record from the exit code.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar


class EnvBuildError(RuntimeError):
    """Environment construction failed - reject and resample the instance."""


@dataclass(frozen=True)
class EnvSpec:
    language: str  # python | node | go | rust
    package_manager: str
    runtime_version: str
    lockfile: str | None  # workspace-relative path used for cache keying


_CI_DIR = Path(".github") / "workflows"


def _ci_version(workspace: Path, key: str) -> str | None:
    """Search CI workflows for e.g. ``python-version: "3.12"``."""
    ci_dir = workspace / _CI_DIR
    if not ci_dir.is_dir():
        return None
    pattern = re.compile(rf"{key}:\s*[\"']?(\d+(?:\.\d+)?)")
    for wf in sorted(ci_dir.glob("*.y*ml")):
        m = pattern.search(wf.read_text(errors="ignore"))
        if m:
            return m.group(1)
    return None


class Ecosystem(ABC):
    language: ClassVar[str]
    default_version: ClassVar[str]
    #: CI workflow ``run:`` line that looks like this ecosystem's test call
    test_line_re: ClassVar[re.Pattern[str]]

    @abstractmethod
    def detect(self, workspace: Path) -> tuple[str, str | None] | None:
        """Return (package_manager, lockfile) or None if not this ecosystem."""

    @abstractmethod
    def detect_version(self, workspace: Path) -> str: ...

    @abstractmethod
    def base_image(self, version: str) -> str: ...

    @abstractmethod
    def install_command(self, spec: EnvSpec) -> str: ...

    @abstractmethod
    def fallback_test_command(self, workspace: Path) -> list[str]: ...

    def junit_wrap(self, command: list[str], junit_path: str) -> list[str]:
        """Default: no native JUnit - runner synthesizes from exit code."""
        return command

    def strip_ci_noise(self, cmd: str) -> str:
        """Remove CI-only flags (coverage upload etc.) from a test line."""
        return cmd

    def spec(self, workspace: Path) -> EnvSpec | None:
        detected = self.detect(workspace)
        if detected is None:
            return None
        manager, lockfile = detected
        return EnvSpec(
            language=self.language,
            package_manager=manager,
            runtime_version=self.detect_version(workspace),
            lockfile=lockfile,
        )


# -- Python ---------------------------------------------------------------

_PY_REQ_RE = re.compile(r"requires-python\s*=\s*[\"']([^\"']+)[\"']")
_PY_VER_RE = re.compile(r"(3\.\d{1,2})")

_PY_INSTALL = {
    # NOTE: deps must land in the SYSTEM python and the project must be an
    # editable install: at runtime the host workspace is volume-mounted over
    # /workspace, shadowing anything (e.g. a .venv) created there at build
    # time. Editable finder hooks point back at /workspace, which resolves
    # to the mounted tree - exactly what we want.
    # Dev/test dependency groups matter: pytest plugins (asyncio, django,
    # freezegun...) usually live there, and a suite that can't import its
    # plugins dies before writing JUnit. Fall back progressively for older
    # uv lockfiles that don't support the newer export flags.
    "uv": (
        "pip install uv"
        " && (uv export --frozen --no-hashes --no-emit-project"
        " --all-extras --all-groups -o /tmp/uv-req.txt"
        " || uv export --frozen --no-hashes --no-emit-project"
        " --all-extras -o /tmp/uv-req.txt"
        " || uv export --frozen --no-hashes --no-emit-project"
        " -o /tmp/uv-req.txt || true)"
        " && (uv pip install --system -r /tmp/uv-req.txt || true)"
        " && uv pip install --system -e . || true"
    ),
    "poetry": (
        "pip install poetry && poetry config virtualenvs.create false"
        " && poetry install --no-interaction || true"
    ),
    "pipenv": "pip install pipenv && pipenv install --system --deploy || true",
    # pip tolerates unknown extras (warns, proceeds), so speculatively
    # requesting common test-extra names is safe and often decisive.
    "pip": (
        "pip install -r {lockfile}"
        " && (pip install -e '.[test,tests,testing,dev]' || pip install -e . || true)"
    ),
    "bare": "pip install -e '.[test,tests,testing,dev]' || pip install -e . || true",
}


class PythonEcosystem(Ecosystem):
    language = "python"
    default_version = "3.12"
    test_line_re = re.compile(r"run:\s*\|?\s*(.*\bpytest\b[^\n]*)")

    _LOCKFILES = [("uv.lock", "uv"), ("poetry.lock", "poetry"), ("Pipfile.lock", "pipenv")]

    def detect(self, workspace: Path) -> tuple[str, str | None] | None:
        for lockfile, manager in self._LOCKFILES:
            if (workspace / lockfile).exists():
                return manager, lockfile
        reqs = sorted(p.name for p in workspace.glob("requirements*.txt"))
        if reqs:
            return "pip", reqs[0]
        if (workspace / "pyproject.toml").exists():
            return "bare", "pyproject.toml"
        return None

    def detect_version(self, workspace: Path) -> str:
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
        return _ci_version(workspace, "python-version") or self.default_version

    def base_image(self, version: str) -> str:
        return f"python:{version}-slim"

    def install_command(self, spec: EnvSpec) -> str:
        install = _PY_INSTALL[spec.package_manager].format(lockfile=spec.lockfile)
        # `git`: dynamic-versioning build backends (setuptools-scm,
        # hatch-vcs, uv-dynamic-versioning) need it at install time.
        # `less`: CI runners ship it; pager-dependent suites (e.g. click)
        # legitimately assume it exists. Slim base images have neither.
        return (
            "apt-get update && "
            "apt-get install -y --no-install-recommends git less && "
            "rm -rf /var/lib/apt/lists/* && "
            f"pip install --no-cache-dir pytest && {install}"
        )

    def fallback_test_command(self, workspace: Path) -> list[str]:
        for probe in ("tests", "test"):
            if (workspace / probe).is_dir():
                return ["python", "-m", "pytest", probe]
        return ["python", "-m", "pytest"]

    def junit_wrap(self, command: list[str], junit_path: str) -> list[str]:
        # no:cacheprovider - referee runs must not leave .pytest_cache
        # droppings in the workspace (a "someone already ran the tests"
        # tell for the Solver, and churn-stat noise).
        extra = f"--junitxml={junit_path} -p no:cacheprovider"
        if command[:2] == ["sh", "-c"]:
            return ["sh", "-c", f"{command[2]} {extra}"]
        return [*command, *extra.split()]

    def strip_ci_noise(self, cmd: str) -> str:
        cmd = re.sub(r"--cov\S*", "", cmd).strip()
        # Runtime package-manager wrappers create a fresh venv inside the
        # test container, bypassing the dependencies deliberately installed
        # into the image. Run pytest with the image's system Python instead.
        return re.sub(
            r"\b(?:uv|poetry|pipenv)\s+run\s+pytest\b",
            "python -m pytest",
            cmd,
        )


# -- Node / TypeScript ----------------------------------------------------

_NODE_ENGINE_RE = re.compile(r"\"node\"\s*:\s*\"[^0-9]*(\d+)")

_NODE_INSTALL = {
    "npm": "npm ci || npm install",
    "yarn": "corepack enable && (yarn install --frozen-lockfile || yarn install)",
    "pnpm": "corepack enable && (pnpm install --frozen-lockfile || pnpm install)",
}


class NodeEcosystem(Ecosystem):
    language = "node"
    default_version = "20"
    test_line_re = re.compile(
        r"run:\s*\|?\s*((?:npm|yarn|pnpm|npx)\s[^\n]*\btest\b[^\n]*"
        r"|[^\n]*\b(?:vitest|jest)\b[^\n]*)"
    )

    _LOCKFILES = [
        ("package-lock.json", "npm"),
        ("yarn.lock", "yarn"),
        ("pnpm-lock.yaml", "pnpm"),
    ]

    def detect(self, workspace: Path) -> tuple[str, str | None] | None:
        for lockfile, manager in self._LOCKFILES:
            if (workspace / lockfile).exists():
                return manager, lockfile
        if (workspace / "package.json").exists():
            return "npm", "package.json"
        return None

    def detect_version(self, workspace: Path) -> str:
        nvmrc = workspace / ".nvmrc"
        if nvmrc.exists():
            m = re.search(r"(\d+)", nvmrc.read_text())
            if m:
                return m.group(1)
        package_json = workspace / "package.json"
        if package_json.exists():
            m = _NODE_ENGINE_RE.search(package_json.read_text(errors="ignore"))
            if m:
                return m.group(1)
        ci = _ci_version(workspace, "node-version")
        return ci.split(".")[0] if ci else self.default_version

    def base_image(self, version: str) -> str:
        return f"node:{version}-slim"

    def install_command(self, spec: EnvSpec) -> str:
        return _NODE_INSTALL[spec.package_manager]

    def _test_script(self, workspace: Path) -> str:
        package_json = workspace / "package.json"
        if not package_json.exists():
            return ""
        try:
            scripts = json.loads(package_json.read_text(errors="ignore")).get("scripts", {})
        except json.JSONDecodeError:
            return ""
        return scripts.get("test", "")

    def fallback_test_command(self, workspace: Path) -> list[str]:
        script = self._test_script(workspace)
        if "vitest" in script:
            return ["sh", "-c", "npx vitest run"]
        if script:
            return ["sh", "-c", "npm test --silent"]
        return ["sh", "-c", "npx vitest run || npm test --silent"]

    def junit_wrap(self, command: list[str], junit_path: str) -> list[str]:
        # vitest ships a junit reporter; everything else falls back to the
        # runner's exit-code synthesis.
        if command[:2] == ["sh", "-c"] and "vitest" in command[2]:
            return ["sh", "-c", f"{command[2]} --reporter=junit --outputFile={junit_path}"]
        return command


# -- Go -------------------------------------------------------------------

_GO_DIRECTIVE_RE = re.compile(r"^go\s+(\d+\.\d+)", re.MULTILINE)


class GoEcosystem(Ecosystem):
    language = "go"
    default_version = "1.22"
    test_line_re = re.compile(r"run:\s*\|?\s*([^\n]*\bgo test\b[^\n]*)")

    def detect(self, workspace: Path) -> tuple[str, str | None] | None:
        if not (workspace / "go.mod").exists():
            return None
        lockfile = "go.sum" if (workspace / "go.sum").exists() else "go.mod"
        return "gomod", lockfile

    def detect_version(self, workspace: Path) -> str:
        m = _GO_DIRECTIVE_RE.search((workspace / "go.mod").read_text(errors="ignore"))
        if m:
            return m.group(1)
        return _ci_version(workspace, "go-version") or self.default_version

    def base_image(self, version: str) -> str:
        return f"golang:{version}"

    def install_command(self, spec: EnvSpec) -> str:
        # gotestsum gives us JUnit XML; /go/bin is already on PATH.
        return (
            "go mod download && go install gotest.tools/gotestsum@latest"
            " && go build ./... || true"
        )

    def fallback_test_command(self, workspace: Path) -> list[str]:
        return ["sh", "-c", "go test ./..."]

    def junit_wrap(self, command: list[str], junit_path: str) -> list[str]:
        # If gotestsum failed to install, plain `go test` keeps the exit code
        # honest and the runner synthesizes a suite-level record.
        return ["sh", "-c", f"gotestsum --junitfile {junit_path} ./... || go test ./..."]


# -- Rust -----------------------------------------------------------------

_RUST_CHANNEL_RE = re.compile(r"channel\s*=\s*\"(\d+\.\d+(?:\.\d+)?)\"")


class RustEcosystem(Ecosystem):
    language = "rust"
    default_version = "1.79"
    test_line_re = re.compile(r"run:\s*\|?\s*([^\n]*\bcargo\s+(?:nextest|test)\b[^\n]*)")

    def detect(self, workspace: Path) -> tuple[str, str | None] | None:
        if not (workspace / "Cargo.toml").exists():
            return None
        lockfile = "Cargo.lock" if (workspace / "Cargo.lock").exists() else "Cargo.toml"
        return "cargo", lockfile

    def detect_version(self, workspace: Path) -> str:
        toolchain_toml = workspace / "rust-toolchain.toml"
        if toolchain_toml.exists():
            m = _RUST_CHANNEL_RE.search(toolchain_toml.read_text(errors="ignore"))
            if m:
                return m.group(1)
        toolchain = workspace / "rust-toolchain"
        if toolchain.exists():
            m = re.search(r"(\d+\.\d+(?:\.\d+)?)", toolchain.read_text())
            if m:
                return m.group(1)
        return self.default_version

    def base_image(self, version: str) -> str:
        return f"rust:{version}-slim"

    def install_command(self, spec: EnvSpec) -> str:
        return "cargo fetch || true"

    def fallback_test_command(self, workspace: Path) -> list[str]:
        return ["sh", "-c", "cargo test --workspace"]
    # cargo has no native JUnit emitter -> inherited junit_wrap no-op; the
    # runner synthesizes a suite-level record from the exit code.


# -- registry -------------------------------------------------------------

ECOSYSTEMS: tuple[Ecosystem, ...] = (
    PythonEcosystem(),
    NodeEcosystem(),
    GoEcosystem(),
    RustEcosystem(),
)

_BY_LANGUAGE = {eco.language: eco for eco in ECOSYSTEMS}


def by_language(language: str) -> Ecosystem:
    try:
        return _BY_LANGUAGE[language]
    except KeyError:  # pragma: no cover - programming error, not data
        raise EnvBuildError(f"unknown ecosystem: {language}") from None


def detect_env(workspace: Path) -> EnvSpec:
    """Detect the workspace's primary ecosystem (Python-first precedence)."""
    for eco in ECOSYSTEMS:
        spec = eco.spec(workspace)
        if spec is not None:
            return spec
    raise EnvBuildError("no recognizable packaging metadata for any ecosystem")
