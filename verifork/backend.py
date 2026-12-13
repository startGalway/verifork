"""Execution backend interface shared by ArchilBackend and LocalMockBackend."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Protocol

from verifork.models import CommandResult


@dataclass
class SandboxHandle:
    sandbox_id: str
    name: str
    parent_id: Optional[str] = None
    workdir: str = "/workspace/repo"
    labels: dict[str, str] = field(default_factory=dict)


@dataclass
class DiskHandle:
    disk_id: str
    name: str
    role: str  # "judge" | "artifacts"


class ExecutionBackend(Protocol):
    name: str
    mount_root: str

    def create_base_sandbox(
        self,
        name: str,
        repo_dir: Optional[Path] = None,
        base_image: Optional[str] = None,
        labels: Optional[dict[str, str]] = None,
    ) -> SandboxHandle: ...

    def exec_in_sandbox(
        self,
        sandbox: SandboxHandle,
        command: str,
        cwd: Optional[str] = None,
        timeout_seconds: int = 120,
    ) -> CommandResult: ...

    def upload_file_to_sandbox(
        self,
        sandbox: SandboxHandle,
        local_path: Path,
        remote_path: str,
    ) -> None: ...

    def pause_sandbox(self, sandbox: SandboxHandle) -> None: ...

    def fork_sandbox(
        self,
        parent: SandboxHandle,
        name: str,
        labels: Optional[dict[str, str]] = None,
    ) -> SandboxHandle: ...

    def fork_many(
        self,
        parent: SandboxHandle,
        names: list[str],
        labels_list: Optional[list[dict[str, str]]] = None,
    ) -> list[SandboxHandle]: ...

    def extract_git_diff(
        self,
        sandbox: SandboxHandle,
        paths: Optional[list[str]] = None,
    ) -> str: ...

    def delete_sandbox(self, sandbox_id: str) -> None: ...

    def cleanup_sandboxes_postorder(self) -> list[str]: ...

    def create_disk(self, name: str, role: str) -> DiskHandle: ...

    def delete_disk(self, disk_id: str) -> None: ...

    def put_object(
        self,
        disk: DiskHandle,
        key: str,
        body: bytes | str,
        content_type: Optional[str] = None,
    ) -> None: ...

    def get_object(self, disk: DiskHandle, key: str) -> bytes: ...

    def upload_directory_to_disk(
        self,
        disk: DiskHandle,
        local_dir: Path,
        prefix: str = "",
    ) -> list[str]: ...

    def exec_stateless_judge(
        self,
        judge_disk: DiskHandle,
        artifacts_disk: DiskHandle,
        command: str,
        base_image: Optional[str] = None,
        timeout_seconds: int = 180,
    ) -> CommandResult: ...

    def probe_environment(
        self,
        base_image: Optional[str] = None,
    ) -> CommandResult: ...

    def close(self) -> None: ...
