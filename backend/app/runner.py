import io
import json
import subprocess
import tarfile
import uuid
import re
import shlex
from pathlib import Path

import docker
from docker.errors import ImageNotFound

from .config import RAILWAY_TOKEN


def fixed_package_command(command: str, kind: str) -> list[str]:
    """Allow configured package-script commands without exposing a shell to the agent."""
    if any(char in command for char in ";&|<>`$()\\\n\r"):
        raise ValueError("Repository command contains a shell operator and is not allowed.")
    parts = shlex.split(command)
    if not parts or parts[0] not in {"npm", "pnpm", "yarn"} or not all(re.fullmatch(r"[A-Za-z0-9._:@+/-]+", part) for part in parts):
        raise ValueError("Repository command must be a simple npm, pnpm, or yarn script command.")
    if kind == "build":
        valid = (len(parts) == 3 and parts[1] == "run") or (len(parts) == 2 and parts[0] == "yarn")
    else:
        valid = (len(parts) == 2 and parts[1] == "test") or (len(parts) == 4 and parts[1:3] == ["test", "--"] and parts[3] == "--run") or (len(parts) == 3 and parts[1] == "run") or (len(parts) == 2 and parts[0] == "yarn")
    if not valid:
        raise ValueError(f"Configured {kind} command is not in the package-script allowlist.")
    return parts


class DockerRunner:
    """Fresh network-disabled container per ticket; only fixed build/test commands run there."""

    def __init__(self, workdir: Path):
        self.workdir = workdir
        self.client = docker.from_env(timeout=30)
        self.container = None
        self.volume = None

    def start(self):
        try:
            self.client.images.get("node:22-alpine")
        except ImageNotFound:
            self.client.images.pull("node:22-alpine")
        self.volume = self.client.volumes.create(name=f"fixwell-{uuid.uuid4().hex}", labels={"app": "fixwell-runner"})
        self.container = self.client.containers.create(
            "node:22-alpine", command=["sh", "-lc", "sleep 3600"],
            name=f"fixwell-runner-{uuid.uuid4().hex[:12]}", working_dir="/workspace",
            network_disabled=True, mem_limit="1g", nano_cpus=1_000_000_000, pids_limit=128,
            read_only=False, cap_drop=["ALL"], security_opt=["no-new-privileges"],
            tmpfs={"/tmp": "rw,noexec,nosuid,size=64m"},
            volumes={self.volume.name: {"bind": "/workspace", "mode": "rw"}},
            environment={},
        )
        self.container.start()
        self.sync()

    def sync(self):
        memory = io.BytesIO()
        with tarfile.open(fileobj=memory, mode="w") as archive:
            for path in self.workdir.rglob("*"):
                if path.is_file() and not any(part in {".git", "node_modules"} for part in path.parts):
                    archive.add(path, arcname=path.relative_to(self.workdir).as_posix())
        memory.seek(0)
        if self.container:
            self.container.put_archive("/workspace", memory.read())

    def command(self, fixed_args: list[str]):
        if not self.container:
            raise RuntimeError("Runner is not started")
        result = self.container.exec_run(["timeout", "90s", *fixed_args], workdir="/workspace", demux=True)
        stdout, stderr = result.output or (b"", b"")
        return result.exit_code, ((stdout or b"") + (stderr or b"")).decode("utf-8", errors="replace")[-12000:]

    def build(self, command: str):
        self.sync()
        return self.command(fixed_package_command(command, "build"))

    def tests(self, command: str):
        self.sync()
        return self.command(fixed_package_command(command, "test"))

    def close(self):
        if self.container:
            try:
                self.container.remove(force=True)
            except Exception:
                pass
        if self.volume:
            try:
                self.volume.remove(force=True)
            except Exception:
                pass


class RailwaySandboxRunner:
    """Railway Sandboxes adapter. SDK credentials stay in the API process, never in the sandbox."""

    def __init__(self, workdir: Path):
        self.workdir = workdir
        self.sandbox_id = None
        self.helper = Path("/app/railway_sandbox/sandbox.mjs")

    def invoke(self, action: str, **data):
        if not RAILWAY_TOKEN:
            raise RuntimeError("RAILWAY_TOKEN is required when SANDBOX_PROVIDER=railway.")
        payload = json.dumps({"action": action, **data})
        result = subprocess.run(["node", str(self.helper)], input=payload, text=True, capture_output=True, timeout=180, check=False)
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout or "Railway Sandbox request failed")[-5000:])
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Railway Sandbox helper returned invalid output.") from exc

    def start(self):
        self.sandbox_id = self.invoke("create")["id"]
        self.sync()
        if (self.workdir / "package.json").exists():
            self.invoke("install", id=self.sandbox_id, has_lock=(self.workdir / "package-lock.json").exists())

    def sync(self):
        files = []
        for path in self.workdir.rglob("*"):
            if path.is_file() and not any(part in {".git", "node_modules"} for part in path.parts):
                files.append({"path": path.relative_to(self.workdir).as_posix(), "content": path.read_text(encoding="utf-8")})
        self.invoke("write_files", id=self.sandbox_id, files=files)

    def command(self, fixed_args: list[str]):
        result = self.invoke("exec", id=self.sandbox_id, command=" ".join(fixed_args))
        return int(result["exitCode"]), (result.get("stdout", "") + result.get("stderr", ""))[-12000:]

    def build(self, command: str):
        self.sync()
        code, output = self.command(fixed_package_command(command, "build"))
        return code, output

    def tests(self, command: str):
        self.sync()
        return self.command(fixed_package_command(command, "test"))

    def close(self):
        if self.sandbox_id:
            try:
                self.invoke("destroy", id=self.sandbox_id)
            except Exception:
                pass
