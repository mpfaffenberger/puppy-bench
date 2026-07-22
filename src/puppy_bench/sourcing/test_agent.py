"""Tool-using Qwen agent that tries to make a rejected PR's tests run.

Shell commands execute only inside a disposable Docker container. Results
are diagnostic evidence, never a self-certified ``good`` verdict.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx
from pydantic import BaseModel, Field

from puppy_bench.models import CandidatePR
from puppy_bench.sandbox.docker_env import build_image
from puppy_bench.sourcing.snapshot import SnapshotBuilder


class AgentTestReport(BaseModel):
    outcome: str
    test_command: str = ""
    install_commands: list[str] = Field(default_factory=list)
    tests_passed: int = 0
    tests_failed: int = 0
    diagnosis: str = ""


_TOOL = {
    "type": "function",
    "function": {
        "name": "shell",
        "description": "Run a shell command inside the disposable repository container.",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
}

_SYSTEM = """You are a test-environment engineer inside a disposable container.
Inspect the repository, install missing development/test dependencies, and try to run its real tests.
Do not modify production source or test files. Do not delete, skip, or weaken tests. You may install
packages and set environment variables. Use the shell tool repeatedly. Finish with ONLY JSON:
{"outcome":"passed|failed","test_command":"...","install_commands":["..."],
 "tests_passed":0,"tests_failed":0,"diagnosis":"..."}. Be honest; tool output is audited."""


class ContainerShell:
    def __init__(self, image: str, workspace: Path):
        self.image = image
        self.workspace = workspace
        self.container_id = ""

    def __enter__(self):
        proc = subprocess.run(
            [
                "docker", "run", "-d", "--rm", "--user", "root",
                "--cpus", "2", "--memory", "4g",
                "-e", "HOME=/root",
                "-v", f"{self.workspace.resolve()}:/workspace",
                "-w", "/workspace", self.image, "sleep", "infinity",
            ],
            capture_output=True, text=True, check=True,
        )
        self.container_id = proc.stdout.strip()
        return self

    def run(self, command: str, timeout: int = 180) -> str:
        if len(command) > 4000:
            return "ERROR: command exceeds 4000 characters"
        try:
            proc = subprocess.run(
                ["docker", "exec", "-w", "/workspace", self.container_id,
                 "sh", "-lc", command],
                capture_output=True, text=True, timeout=timeout,
            )
            return (
                f"exit_code={proc.returncode}\n"
                f"stdout:\n{proc.stdout[-12000:]}\n"
                f"stderr:\n{proc.stderr[-12000:]}"
            )
        except subprocess.TimeoutExpired:
            return f"ERROR: command timed out after {timeout}s"

    def __exit__(self, *_):
        if self.container_id:
            subprocess.run(
                ["docker", "rm", "-f", self.container_id],
                capture_output=True, check=False,
            )


def _extract_report(content: str) -> AgentTestReport:
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end < start:
        raise ValueError("test agent returned no JSON report")
    return AgentTestReport.model_validate_json(content[start : end + 1])


def run_test_agent(
    candidate: CandidatePR,
    *,
    endpoint: str,
    api_key: str,
    model: str,
    prior_failure: str,
    max_steps: int = 12,
) -> tuple[AgentTestReport, str]:
    task = SnapshotBuilder().build(candidate)
    original = Path(task.workspace_path)
    image = ""
    transcript: list[str] = []
    try:
        image = build_image(original)
        with tempfile.TemporaryDirectory(dir=original.parent) as tmp:
            scratch = Path(tmp) / "workspace"
            shutil.copytree(original, scratch, symlinks=True)
            messages = [
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": (
                    f"Repository candidate: {candidate.repo}#{candidate.pr_number}\n"
                    f"Issue:\n{' '.join(candidate.issue_texts)[:5000]}\n"
                    f"Previous deterministic failure:\n{prior_failure[:3000]}\n"
                    "Inspect the workspace and try to run a meaningful test suite."
                )},
            ]
            with ContainerShell(image, scratch) as shell:
                for _ in range(max_steps):
                    response = httpx.post(
                        f"{endpoint.rstrip('/')}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json={
                            "model": model, "messages": messages,
                            "tools": [_TOOL], "tool_choice": "auto",
                            "temperature": 0, "max_tokens": 2048,
                            "chat_template_kwargs": {"enable_thinking": False},
                        },
                        timeout=180,
                    )
                    response.raise_for_status()
                    message = response.json()["choices"][0]["message"]
                    messages.append(message)
                    calls = message.get("tool_calls") or []
                    if not calls:
                        content = message.get("content") or ""
                        transcript.append(f"FINAL:\n{content}")
                        return _extract_report(content), "\n\n".join(transcript)
                    for call in calls:
                        args = json.loads(call["function"]["arguments"])
                        command = args["command"]
                        output = shell.run(command)
                        transcript.append(f"$ {command}\n{output}")
                        messages.append({
                            "role": "tool", "tool_call_id": call["id"],
                            "name": "shell", "content": output,
                        })
            raise RuntimeError("test agent exhausted tool-step budget")
    finally:
        shutil.rmtree(original, ignore_errors=True)
        if image:
            subprocess.run(["docker", "image", "rm", "-f", image],
                           capture_output=True, check=False)
        subprocess.run(["docker", "builder", "prune", "-af"],
                       capture_output=True, check=False)
