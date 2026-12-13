"""Real Archil Cloud backend built on archil>=0.27.0 SDK.

Key Archil invariants enforced here:
1. Exploration sandboxes are created with mounts=None so repo + dependencies live on
   the persistent RootFS, enabling fast multi-generation CoW `sandbox.fork()`.
2. Before fanning out concurrent forks from a parent sandbox, the parent is paused
   once cleanly so all concurrent fork requests snapshot the exact same checkpoint
   without contending on pause/resume state transitions.
3. Cleanup strictly deletes child forks before parent sandboxes (post-order traversal).
4. Verification runs inside stateless `client.exec(..., disks=...)` with both
   `judge-disk` and `artifacts-disk` mounted `read_only=True`, preventing any
   environment poisoning from exploration sandboxes.
"""

from __future__ import annotations

import asyncio
import re
import shlex
import tarfile
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

import archil
from archil import Archil, ExecMountSpec

from verifork.backend import DiskHandle, SandboxHandle
from verifork.models import CommandResult


DEFAULT_WORK_ROOT = "/workspace"
DEFAULT_REPO_DIR = "/workspace/repo"


def _sanitize_archil_name(name: str) -> str:
    """Normalize names to Archil's DNS-label constraint: 1-63 [a-z0-9-], start/end alnum."""
    slug = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if not slug:
        slug = "verifork"
    if len(slug) > 63:
        slug = slug[:63].rstrip("-")
    if not slug:
        slug = "verifork"
    return slug


class ArchilBackend:
    name = "archil"
    mount_root = "/mnt/archil"

    def __init__(
        self,
        api_key: str,
        region: str = "aws-us-east-1",
        default_base_image: Optional[str] = None,
        vcpu_count: int = 2,
        mem_size_mib: int = 4096,
        max_ttl_seconds: int = 3600,
    ) -> None:
        self._client = Archil(api_key=api_key, region=region)
        self.region = region
        self.default_base_image = default_base_image
        self.vcpu_count = vcpu_count
        self.mem_size_mib = mem_size_mib
        self.max_ttl_seconds = max_ttl_seconds

        self._lock = threading.Lock()
        self._sandboxes: dict[str, object] = {}
        self._handles: dict[str, SandboxHandle] = {}
        self._children: dict[str, list[str]] = {}
        self._roots: list[str] = []
        self._disks: dict[str, object] = {}

    def _register_sandbox(self, handle: SandboxHandle, raw_sandbox: object) -> None:
        with self._lock:
            self._sandboxes[handle.sandbox_id] = raw_sandbox
            self._handles[handle.sandbox_id] = handle
            self._children.setdefault(handle.sandbox_id, [])
            if handle.parent_id is None:
                self._roots.append(handle.sandbox_id)
            else:
                self._children.setdefault(handle.parent_id, []).append(handle.sandbox_id)

    def create_base_sandbox(
        self,
        name: str,
        repo_dir: Optional[Path] = None,
        base_image: Optional[str] = None,
        labels: Optional[dict[str, str]] = None,
    ) -> SandboxHandle:
        """Create a RootFS-only Base Sandbox (mounts=None) and optionally populate repo_dir."""
        image = base_image if base_image is not None else self.default_base_image
        safe_name = _sanitize_archil_name(name)
        create_kwargs: dict[str, object] = {
            "name": safe_name,
            "vcpu_count": self.vcpu_count,
            "mem_size_mib": self.mem_size_mib,
            "max_ttl_seconds": self.max_ttl_seconds,
            "mounts": None,  # Required so the sandbox can fork cleanly across generations
            "labels": {"app": "verifork", **(labels or {})},
            "wait": True,
        }
        if image:
            create_kwargs["base_image"] = image

        raw = self._client.sandboxes.create(**create_kwargs)
        handle = SandboxHandle(
            sandbox_id=raw.id,
            name=safe_name,
            parent_id=None,
            workdir=DEFAULT_REPO_DIR,
            labels=dict(labels or {}),
        )
        self._register_sandbox(handle, raw)

        if repo_dir is not None:
            self._seed_repo_into_rootfs(handle, repo_dir)

        return handle

    def _seed_repo_into_rootfs(self, sandbox: SandboxHandle, repo_dir: Path) -> None:
        """Pack repo_dir into a tarball, upload to RootFS, unpack, and initialize git baseline."""
        repo_dir = Path(repo_dir).resolve()
        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tmp:
            tar_path = Path(tmp.name)
        try:
            with tarfile.open(tar_path, "w:gz") as tf:
                for p in sorted(repo_dir.rglob("*")):
                    rel = p.relative_to(repo_dir)
                    if ".git" in rel.parts or "__pycache__" in rel.parts:
                        continue
                    tf.add(p, arcname=str(rel))
            remote_tar = f"{DEFAULT_WORK_ROOT}/repo_seed.tar.gz"
            self.exec_in_sandbox(sandbox, f"mkdir -p {shlex.quote(sandbox.workdir)}")
            self.upload_file_to_sandbox(sandbox, tar_path, remote_tar)
            setup_cmd = (
                f"tar -xzf {shlex.quote(remote_tar)} -C {shlex.quote(sandbox.workdir)} && "
                f"rm -f {shlex.quote(remote_tar)} && "
                f"cd {shlex.quote(sandbox.workdir)} && "
                "git init -q && "
                "git config user.email 'verifork@archil.local' && "
                "git config user.name 'VeriFork' && "
                "git add -A && "
                "git commit -q -m 'baseline'"
            )
            res = self.exec_in_sandbox(sandbox, setup_cmd)
            if not res.ok:
                raise RuntimeError(
                    f"Failed to seed repo into base sandbox {sandbox.sandbox_id}: {res.stderr or res.stdout}"
                )
        finally:
            tar_path.unlink(missing_ok=True)

    def exec_in_sandbox(
        self,
        sandbox: SandboxHandle,
        command: str,
        cwd: Optional[str] = None,
        timeout_seconds: int = 120,
    ) -> CommandResult:
        raw = self._sandboxes[sandbox.sandbox_id]
        t0 = time.perf_counter()
        result = raw.exec(command, cwd=cwd, timeout_seconds=timeout_seconds)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        exit_code = result.exit_code if result.exit_code is not None else (0 if result.status == "completed" else 1)
        return CommandResult(
            exit_code=exit_code,
            stdout=result.stdout or "",
            stderr=result.stderr or "",
            duration_ms=round(dt_ms, 2),
        )

    def upload_file_to_sandbox(
        self,
        sandbox: SandboxHandle,
        local_path: Path,
        remote_path: str,
    ) -> None:
        raw = self._sandboxes[sandbox.sandbox_id]
        raw.files.upload_file(local_path, remote_path)

    def pause_sandbox(self, sandbox: SandboxHandle) -> None:
        raw = self._sandboxes[sandbox.sandbox_id]
        raw.pause(wait=True)

    def fork_sandbox(
        self,
        parent: SandboxHandle,
        name: str,
        labels: Optional[dict[str, str]] = None,
    ) -> SandboxHandle:
        raw_parent = self._sandboxes[parent.sandbox_id]
        safe_name = _sanitize_archil_name(name)
        merged_labels = {"app": "verifork", "parent": parent.sandbox_id, **(labels or {})}
        raw_child = raw_parent.fork(name=safe_name, labels=merged_labels, wait=True)
        child = SandboxHandle(
            sandbox_id=raw_child.id,
            name=safe_name,
            parent_id=parent.sandbox_id,
            workdir=parent.workdir,
            labels=merged_labels,
        )
        self._register_sandbox(child, raw_child)
        return child

    def fork_many(
        self,
        parent: SandboxHandle,
        names: list[str],
        labels_list: Optional[list[dict[str, str]]] = None,
    ) -> list[SandboxHandle]:
        """Pause parent once, then fan out concurrent CoW forks from the clean checkpoint."""
        if not names:
            return []
        self.pause_sandbox(parent)
        labels_list = labels_list or [{} for _ in names]

        def _do_fork(item: tuple[str, dict[str, str]]) -> SandboxHandle:
            branch_name, lbl = item
            return self.fork_sandbox(parent, name=branch_name, labels=lbl)

        with ThreadPoolExecutor(max_workers=min(len(names), 8)) as pool:
            return list(pool.map(_do_fork, zip(names, labels_list)))

    def extract_git_diff(
        self,
        sandbox: SandboxHandle,
        paths: Optional[list[str]] = None,
    ) -> str:
        path_args = ""
        if paths:
            path_args = " -- " + " ".join(shlex.quote(p) for p in paths)
        res = self.exec_in_sandbox(
            sandbox,
            f"git diff HEAD{path_args}",
            cwd=sandbox.workdir,
        )
        if not res.ok:
            raise RuntimeError(f"git diff failed in {sandbox.sandbox_id}: {res.stderr}")
        return res.stdout

    def delete_sandbox(self, sandbox_id: str, retries: int = 3) -> None:
        with self._lock:
            active_children = [c for c in self._children.get(sandbox_id, []) if c in self._sandboxes]
            if active_children:
                raise RuntimeError(
                    f"Archil constraint violation: cannot delete parent sandbox {sandbox_id} "
                    f"before deleting child forks {active_children}"
                )
            raw = self._sandboxes.get(sandbox_id)
        if raw is None:
            return

        last_exc: Optional[Exception] = None
        for attempt in range(max(1, retries)):
            try:
                raw.delete()
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < retries:
                    time.sleep(0.5 * (2**attempt))
        if last_exc is not None:
            raise last_exc

        with self._lock:
            self._sandboxes.pop(sandbox_id, None)
            self._handles.pop(sandbox_id, None)

    def remaining_sandbox_ids(self) -> list[str]:
        with self._lock:
            return list(self._sandboxes.keys())

    def cleanup_sandboxes_postorder(self) -> list[str]:
        """Strictly delete child forks before parent sandboxes (DFS post-order)."""
        deleted: list[str] = []
        visited: set[str] = set()
        errors: list[str] = []

        def _dfs(sid: str) -> None:
            if sid in visited:
                return
            visited.add(sid)
            with self._lock:
                children = list(self._children.get(sid, []))
            for cid in children:
                _dfs(cid)
            if sid in self._sandboxes:
                try:
                    self.delete_sandbox(sid)
                    deleted.append(sid)
                except Exception as exc:
                    errors.append(f"{sid}: {type(exc).__name__}: {exc}")

        with self._lock:
            roots = list(self._roots)
            remaining = list(self._sandboxes.keys())
        for root in roots:
            _dfs(root)
        for sid in remaining:
            _dfs(sid)
        if errors:
            raise RuntimeError("Partial sandbox cleanup failure: " + "; ".join(errors))
        return deleted

    def create_disk(self, name: str, role: str) -> DiskHandle:
        safe_name = _sanitize_archil_name(name)
        res = self._client.disks.create(name=safe_name)
        disk = res.disk
        handle = DiskHandle(disk_id=disk.id, name=safe_name, role=role)
        with self._lock:
            self._disks[disk.id] = disk
        return handle

    def delete_disk(self, disk_id: str, retries: int = 3) -> None:
        with self._lock:
            disk = self._disks.get(disk_id)
        if disk is None:
            return
        last_exc: Optional[Exception] = None
        for attempt in range(max(1, retries)):
            try:
                disk.delete()
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < retries:
                    time.sleep(0.5 * (2**attempt))
        if last_exc is not None:
            raise last_exc
        with self._lock:
            self._disks.pop(disk_id, None)

    def put_object(
        self,
        disk: DiskHandle,
        key: str,
        body: bytes | str,
        content_type: Optional[str] = None,
    ) -> None:
        raw_disk = self._disks[disk.disk_id]
        payload = body.encode("utf-8") if isinstance(body, str) else body
        raw_disk.put_object(key, payload, content_type=content_type)

    def get_object(self, disk: DiskHandle, key: str) -> bytes:
        raw_disk = self._disks[disk.disk_id]
        return raw_disk.get_object(key)

    def upload_directory_to_disk(
        self,
        disk: DiskHandle,
        local_dir: Path,
        prefix: str = "",
    ) -> list[str]:
        local_dir = Path(local_dir).resolve()
        uploaded: list[str] = []
        clean_prefix = prefix.strip("/")
        for path in sorted(local_dir.rglob("*")):
            if path.is_dir():
                continue
            rel = path.relative_to(local_dir)
            if ".git" in rel.parts or "__pycache__" in rel.parts:
                continue
            key = f"{clean_prefix}/{rel.as_posix()}" if clean_prefix else rel.as_posix()
            self.put_object(disk, key, path.read_bytes())
            uploaded.append(key)
        return uploaded

    def exec_stateless_judge(
        self,
        judge_disk: DiskHandle,
        artifacts_disk: DiskHandle,
        command: str,
        base_image: Optional[str] = None,
        timeout_seconds: int = 180,
    ) -> CommandResult:
        """Execute verification in a fresh stateless container with judge & artifacts disks mounted read-only."""
        raw_judge = self._disks[judge_disk.disk_id]
        raw_artifacts = self._disks[artifacts_disk.disk_id]
        image = base_image if base_image is not None else self.default_base_image

        bounded_timeout = max(5, int(timeout_seconds))
        wrapped_cmd = (
            "if command -v timeout >/dev/null 2>&1; then "
            f"timeout -k 5 {bounded_timeout} sh -c {shlex.quote(command)}; "
            "else "
            f"sh -c {shlex.quote(command)}; "
            "fi"
        )
        kwargs: dict[str, object] = {
            "command": wrapped_cmd,
            "disks": {
                "judge": ExecMountSpec(raw_judge, read_only=True),
                "artifacts": ExecMountSpec(raw_artifacts, read_only=True),
            },
            "vcpu_count": self.vcpu_count,
            "mem_size_mib": self.mem_size_mib,
        }
        if image:
            kwargs["base_image"] = image

        t0 = time.perf_counter()
        result = self._client.exec(**kwargs)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        return CommandResult(
            exit_code=result.exit_code,
            stdout=result.stdout or "",
            stderr=result.stderr or "",
            duration_ms=round(dt_ms, 2),
        )

    def probe_environment(
        self,
        base_image: Optional[str] = None,
    ) -> CommandResult:
        """Probe available runtimes, packages, and network reachability inside Archil stateless exec."""
        probe_cmd = (
            "set +e; "
            "echo \"UNAME=$(uname -a)\"; "
            "echo \"PYTHON=$(python3 --version 2>/dev/null || echo MISSING)\"; "
            "echo \"GIT=$(git --version 2>/dev/null || echo MISSING)\"; "
            "echo \"PATCH=$(patch --version 2>/dev/null | head -n 1 || echo MISSING)\"; "
            "echo \"PIP=$(python3 -m pip --version 2>/dev/null || echo MISSING)\"; "
            "echo \"PYTEST=$(python3 -m pytest --version 2>/dev/null | head -n 1 || echo MISSING)\"; "
            "echo \"NUMPY=$(python3 -c 'import numpy; print(numpy.__version__)' 2>/dev/null || echo MISSING)\"; "
            "echo \"SCIPY=$(python3 -c 'import scipy; print(scipy.__version__)' 2>/dev/null || echo MISSING)\"; "
            "echo \"NETWORK_PYPI=$(python3 -c \"import urllib.request; r=urllib.request.urlopen('https://pypi.org/simple/', timeout=5); print('OK', r.status)\" 2>/dev/null || echo FAIL)\""
        )
        kwargs: dict[str, object] = {
            "command": probe_cmd,
            "vcpu_count": self.vcpu_count,
            "mem_size_mib": self.mem_size_mib,
        }
        if base_image:
            kwargs["base_image"] = base_image

        t0 = time.perf_counter()
        result = self._client.exec(**kwargs)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        return CommandResult(
            exit_code=result.exit_code,
            stdout=result.stdout or "",
            stderr=result.stderr or "",
            duration_ms=round(dt_ms, 2),
        )

    def close(self) -> None:
        self._client.close()
