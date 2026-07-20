"""Multi-ecosystem env detection + test discovery (issue #24)."""

from pathlib import Path

import pytest

from puppy_bench.sandbox import test_runner
from puppy_bench.sandbox.docker_env import image_tag, render_dockerfile
from puppy_bench.sandbox.ecosystems import EnvBuildError, detect_env
from puppy_bench.sandbox.test_runner import _with_junit, discover_test_command


def _touch(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return root


# -- detection ------------------------------------------------------------


def test_python_wins_precedence_in_polyglot_repo(tmp_path: Path):
    _touch(tmp_path, {"uv.lock": "", "package.json": "{}", "go.mod": "module m\n"})
    spec = detect_env(tmp_path)
    assert (spec.language, spec.package_manager) == ("python", "uv")


@pytest.mark.parametrize(
    ("lockfile", "manager"),
    [
        ("package-lock.json", "npm"),
        ("yarn.lock", "yarn"),
        ("pnpm-lock.yaml", "pnpm"),
    ],
)
def test_node_lockfile_precedence(tmp_path: Path, lockfile: str, manager: str):
    _touch(tmp_path, {lockfile: "", "package.json": "{}"})
    spec = detect_env(tmp_path)
    assert (spec.language, spec.package_manager, spec.lockfile) == (
        "node", manager, lockfile,
    )


def test_bare_package_json_defaults_to_npm(tmp_path: Path):
    _touch(tmp_path, {"package.json": "{}"})
    spec = detect_env(tmp_path)
    assert (spec.language, spec.package_manager) == ("node", "npm")


def test_go_detection_and_version_from_go_mod(tmp_path: Path):
    _touch(tmp_path, {"go.mod": "module example.com/m\n\ngo 1.23\n", "go.sum": ""})
    spec = detect_env(tmp_path)
    assert (spec.language, spec.package_manager, spec.lockfile) == (
        "go", "gomod", "go.sum",
    )
    assert spec.runtime_version == "1.23"


def test_rust_detection_and_toolchain_version(tmp_path: Path):
    _touch(
        tmp_path,
        {
            "Cargo.toml": "[package]\nname = \"m\"\n",
            "Cargo.lock": "",
            "rust-toolchain.toml": '[toolchain]\nchannel = "1.81"\n',
        },
    )
    spec = detect_env(tmp_path)
    assert (spec.language, spec.package_manager, spec.lockfile) == (
        "rust", "cargo", "Cargo.lock",
    )
    assert spec.runtime_version == "1.81"


def test_unrecognized_workspace_is_rejected(tmp_path: Path):
    with pytest.raises(EnvBuildError):
        detect_env(tmp_path)


# -- versions -------------------------------------------------------------


def test_node_version_from_nvmrc_beats_default(tmp_path: Path):
    _touch(tmp_path, {"package.json": "{}", ".nvmrc": "v22.4.0\n"})
    assert detect_env(tmp_path).runtime_version == "22"


def test_node_version_from_engines(tmp_path: Path):
    _touch(tmp_path, {"package.json": '{"engines": {"node": ">=18"}}'})
    assert detect_env(tmp_path).runtime_version == "18"


def test_node_version_default(tmp_path: Path):
    _touch(tmp_path, {"package.json": "{}"})
    assert detect_env(tmp_path).runtime_version == "20"


# -- images ---------------------------------------------------------------


def test_image_tag_includes_language(tmp_path: Path):
    _touch(tmp_path, {"go.mod": "module m\n\ngo 1.22\n"})
    spec = detect_env(tmp_path)
    assert image_tag(spec, tmp_path).startswith("puppy-bench/env:go-gomod-1.22-")


@pytest.mark.parametrize(
    ("files", "expected_from", "expected_install"),
    [
        ({"uv.lock": ""}, "FROM python:3.12-slim", "uv pip install --system -e ."),
        ({"package-lock.json": "", "package.json": "{}"}, "FROM node:20-slim", "npm ci"),
        ({"go.mod": "module m\n\ngo 1.22\n"}, "FROM golang:1.22", "gotestsum"),
        ({"Cargo.toml": "[package]\n"}, "FROM rust:1.79-slim", "cargo fetch"),
    ],
)
def test_render_dockerfile_per_ecosystem(
    tmp_path: Path, files: dict, expected_from: str, expected_install: str
):
    _touch(tmp_path, files)
    dockerfile = render_dockerfile(detect_env(tmp_path))
    assert dockerfile.startswith(expected_from)
    assert expected_install in dockerfile
    assert "USER bench" in dockerfile  # non-root invariant holds everywhere


# -- test discovery -------------------------------------------------------


def _ci(tmp_path: Path, line: str) -> None:
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(f"steps:\n  - run: {line}\n")


@pytest.mark.parametrize(
    ("language", "line"),
    [
        ("node", "npm test -- --ci"),
        ("node", "npx vitest run --coverage"),
        ("go", "go test -race ./..."),
        ("rust", "cargo test --workspace --all-features"),
    ],
)
def test_discover_from_ci_per_language(tmp_path: Path, language: str, line: str):
    _ci(tmp_path, line)
    cmd = discover_test_command(tmp_path, language)
    assert cmd[:2] == ["sh", "-c"] and line in cmd[2]


def test_discover_fallbacks_per_language(tmp_path: Path):
    (tmp_path / "package.json").write_text('{"scripts": {"test": "vitest"}}')
    assert discover_test_command(tmp_path, "node") == ["sh", "-c", "npx vitest run"]
    assert discover_test_command(tmp_path, "go") == ["sh", "-c", "go test ./..."]
    assert discover_test_command(tmp_path, "rust") == [
        "sh", "-c", "cargo test --workspace",
    ]
    # python fallback behavior is unchanged
    (tmp_path / "tests").mkdir()
    assert discover_test_command(tmp_path, "python") == ["python", "-m", "pytest", "tests"]


# -- junit strategies -----------------------------------------------------


def test_junit_wrap_python_appends_flags():
    wrapped = _with_junit(["python", "-m", "pytest"], "j.xml", "python")
    assert "--junitxml=j.xml" in wrapped
    # referee runs must not leave .pytest_cache droppings in the workspace
    assert wrapped[-2:] == ["-p", "no:cacheprovider"]


def test_junit_wrap_vitest_uses_native_reporter():
    wrapped = _with_junit(["sh", "-c", "npx vitest run"], "j.xml", "node")
    assert "--reporter=junit" in wrapped[2] and "--outputFile=j.xml" in wrapped[2]


def test_junit_wrap_npm_passthrough():
    cmd = ["sh", "-c", "npm test --silent"]
    assert _with_junit(cmd, "j.xml", "node") == cmd  # exit-code synthesis path


def test_junit_wrap_go_uses_gotestsum():
    wrapped = _with_junit(["sh", "-c", "go test ./..."], "j.xml", "go")
    assert "gotestsum --junitfile j.xml" in wrapped[2]


def test_junit_wrap_rust_passthrough():
    cmd = ["sh", "-c", "cargo test --workspace"]
    assert _with_junit(cmd, "j.xml", "rust") == cmd


# -- exit-code synthesis --------------------------------------------------


@pytest.mark.parametrize(("exit_code", "passed"), [(0, True), (101, False)])
def test_run_suite_synthesizes_record_without_junit(
    tmp_path: Path, monkeypatch, exit_code: int, passed: bool
):
    from puppy_bench.sandbox.docker_env import ContainerResult

    monkeypatch.setattr(
        test_runner,
        "run_in_container",
        lambda *a, **k: ContainerResult(exit_code=exit_code, stdout="", stderr=""),
    )
    suite = test_runner.run_suite(
        "img", tmp_path, ["sh", "-c", "cargo test"], language="rust"
    )
    assert [r.test_id for r in suite.records] == ["suite::exit"]
    assert suite.records[0].passed is passed
    assert suite.all_passing() is passed
