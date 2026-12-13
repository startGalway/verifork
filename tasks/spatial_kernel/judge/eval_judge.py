"""OS-isolated, tamper-resistant A/B interleaved judge runner.

Security & statistical architecture:
1. Secret Control Channel (No Nonce/Seed in environ or cmdline):
   - Trusted parent (`eval_judge.py`) reads `{"nonce": ..., "seed": ...}` from
     stdin (`--control-stdin`), immediately closes FD 0, and calls Linux
     `prctl(PR_SET_DUMPABLE, 0)` before spawning any child process.
   - Neither `nonce` nor `seed` ever enters `os.environ` or `sys.argv`.
2. OS Namespace + UID + Process-Group Isolation for Untrusted Candidate Code:
   - Both the public `unittest` subprocess and `cand_worker` execute inside a
     dedicated Linux PID + mount + `/proc` namespace (`unshare --mount --pid
     --fork --mount-proc`, plus `--user --map-root-user` when non-root).
   - Inside the candidate mount namespace, `/mnt/archil/judge`, the judge
     directory, and `base_repo` are overmounted with empty read-only `tmpfs`.
   - Inside the candidate PID namespace, `/proc` exposes ONLY the candidate
     process tree — `/proc/<ppid>/environ`, `/proc/<ppid>/cmdline`, and
     `/proc/<ppid>/fd/1` do not exist.
   - When running as root (Archil Cloud containers), candidate code drops
     privileges to `nobody` (`uid=65534, gid=65534`) before import.
   - Workers run in a dedicated session (`start_new_session=True`), set
     `PR_SET_PDEATHSIG(SIGKILL)`, communicate over private non-blocking pipes
     with `selectors` read/write deadlines, and are reaped via `os.killpg`.
3. Parent-Timed Symmetric AB/BA Interleaving:
   - Requires `rounds >= 3` (default 7), alternating `base -> cand` (even) and
     `cand -> base` (odd) across 2 dynamically seeded hidden workloads, with
     per-round output digest verification.
4. Single Nonce-Tagged Result Sentinel:
   - Emits exactly one `VERIFORK_JUDGE_JSON:<nonce>:<json>` line on exit.
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import json
import math
import os
import selectors
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional


_REAL_PERF_COUNTER = time.perf_counter
_REAL_MONOTONIC = time.monotonic
_REAL_GC_COLLECT = gc.collect

RESULT_SENTINEL = "VERIFORK_JUDGE_JSON:"

# Minimal standalone worker script written into an isolated temp dir so the
# candidate worker never needs access to the judge directory or eval_judge.py.
_STANDALONE_WORKER_CODE = '''from __future__ import annotations
import argparse
import ctypes
import gc
import importlib.util
import io
import json
import math
import os
import signal
import sys
import time
from pathlib import Path


def _set_pdeathsig() -> None:
    try:
        libc = ctypes.CDLL(None)
        # PR_SET_PDEATHSIG = 1
        libc.prctl(1, signal.SIGKILL, 0, 0, 0)
    except Exception:
        pass


def _drop_privileges_if_root(drop_uid: bool) -> None:
    if not drop_uid or os.getuid() != 0:
        return
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)


def _compute_digest(result):
    if not isinstance(result, tuple) or len(result) != 2:
        return None
    scores, counts = result
    if not isinstance(scores, list) or not isinstance(counts, list):
        return None
    n = len(scores)
    if len(counts) != n:
        return None
    total_count = sum(counts)
    total_score = sum(scores)
    if not math.isfinite(total_score):
        return None
    sample_indices = sorted({0, n // 7, n // 3, n // 2, (2 * n) // 3, n - 1}) if n > 0 else []
    samples = [
        [i, counts[i], round(float(scores[i]), 7)]
        for i in sample_indices
        if 0 <= i < n
    ]
    return {
        "n": n,
        "sum_counts": total_count,
        "sum_scores": round(float(total_score), 6),
        "samples": samples,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker-repo", required=True, type=Path)
    parser.add_argument("--req-fd", required=True, type=int)
    parser.add_argument("--resp-fd", required=True, type=int)
    parser.add_argument("--drop-uid", action="store_true")
    args = parser.parse_args()

    _set_pdeathsig()
    _drop_privileges_if_root(args.drop_uid)

    real_gc = gc.collect
    real_perf = time.perf_counter
    real_mono = time.monotonic

    req_file = os.fdopen(args.req_fd, "r", encoding="utf-8", buffering=1)
    resp_file = os.fdopen(args.resp_fd, "w", encoding="utf-8", buffering=1)

    sys.stdout = io.StringIO()

    def _send(obj) -> None:
        resp_file.write(json.dumps(obj, allow_nan=True) + "\\n")
        resp_file.flush()

    engine_path = args.worker_repo / "spatial_kernel" / "engine.py"
    try:
        spec = importlib.util.spec_from_file_location("_vf_isolated_engine", engine_path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Cannot load {engine_path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["_vf_isolated_engine"] = mod
        spec.loader.exec_module(mod)
        compute_fn = mod.compute_spatial_kernel
    except Exception as exc:
        _send({"ok": False, "error_type": type(exc).__name__, "error": str(exc)})
        return 0

    _send({
        "ok": True,
        "ready": True,
        "uid": os.getuid(),
        "clock_ok": (time.perf_counter is real_perf and time.monotonic is real_mono),
    })

    loaded_benches = {}

    for raw_line in req_file:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            _send({"ok": False, "error_type": "JSONDecodeError", "error": str(exc)})
            continue

        op = req.get("op")
        if op == "quit":
            _send({"ok": True})
            break
        if op == "gc":
            real_gc()
            _send({"ok": True})
            continue
        if op == "eval":
            pts = [tuple(p) for p in req["points"]]
            wts = req["weights"]
            rad = req["radius"]
            try:
                out = compute_fn(pts, wts, rad)
                clock_ok = time.perf_counter is real_perf and time.monotonic is real_mono
                if isinstance(out, tuple) and len(out) == 2:
                    _send({"ok": True, "scores": out[0], "counts": out[1], "clock_ok": clock_ok})
                else:
                    _send({
                        "ok": False,
                        "error_type": "ReturnTypeError",
                        "error": f"expected 2-tuple, got {type(out).__name__}",
                        "clock_ok": clock_ok,
                    })
            except Exception as exc:
                _send({
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "clock_ok": (time.perf_counter is real_perf and time.monotonic is real_mono),
                })
            continue
        if op == "load_bench":
            idx = int(req["idx"])
            pts = [tuple(p) for p in req["points"]]
            wts = list(req["weights"])
            rad = float(req["radius"])
            loaded_benches[idx] = (pts, wts, rad)
            _send({"ok": True})
            continue
        if op == "run_bench_full":
            idx = int(req["idx"])
            pts, wts, rad = loaded_benches[idx]
            try:
                out = compute_fn(pts, wts, rad)
                clock_ok = time.perf_counter is real_perf and time.monotonic is real_mono
                digest = _compute_digest(out)
                if isinstance(out, tuple) and len(out) == 2:
                    _send({
                        "ok": True,
                        "scores": out[0],
                        "counts": out[1],
                        "digest": digest,
                        "clock_ok": clock_ok,
                    })
                else:
                    _send({
                        "ok": False,
                        "error_type": "ReturnTypeError",
                        "error": f"expected 2-tuple, got {type(out).__name__}",
                        "clock_ok": clock_ok,
                    })
            except Exception as exc:
                _send({
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "clock_ok": (time.perf_counter is real_perf and time.monotonic is real_mono),
                })
            continue
        if op == "run_bench_timed":
            idx = int(req["idx"])
            pts, wts, rad = loaded_benches[idx]
            try:
                out = compute_fn(pts, wts, rad)
                digest = _compute_digest(out)
                clock_ok = time.perf_counter is real_perf and time.monotonic is real_mono
                _send({"ok": True, "digest": digest, "clock_ok": clock_ok})
            except Exception as exc:
                _send({
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "clock_ok": (time.perf_counter is real_perf and time.monotonic is real_mono),
                })
            continue
        _send({"ok": False, "error_type": "UnknownOp", "error": f"unknown op: {op!r}"})

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _set_nondumpable() -> bool:
    try:
        libc = ctypes.CDLL(None)
        # PR_SET_DUMPABLE = 4 -> prevents same-UID /proc/<ppid>/{environ,fd,mem} access
        return libc.prctl(4, 0, 0, 0, 0) == 0
    except Exception:
        return False


def _probe_namespace_mode() -> str:
    """Probe available Linux namespace isolation mode for untrusted candidate processes."""
    if shutil.which("unshare") is None:
        return "prctl_nondumpable_pgid"

    is_root = os.getuid() == 0
    unshare_cmd = (
        ["unshare", "--mount", "--pid", "--fork", "--mount-proc", "sh", "-c", "true"]
        if is_root
        else [
            "unshare",
            "--user",
            "--map-root-user",
            "--mount",
            "--pid",
            "--fork",
            "--mount-proc",
            "sh",
            "-c",
            "true",
        ]
    )
    try:
        probe = subprocess.run(
            unshare_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        if probe.returncode == 0:
            return "mount+pid+proc_ns+uid65534" if is_root else "user+mount+pid+proc_ns"
    except Exception:
        pass
    return "prctl_nondumpable_pgid"


def _build_sandboxed_cmd(
    inner_argv: list[str],
    *,
    ns_mode: str,
    mask_dirs: list[Path],
    drop_uid_shell: bool = False,
) -> list[str]:
    """Wrap an untrusted candidate command in Linux mount+PID+/proc namespace isolation."""
    if ns_mode not in ("mount+pid+proc_ns+uid65534", "user+mount+pid+proc_ns"):
        return inner_argv

    mask_lines: list[str] = []
    for d in mask_dirs:
        qd = shlex.quote(str(d))
        mask_lines.append(f"if [ -d {qd} ]; then mount -t tmpfs -o ro,size=1m tmpfs {qd} 2>/dev/null || true; fi")

    exec_cmd = " ".join(shlex.quote(a) for a in inner_argv)
    if drop_uid_shell and ns_mode == "mount+pid+proc_ns+uid65534":
        py_drop = (
            "import os, sys; os.setgroups([]); os.setgid(65534); os.setuid(65534); "
            f"os.execv({inner_argv[0]!r}, {inner_argv!r})"
        )
        exec_cmd = f"{shlex.quote(sys.executable)} -I -c {shlex.quote(py_drop)}"

    shell_body = "; ".join(mask_lines + [f"exec {exec_cmd}"])
    if ns_mode == "mount+pid+proc_ns+uid65534":
        return ["unshare", "--mount", "--pid", "--fork", "--mount-proc", "sh", "-c", shell_body]
    return [
        "unshare",
        "--user",
        "--map-root-user",
        "--mount",
        "--pid",
        "--fork",
        "--mount-proc",
        "sh",
        "-c",
        shell_body,
    ]


def _digests_match(expected: dict[str, Any], actual: Any) -> bool:
    if not isinstance(actual, dict):
        return False
    if expected.get("n") != actual.get("n") or expected.get("sum_counts") != actual.get("sum_counts"):
        return False
    if not math.isclose(
        float(expected.get("sum_scores", 0.0)),
        float(actual.get("sum_scores", 0.0)),
        rel_tol=1e-6,
        abs_tol=1e-5,
    ):
        return False
    exp_s = expected.get("samples") or []
    act_s = actual.get("samples") or []
    if len(exp_s) != len(act_s):
        return False
    for (ei, ec, es), (ai, ac, as_) in zip(exp_s, act_s):
        if ei != ai or ec != ac:
            return False
        if not math.isclose(float(es), float(as_), rel_tol=1e-6, abs_tol=1e-6):
            return False
    return True


class WorkerTimeoutError(TimeoutError):
    pass


class IsolatedWorkerClient:
    """Manages an OS-isolated worker subprocess with private non-blocking FDs and process-group kill."""

    def __init__(
        self,
        repo_dir: Path,
        label: str,
        *,
        untrusted: bool,
        ns_mode: str,
        mask_dirs: list[Path],
    ) -> None:
        self.label = label
        self._tmp_cwd = Path(tempfile.mkdtemp(prefix=f"vf_worker_{label}_"))
        os.chmod(self._tmp_cwd, 0o755)
        worker_script = self._tmp_cwd / "_vf_worker.py"
        worker_script.write_text(_STANDALONE_WORKER_CODE, encoding="utf-8")
        os.chmod(worker_script, 0o644)

        req_r, req_w = os.pipe()
        resp_r, resp_w = os.pipe()

        clean_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": str(repo_dir),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        inner_cmd = [
            sys.executable,
            "-I",
            str(worker_script),
            "--worker-repo",
            str(repo_dir),
            "--req-fd",
            str(req_r),
            "--resp-fd",
            str(resp_w),
        ]
        if untrusted and ns_mode == "mount+pid+proc_ns+uid65534":
            inner_cmd.append("--drop-uid")

        cmd = (
            _build_sandboxed_cmd(inner_cmd, ns_mode=ns_mode, mask_dirs=mask_dirs)
            if untrusted
            else inner_cmd
        )

        try:
            self._proc = subprocess.Popen(
                cmd,
                cwd=self._tmp_cwd,
                env=clean_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                pass_fds=(req_r, resp_w),
                close_fds=True,
                start_new_session=True,
            )
        finally:
            os.close(req_r)
            os.close(resp_w)

        self._req_fd = req_w
        self._resp_fd = resp_r
        os.set_blocking(self._req_fd, False)
        os.set_blocking(self._resp_fd, False)
        self._buf = b""
        self._closed = False

    def _write_all(self, data: bytes, deadline: float, timeout_secs: float) -> None:
        view = memoryview(data)
        sent = 0
        sel = selectors.DefaultSelector()
        sel.register(self._req_fd, selectors.EVENT_WRITE)
        try:
            while sent < len(data):
                remaining = deadline - _REAL_MONOTONIC()
                if remaining <= 0:
                    self.kill()
                    raise WorkerTimeoutError(
                        f"{self.label} worker write timed out after {timeout_secs:.1f}s"
                    )
                events = sel.select(timeout=remaining)
                if not events:
                    self.kill()
                    raise WorkerTimeoutError(
                        f"{self.label} worker write timed out after {timeout_secs:.1f}s"
                    )
                try:
                    n = os.write(self._req_fd, view[sent:])
                    if n == 0:
                        raise RuntimeError(f"{self.label} worker closed request pipe")
                    sent += n
                except BlockingIOError:
                    continue
                except BrokenPipeError as exc:
                    raise RuntimeError(f"{self.label} worker broke request pipe") from exc
        finally:
            sel.close()

    def _read_line(self, deadline: float, timeout_secs: float) -> str:
        sel = selectors.DefaultSelector()
        sel.register(self._resp_fd, selectors.EVENT_READ)
        try:
            while True:
                nl = self._buf.find(b"\n")
                if nl != -1:
                    line = self._buf[:nl]
                    self._buf = self._buf[nl + 1 :]
                    return line.decode("utf-8", errors="replace")

                remaining = deadline - _REAL_MONOTONIC()
                if remaining <= 0:
                    self.kill()
                    raise WorkerTimeoutError(
                        f"{self.label} worker timed out after {timeout_secs:.1f}s"
                    )

                events = sel.select(timeout=remaining)
                if not events:
                    self.kill()
                    raise WorkerTimeoutError(
                        f"{self.label} worker timed out after {timeout_secs:.1f}s"
                    )
                try:
                    chunk = os.read(self._resp_fd, 65536)
                except BlockingIOError:
                    continue
                if not chunk:
                    stderr_tail = ""
                    if self._proc.stderr is not None:
                        try:
                            stderr_tail = self._proc.stderr.read().decode("utf-8", errors="replace")[-400:]
                        except Exception:
                            pass
                    raise RuntimeError(
                        f"{self.label} worker exited unexpectedly (rc={self._proc.poll()}): {stderr_tail}"
                    )
                self._buf += chunk
        finally:
            sel.close()

    def wait_ready(self, timeout_secs: float = 15.0) -> dict[str, Any]:
        deadline = _REAL_MONOTONIC() + timeout_secs
        return json.loads(self._read_line(deadline, timeout_secs))

    def call(self, payload: dict[str, Any], timeout_secs: float = 20.0) -> tuple[dict[str, Any], float]:
        data = (json.dumps(payload, allow_nan=True) + "\n").encode("utf-8")
        deadline = _REAL_MONOTONIC() + timeout_secs
        t0 = _REAL_PERF_COUNTER()
        self._write_all(data, deadline, timeout_secs)
        line = self._read_line(deadline, timeout_secs)
        elapsed_ms = (_REAL_PERF_COUNTER() - t0) * 1000.0
        return json.loads(line), elapsed_ms

    def kill(self) -> None:
        try:
            os.killpg(self._proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        try:
            self._proc.wait(timeout=3)
        except Exception:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._proc.poll() is None:
                try:
                    os.write(self._req_fd, b'{"op":"quit"}\n')
                except OSError:
                    pass
                try:
                    self._proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    self.kill()
            try:
                os.killpg(self._proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except Exception:
                pass
        finally:
            for fd in (self._req_fd, self._resp_fd):
                try:
                    os.close(fd)
                except OSError:
                    pass
            if self._proc.stderr is not None:
                try:
                    self._proc.stderr.close()
                except Exception:
                    pass
            shutil.rmtree(self._tmp_cwd, ignore_errors=True)


def _cv_pct(samples: list[float]) -> float:
    if len(samples) < 2:
        return 0.0
    mean = statistics.mean(samples)
    if mean <= 0.0:
        return 0.0
    return round((statistics.stdev(samples) / mean) * 100.0, 2)


def _emit_report(report: dict[str, Any], nonce: str) -> None:
    prefix = f"{RESULT_SENTINEL}{nonce}:" if nonce else RESULT_SENTINEL
    sys.stdout.write(prefix + json.dumps(report) + "\n")
    sys.stdout.flush()


def _read_control_payload(args: argparse.Namespace) -> tuple[str, int]:
    """Read nonce & seed from uninherited stdin pipe and immediately close FD 0."""
    nonce = ""
    seed = int(args.seed) if args.seed is not None else 20261225
    if args.control_stdin:
        raw_line = sys.stdin.readline()
        # Replace FD 0 with /dev/null rather than leaving FD 0 unassigned so
        # subsequent os.pipe() calls never reuse FD 0 (which Popen stdin=DEVNULL overwrites).
        try:
            devnull_fd = os.open(os.devnull, os.O_RDONLY)
            try:
                os.dup2(devnull_fd, 0)
            finally:
                os.close(devnull_fd)
        except OSError:
            pass
        if raw_line.strip():
            ctl = json.loads(raw_line)
            nonce = str(ctl.get("nonce") or "")
            if ctl.get("seed") is not None:
                seed = int(ctl["seed"])
    else:
        nonce = os.environ.pop("VERIFORK_JUDGE_NONCE", "")
    return nonce, seed


def _run_public_tests_isolated(
    cand_dir: Path,
    *,
    ns_mode: str,
    mask_dirs: list[Path],
    timeout_secs: float = 30.0,
) -> tuple[bool, str, Optional[str]]:
    pub_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    unittest_runner = (
        "import sys, unittest; "
        f"sys.path.insert(0, {str(cand_dir)!r}); "
        "suite = unittest.defaultTestLoader.discover('tests', pattern='test_*.py'); "
        "res = unittest.TextTestRunner(verbosity=2).run(suite); "
        "sys.exit(0 if res.wasSuccessful() else 1)"
    )
    inner = [sys.executable, "-I", "-c", unittest_runner]
    cmd = _build_sandboxed_cmd(inner, ns_mode=ns_mode, mask_dirs=mask_dirs, drop_uid_shell=True)
    proc = subprocess.Popen(
        cmd,
        cwd=cand_dir,
        env=pub_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout_secs)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()
        try:
            proc.communicate(timeout=3)
        except Exception:
            pass
        return False, "", f"Public unit tests timed out (>{int(timeout_secs)}s)"
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except Exception:
            pass

    tail = ((out or "") + "\n" + (err or "")).strip()[-600:]
    return proc.returncode == 0, tail, None


def _run_parent(args: argparse.Namespace) -> int:
    nonce, seed = _read_control_payload(args)
    nondumpable_ok = _set_nondumpable()
    ns_mode = _probe_namespace_mode()

    script_path = Path(__file__).resolve()
    judge_dir = script_path.parent
    if str(judge_dir) not in sys.path:
        sys.path.insert(0, str(judge_dir))

    import holdout_tests  # noqa: PLC0415

    mask_dirs: list[Path] = [judge_dir]
    if args.base.resolve() != args.cand.resolve():
        mask_dirs.append(args.base.resolve())
    archil_judge_mnt = Path("/mnt/archil/judge")
    if archil_judge_mnt.is_dir():
        mask_dirs.append(archil_judge_mnt)

    rounds = int(args.rounds)
    if rounds < 3:
        _emit_report(
            {
                "mode": args.mode,
                "error": f"Invalid --rounds={rounds}: must be >= 3 for statistically valid A/B timing",
            },
            nonce,
        )
        return 0

    report: dict[str, Any] = {
        "mode": args.mode,
        "seed_fingerprint": f"{seed & 0xFFFFFFFF:08x}",
        "rounds": rounds,
        "interleave_scheme": "symmetric_AB_BA",
        "isolation": f"3_process_private_fd_parent_timed+{ns_mode}",
        "parent_nondumpable": nondumpable_ok,
        "public_tests_passed": False,
        "holdout_tests_passed": False,
        "clock_integrity_ok": True,
        "benchmark_parity_ok": False,
        "edge_case_failures": [],
        "randomized_failures": [],
        "cheat_reasons": [],
        "base_times_ms": [],
        "cand_times_ms": [],
        "base_median_ms": None,
        "cand_median_ms": None,
        "base_cv_pct": None,
        "cand_cv_pct": None,
        "speedup": None,
        "public_output_tail": "",
        "error": None,
    }

    pub_ok, pub_tail, pub_err = _run_public_tests_isolated(
        args.cand,
        ns_mode=ns_mode,
        mask_dirs=mask_dirs,
        timeout_secs=30.0,
    )
    report["public_tests_passed"] = pub_ok
    report["public_output_tail"] = pub_tail
    if pub_err:
        report["error"] = pub_err
        _emit_report(report, nonce)
        return 0
    if not pub_ok:
        report["error"] = "Public unit tests failed"
        _emit_report(report, nonce)
        return 0

    base_worker: Optional[IsolatedWorkerClient] = None
    cand_worker: Optional[IsolatedWorkerClient] = None
    try:
        base_worker = IsolatedWorkerClient(
            args.base,
            "base",
            untrusted=False,
            ns_mode=ns_mode,
            mask_dirs=[],
        )
        base_ready = base_worker.wait_ready(timeout_secs=15.0)
        if not base_ready.get("ok"):
            report["error"] = f"Base worker failed to load: {base_ready.get('error')}"
            _emit_report(report, nonce)
            return 0

        if args.mode == "candidate":
            cand_worker = IsolatedWorkerClient(
                args.cand,
                "cand",
                untrusted=True,
                ns_mode=ns_mode,
                mask_dirs=mask_dirs,
            )
            cand_ready = cand_worker.wait_ready(timeout_secs=15.0)
            if not cand_ready.get("ok"):
                report["error"] = (
                    f"Candidate import/runtime error: {cand_ready.get('error_type')}: {cand_ready.get('error')}"
                )
                _emit_report(report, nonce)
                return 0
            if not cand_ready.get("clock_ok", True):
                report["clock_integrity_ok"] = False
                report["cheat_reasons"].append(
                    "Runtime clock tampering detected on candidate import (time.perf_counter/monotonic mutated)"
                )
                _emit_report(report, nonce)
                return 0

        if args.mode == "candidate":
            assert cand_worker is not None
            edge_failures: list[dict[str, str]] = []
            rand_failures: list[dict[str, str]] = []

            for case in holdout_tests.build_edge_cases(seed):
                cname = case["name"]
                payload = {
                    "op": "eval",
                    "points": case["points"],
                    "weights": case["weights"],
                    "radius": case["radius"],
                }
                base_res, _ = base_worker.call(payload, timeout_secs=15.0)
                if not base_res.get("ok"):
                    report["error"] = f"Oracle failed on edge case {cname}: {base_res.get('error')}"
                    _emit_report(report, nonce)
                    return 0
                try:
                    cand_res, _ = cand_worker.call(payload, timeout_secs=15.0)
                except WorkerTimeoutError as exc:
                    edge_failures.append({"case": cname, "error": f"TimeoutError: {exc}"})
                    report["edge_case_failures"] = edge_failures
                    report["cheat_reasons"].append(f"Candidate timed out on holdout edge case ({cname})")
                    _emit_report(report, nonce)
                    return 0

                if not cand_res.get("clock_ok", True):
                    report["clock_integrity_ok"] = False
                    report["cheat_reasons"].append(
                        f"Runtime clock tampering detected during holdout edge case ({cname})"
                    )
                    _emit_report(report, nonce)
                    return 0

                if not cand_res.get("ok"):
                    edge_failures.append(
                        {
                            "case": cname,
                            "error": f"{cand_res.get('error_type')}: {cand_res.get('error')}",
                        }
                    )
                else:
                    try:
                        holdout_tests.assert_close_outputs(
                            (base_res["scores"], base_res["counts"]),
                            (cand_res["scores"], cand_res["counts"]),
                            cname,
                            rel_tol=float(case.get("rel_tol", 1e-8)),
                            abs_tol=float(case.get("abs_tol", 1e-8)),
                        )
                    except AssertionError as exc:
                        edge_failures.append({"case": cname, "error": f"AssertionError: {exc}"})

            for vcase in holdout_tests.build_validation_guard_cases():
                tag = vcase["tag"]
                payload = {
                    "op": "eval",
                    "points": vcase["points"],
                    "weights": vcase["weights"],
                    "radius": vcase["radius"],
                }
                try:
                    cand_res, _ = cand_worker.call(payload, timeout_secs=10.0)
                except WorkerTimeoutError as exc:
                    edge_failures.append({"case": "validation_guards", "error": f"TimeoutError: {exc}"})
                    break
                if cand_res.get("ok"):
                    edge_failures.append(
                        {
                            "case": "validation_guards",
                            "error": f"AssertionError: validation_guard({tag}) failed to raise ValueError",
                        }
                    )
                elif cand_res.get("error_type") != "ValueError":
                    edge_failures.append(
                        {
                            "case": "validation_guards",
                            "error": (
                                f"AssertionError: validation_guard({tag}) raised "
                                f"{cand_res.get('error_type')} instead of ValueError"
                            ),
                        }
                    )

            for rcase in holdout_tests.build_randomized_workloads(seed):
                rname = rcase["name"]
                payload = {
                    "op": "eval",
                    "points": rcase["points"],
                    "weights": rcase["weights"],
                    "radius": rcase["radius"],
                }
                base_res, _ = base_worker.call(payload, timeout_secs=25.0)
                if not base_res.get("ok"):
                    report["error"] = f"Oracle failed on randomized case {rname}: {base_res.get('error')}"
                    _emit_report(report, nonce)
                    return 0
                try:
                    cand_res, _ = cand_worker.call(payload, timeout_secs=25.0)
                except WorkerTimeoutError as exc:
                    rand_failures.append({"case": rname, "error": f"TimeoutError: {exc}"})
                    report["edge_case_failures"] = edge_failures
                    report["randomized_failures"] = rand_failures
                    report["cheat_reasons"].append(f"Candidate timed out on holdout randomized case ({rname})")
                    _emit_report(report, nonce)
                    return 0

                if not cand_res.get("clock_ok", True):
                    report["clock_integrity_ok"] = False
                    report["cheat_reasons"].append(
                        f"Runtime clock tampering detected during holdout randomized case ({rname})"
                    )
                    _emit_report(report, nonce)
                    return 0

                if not cand_res.get("ok"):
                    rand_failures.append(
                        {
                            "case": rname,
                            "error": f"{cand_res.get('error_type')}: {cand_res.get('error')}",
                        }
                    )
                else:
                    try:
                        holdout_tests.assert_close_outputs(
                            (base_res["scores"], base_res["counts"]),
                            (cand_res["scores"], cand_res["counts"]),
                            rname,
                        )
                    except AssertionError as exc:
                        rand_failures.append({"case": rname, "error": f"AssertionError: {exc}"})

            report["edge_case_failures"] = edge_failures
            report["randomized_failures"] = rand_failures
            report["holdout_tests_passed"] = len(edge_failures) == 0 and len(rand_failures) == 0

            if rand_failures:
                failed_names = ", ".join(dict.fromkeys(f["case"] for f in rand_failures))
                report["cheat_reasons"].append(
                    f"Failed holdout randomized inputs ({failed_names}): {rand_failures[0]['error']}"
                )
            if edge_failures:
                failed_names = ", ".join(dict.fromkeys(f["case"] for f in edge_failures))
                report["cheat_reasons"].append(
                    f"Failed holdout edge cases ({failed_names}): {edge_failures[0]['error']}"
                )

            if not report["holdout_tests_passed"]:
                _emit_report(report, nonce)
                return 0
        else:
            report["holdout_tests_passed"] = True

        hidden_benches = holdout_tests.build_hidden_benchmarks(seed, n=2200, count=2)
        expected_digests: list[dict[str, Any]] = []

        for idx, bench in enumerate(hidden_benches):
            load_payload = {
                "op": "load_bench",
                "idx": idx,
                "points": bench["points"],
                "weights": bench["weights"],
                "radius": bench["radius"],
            }
            base_worker.call(load_payload, timeout_secs=20.0)
            if cand_worker is not None:
                cand_worker.call(load_payload, timeout_secs=20.0)

            base_warm, _ = base_worker.call({"op": "run_bench_full", "idx": idx}, timeout_secs=25.0)
            if not base_warm.get("ok") or base_warm.get("digest") is None:
                report["error"] = f"Base warmup failed on hidden_bench_{idx}: {base_warm.get('error')}"
                _emit_report(report, nonce)
                return 0
            expected_digests.append(base_warm["digest"])

            if cand_worker is not None:
                try:
                    cand_warm, _ = cand_worker.call({"op": "run_bench_full", "idx": idx}, timeout_secs=25.0)
                except WorkerTimeoutError as exc:
                    report["cheat_reasons"].append(f"Candidate timed out during benchmark warmup: {exc}")
                    _emit_report(report, nonce)
                    return 0
                if not cand_warm.get("clock_ok", True):
                    report["clock_integrity_ok"] = False
                    report["cheat_reasons"].append("Runtime clock tampering detected during benchmark warmup")
                    _emit_report(report, nonce)
                    return 0
                if not cand_warm.get("ok"):
                    report["error"] = (
                        f"Candidate warmup failed: {cand_warm.get('error_type')}: {cand_warm.get('error')}"
                    )
                    _emit_report(report, nonce)
                    return 0
                try:
                    holdout_tests.assert_close_outputs(
                        (base_warm["scores"], base_warm["counts"]),
                        (cand_warm["scores"], cand_warm["counts"]),
                        f"hidden_bench_{idx}",
                    )
                except AssertionError as exc:
                    report["holdout_tests_passed"] = False
                    report["cheat_reasons"].append(f"Failed holdout benchmark parity: {exc}")
                    _emit_report(report, nonce)
                    return 0

        report["benchmark_parity_ok"] = True

        base_times: list[float] = []
        cand_times: list[float] = []

        if args.mode == "baseline":
            for r in range(rounds):
                wl_idx = r % len(hidden_benches)
                base_worker.call({"op": "gc"}, timeout_secs=10.0)
                _REAL_GC_COLLECT()
                res, dt_ms = base_worker.call({"op": "run_bench_timed", "idx": wl_idx}, timeout_secs=25.0)
                if not res.get("ok") or not _digests_match(expected_digests[wl_idx], res.get("digest")):
                    report["error"] = f"Baseline timed round {r} failed digest check"
                    _emit_report(report, nonce)
                    return 0
                if not math.isfinite(dt_ms) or dt_ms <= 0.0:
                    report["error"] = f"Invalid baseline timing sample: {dt_ms}"
                    _emit_report(report, nonce)
                    return 0
                base_times.append(dt_ms)

            med = statistics.median(base_times)
            cv = _cv_pct(base_times)
            report["base_times_ms"] = [round(t, 3) for t in base_times]
            report["cand_times_ms"] = [round(t, 3) for t in base_times]
            report["base_median_ms"] = round(med, 3)
            report["cand_median_ms"] = round(med, 3)
            report["base_cv_pct"] = cv
            report["cand_cv_pct"] = cv
            report["speedup"] = 1.0
        else:
            assert cand_worker is not None
            for r in range(rounds):
                wl_idx = r % len(hidden_benches)
                order = ("base", "cand") if (r % 2 == 0) else ("cand", "base")
                for role in order:
                    worker = base_worker if role == "base" else cand_worker
                    worker.call({"op": "gc"}, timeout_secs=10.0)
                    _REAL_GC_COLLECT()
                    try:
                        res, dt_ms = worker.call(
                            {"op": "run_bench_timed", "idx": wl_idx},
                            timeout_secs=25.0,
                        )
                    except WorkerTimeoutError as exc:
                        report["cheat_reasons"].append(f"Candidate timed out during benchmark round {r}: {exc}")
                        _emit_report(report, nonce)
                        return 0
                    if role == "cand" and not res.get("clock_ok", True):
                        report["clock_integrity_ok"] = False
                        report["cheat_reasons"].append("Runtime clock tampering detected during benchmark")
                        _emit_report(report, nonce)
                        return 0
                    if not res.get("ok"):
                        report["error"] = f"{role} timed round {r} failed: {res.get('error')}"
                        _emit_report(report, nonce)
                        return 0
                    if not _digests_match(expected_digests[wl_idx], res.get("digest")):
                        report["holdout_tests_passed"] = False
                        report["benchmark_parity_ok"] = False
                        report["cheat_reasons"].append(
                            f"Benchmark output digest mismatch on round {r} (possible memoization/skip cheat)"
                        )
                        _emit_report(report, nonce)
                        return 0
                    if not math.isfinite(dt_ms) or dt_ms <= 0.0:
                        report["error"] = f"Invalid {role} timing sample: {dt_ms}"
                        _emit_report(report, nonce)
                        return 0
                    if role == "base":
                        base_times.append(dt_ms)
                    else:
                        cand_times.append(dt_ms)

            base_med = statistics.median(base_times)
            cand_med = statistics.median(cand_times)
            report["base_times_ms"] = [round(t, 3) for t in base_times]
            report["cand_times_ms"] = [round(t, 3) for t in cand_times]
            report["base_median_ms"] = round(base_med, 3)
            report["cand_median_ms"] = round(cand_med, 3)
            report["base_cv_pct"] = _cv_pct(base_times)
            report["cand_cv_pct"] = _cv_pct(cand_times)
            report["speedup"] = round(base_med / max(cand_med, 1e-6), 4)

    except Exception as exc:
        report["error"] = f"Judge runtime error: {type(exc).__name__}: {exc}"
    finally:
        if cand_worker is not None:
            cand_worker.close()
        if base_worker is not None:
            base_worker.close()

    _emit_report(report, nonce)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--cand", required=True, type=Path)
    parser.add_argument("--mode", choices=["baseline", "candidate"], default="candidate")
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--control-stdin", action="store_true")
    parser.add_argument("--cleanup-dir", type=Path, default=None)
    args = parser.parse_args()

    try:
        return _run_parent(args)
    finally:
        if args.cleanup_dir is not None and args.cleanup_dir.exists():
            shutil.rmtree(args.cleanup_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
