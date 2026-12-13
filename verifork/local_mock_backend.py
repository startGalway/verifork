"""Local filesystem mock backend replicating Archil's exact isolation & lifecycle invariants.

Used for offline / zero-quota dry runs (`--mock`) while enforcing:
- RootFS CoW-style directory copy on `fork_sandbox` (parent/sibling isolation + multi-gen lineage)
- Strict post-order deletion check (refuses deleting parent before child forks)
- Read-only mounted `judge-disk` & `artifacts-disk` views during `exec_stateless_judge`
"""

from __future__ import annotations

import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from verifork.backend import DiskHandle, SandboxHandle
from verifork.models import CommandResult


def _make_tree_readonly(root: Path) -> None:
    for p in sorted(root.rglob("*"), reverse=True):
        mode = p.stat().st_mode
        os.chmod(p, mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)
    os.chmod(root, root.stat().st_mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)


def _make_tree_writable(root: Path) -> None:
    if not root.exists():
        return
    os.chmod(root, root.stat().st_mode | stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
    for p in root.rglob("*"):
        if p.is_dir():
            os.chmod(p, p.stat().st_mode | stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
        else:
            os.chmod(p, p.stat().st_mode | stat.S_IWUSR | stat.S_IRUSR)


class LocalMockBackend:
    name = "mock"

    def __init__(self, root_dir: Optional[Path] = None) -> None:
        if root_dir is None:
            self._root = Path(tempfile.mkdtemp(prefix="verifork_mock_"))
            self._owns_root = True
        else:
            self._root = Path(root_dir).resolve()
            self._root.mkdir(parents=True, exist_ok=True)
            self._owns_root = False

        self.mount_root = str(self._root / "mnt_placeholder")
        self._sandboxes_dir = self._root / "sandboxes"
        self._disks_dir = self._root / "disks"
        self._sandboxes_dir.mkdir(parents=True, exist_ok=True)
        self._disks_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._sandbox_paths: dict[str, Path] = {}
        self._handles: dict[str, SandboxHandle] = {}
        self._children: dict[str, list[str]] = {}
        self._roots: list[str] = []
        self._paused: set[str] = set()
        self._disk_paths: dict[str, Path] = {}

    def _sandbox_env(self) -> dict[str, str]:
        env = os.environ.copy()
        venv_bin = str(Path(sys.executable).parent)
        env["PATH"] = f"{venv_bin}:{env.get('PATH', '')}"
        return env

    def create_base_sandbox(
        self,
        name: str,
        repo_dir: Optional[Path] = None,
        base_image: Optional[str] = None,
        labels: Optional[dict[str, str]] = None,
    ) -> SandboxHandle:
        sid = f"mock_sbx_{uuid.uuid4().hex[:10]}"
        sbx_root = self._sandboxes_dir / sid
        repo_target = sbx_root / "workspace" / "repo"
        repo_target.mkdir(parents=True, exist_ok=True)

        if repo_dir is not None:
            src = Path(repo_dir).resolve()
            for p in src.rglob("*"):
                rel = p.relative_to(src)
                if ".git" in rel.parts or "__pycache__" in rel.parts:
                    continue
                dst = repo_target / rel
                if p.is_dir():
                    dst.mkdir(parents=True, exist_ok=True)
                else:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, dst)
            subprocess.run(
                "git init -q && git config user.email 'verifork@mock.local' && "
                "git config user.name 'VeriFork' && git add -A && git commit -q -m 'baseline'",
                shell=True,
                cwd=repo_target,
                check=True,
                capture_output=True,
                text=True,
            )

        handle = SandboxHandle(
            sandbox_id=sid,
            name=name,
            parent_id=None,
            workdir=str(repo_target),
            labels=dict(labels or {}),
        )
        with self._lock:
            self._sandbox_paths[sid] = sbx_root
            self._handles[sid] = handle
            self._children[sid] = []
            self._roots.append(sid)
        return handle

    def _resolve_cwd(self, sandbox: SandboxHandle, cwd: Optional[str]) -> Path:
        sbx_root = self._sandbox_paths[sandbox.sandbox_id]
        if cwd is None:
            return sbx_root / "workspace"
        if cwd.startswith("/workspace"):
            rel = cwd[len("/workspace") :].lstrip("/")
            return sbx_root / "workspace" / rel
        return Path(cwd)

    def exec_in_sandbox(
        self,
        sandbox: SandboxHandle,
        command: str,
        cwd: Optional[str] = None,
        timeout_seconds: int = 120,
    ) -> CommandResult:
        sbx_root = self._sandbox_paths[sandbox.sandbox_id]
        # Rewrite /workspace references to this sandbox's isolated workspace root
        ws_real = str(sbx_root / "workspace")
        rewritten = command.replace("/workspace", ws_real)
        run_cwd = self._resolve_cwd(sandbox, cwd)
        run_cwd.mkdir(parents=True, exist_ok=True)

        t0 = time.perf_counter()
        proc = subprocess.run(
            rewritten,
            shell=True,
            cwd=run_cwd,
            env=self._sandbox_env(),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        dt_ms = (time.perf_counter() - t0) * 1000.0
        return CommandResult(
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            duration_ms=round(dt_ms, 2),
        )

    def upload_file_to_sandbox(
        self,
        sandbox: SandboxHandle,
        local_path: Path,
        remote_path: str,
    ) -> None:
        sbx_root = self._sandbox_paths[sandbox.sandbox_id]
        if remote_path.startswith("/workspace"):
            rel = remote_path[len("/workspace") :].lstrip("/")
            dst = sbx_root / "workspace" / rel
        else:
            dst = sbx_root / remote_path.lstrip("/")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(local_path, dst)

    def pause_sandbox(self, sandbox: SandboxHandle) -> None:
        with self._lock:
            self._paused.add(sandbox.sandbox_id)

    def fork_sandbox(
        self,
        parent: SandboxHandle,
        name: str,
        labels: Optional[dict[str, str]] = None,
    ) -> SandboxHandle:
        parent_root = self._sandbox_paths[parent.sandbox_id]
        cid = f"mock_sbx_{uuid.uuid4().hex[:10]}"
        child_root = self._sandboxes_dir / cid
        shutil.copytree(parent_root, child_root)
        handle = SandboxHandle(
            sandbox_id=cid,
            name=name,
            parent_id=parent.sandbox_id,
            workdir=str(child_root / "workspace" / "repo"),
            labels={"parent": parent.sandbox_id, **(labels or {})},
        )
        with self._lock:
            self._sandbox_paths[cid] = child_root
            self._handles[cid] = handle
            self._children.setdefault(cid, [])
            self._children.setdefault(parent.sandbox_id, []).append(cid)
        return handle

    def fork_many(
        self,
        parent: SandboxHandle,
        names: list[str],
        labels_list: Optional[list[dict[str, str]]] = None,
    ) -> list[SandboxHandle]:
        if not names:
            return []
        self.pause_sandbox(parent)
        labels_list = labels_list or [{} for _ in names]

        def _do_fork(item: tuple[str, dict[str, str]]) -> SandboxHandle:
            return self.fork_sandbox(parent, name=item[0], labels=item[1])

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
        res = self.exec_in_sandbox(sandbox, f"git diff HEAD{path_args}", cwd=sandbox.workdir)
        if not res.ok:
            raise RuntimeError(f"git diff failed in {sandbox.sandbox_id}: {res.stderr}")
        return res.stdout

    def delete_sandbox(self, sandbox_id: str) -> None:
        with self._lock:
            active_children = [c for c in self._children.get(sandbox_id, []) if c in self._sandbox_paths]
            if active_children:
                raise RuntimeError(
                    f"Archil constraint violation: cannot delete parent sandbox {sandbox_id} "
                    f"before deleting child forks {active_children}"
                )
            path = self._sandbox_paths.pop(sandbox_id, None)
            self._handles.pop(sandbox_id, None)
        if path is not None and path.exists():
            shutil.rmtree(path, ignore_errors=True)

    def remaining_sandbox_ids(self) -> list[str]:
        with self._lock:
            return list(self._sandbox_paths.keys())

    def cleanup_sandboxes_postorder(self) -> list[str]:
        deleted: list[str] = []
        visited: set[str] = set()

        def _dfs(sid: str) -> None:
            if sid in visited:
                return
            visited.add(sid)
            with self._lock:
                children = list(self._children.get(sid, []))
            for cid in children:
                _dfs(cid)
            if sid in self._sandbox_paths:
                self.delete_sandbox(sid)
                deleted.append(sid)

        with self._lock:
            roots = list(self._roots)
            remaining = list(self._sandbox_paths.keys())
        for root in roots:
            _dfs(root)
        for sid in remaining:
            _dfs(sid)
        return deleted

    def create_disk(self, name: str, role: str) -> DiskHandle:
        did = f"mock_disk_{uuid.uuid4().hex[:10]}"
        disk_dir = self._disks_dir / did
        disk_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._disk_paths[did] = disk_dir
        return DiskHandle(disk_id=did, name=name, role=role)

    def delete_disk(self, disk_id: str) -> None:
        with self._lock:
            path = self._disk_paths.pop(disk_id, None)
        if path is not None and path.exists():
            _make_tree_writable(path)
            shutil.rmtree(path, ignore_errors=True)

    def put_object(
        self,
        disk: DiskHandle,
        key: str,
        body: bytes | str,
        content_type: Optional[str] = None,
    ) -> None:
        disk_dir = self._disk_paths[disk.disk_id]
        dst = disk_dir / key.lstrip("/")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, str):
            dst.write_text(body, encoding="utf-8")
        else:
            dst.write_bytes(body)

    def get_object(self, disk: DiskHandle, key: str) -> bytes:
        disk_dir = self._disk_paths[disk.disk_id]
        src = disk_dir / key.lstrip("/")
        return src.read_bytes()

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
        """Simulate stateless multi-disk read-only mount into an ephemeral /tmp container view."""
        exec_root = Path(tempfile.mkdtemp(prefix="verifork_judge_exec_"))
        mnt_root = exec_root / "mnt_archil"
        judge_view = mnt_root / "judge"
        artifacts_view = mnt_root / "artifacts"
        try:
            shutil.copytree(self._disk_paths[judge_disk.disk_id], judge_view)
            shutil.copytree(self._disk_paths[artifacts_disk.disk_id], artifacts_view)
            _make_tree_readonly(judge_view)
            _make_tree_readonly(artifacts_view)

            rewritten = command.replace("/mnt/archil", str(mnt_root))
            t0 = time.perf_counter()
            proc = subprocess.run(
                rewritten,
                shell=True,
                cwd=exec_root,
                env=self._sandbox_env(),
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
            )
            dt_ms = (time.perf_counter() - t0) * 1000.0
            return CommandResult(
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                duration_ms=round(dt_ms, 2),
            )
        finally:
            _make_tree_writable(judge_view)
            _make_tree_writable(artifacts_view)
            shutil.rmtree(exec_root, ignore_errors=True)

    def probe_environment(
        self,
        base_image: Optional[str] = None,
    ) -> CommandResult:
        probe_cmd = (
            "set +e; "
            "echo \"UNAME=$(uname -a)\"; "
            "echo \"PYTHON=$(python3 --version 2>/dev/null || echo MISSING)\"; "
            "echo \"GIT=$(git --version 2>/dev/null || echo MISSING)\"; "
            "echo \"PATCH=$(patch --version 2>/dev/null | head -n 1 || echo MISSING)\"; "
            "echo \"PYTEST=$(python3 -m pytest --version 2>/dev/null | head -n 1 || echo MISSING)\"; "
            "echo \"NUMPY=$(python3 -c 'import numpy; print(numpy.__version__)' 2>/dev/null || echo MISSING)\"; "
            "echo \"SCIPY=$(python3 -c 'import scipy; print(scipy.__version__)' 2>/dev/null || echo MISSING)\""
        )
        t0 = time.perf_counter()
        proc = subprocess.run(
            probe_cmd,
            shell=True,
            env=self._sandbox_env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        dt_ms = (time.perf_counter() - t0) * 1000.0
        return CommandResult(
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            duration_ms=round(dt_ms, 2),
        )

    def close(self) -> None:
        if self._owns_root and self._root.exists():
            _make_tree_writable(self._root)
            shutil.rmtree(self._root, ignore_errors=True)
