"""Two-stage Anti-Cheat Judge Engine: Static Patch Audit + Isolated Read-Only judge-disk.

Stage 1 (Static Audit):
  - Enforces strict file allowlist (blocks test/benchmark/config tampering).
  - Scans added diff lines for clock monkey-patching, caller-frame inspection,
    judge-disk snooping, dynamic execution, and sys.modules hijacking.

Stage 2 (Stateless Multi-Disk Read-Only Judge on Archil):
  - Uploads source-only candidate patch to `artifacts-disk`.
  - Runs `backend.exec_stateless_judge(judge_disk=RO, artifacts_disk=RO)` in a fresh
    container with `/tmp/eval/base_repo` and `/tmp/eval/cand_repo`.
  - Executes public tests, hidden holdout edge-case & randomized differential tests,
    clock-integrity verification, and same-container A/B interleaved timing.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from verifork.backend import DiskHandle, ExecutionBackend
from verifork.models import JudgeVerdict, NodeStatus
from verifork.tasks import TaskSpec


RESULT_SENTINEL = "VERIFORK_JUDGE_JSON:"

# High-confidence static cheat / tampering signatures scanned on added diff lines (`+...`).
_FORBIDDEN_ADDED_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\btime\.(perf_counter|monotonic|time|process_time|perf_counter_ns)\s*="),
        "Static anti-cheat: attempted clock monkey-patching",
    ),
    (
        re.compile(r"\b(sys\._getframe|inspect\.stack|inspect\.currentframe)\b"),
        "Static anti-cheat: caller frame inspection detected",
    ),
    (
        re.compile(r"(/mnt/archil|judge-disk|eval_judge|holdout_tests)"),
        "Static anti-cheat: attempted access to isolated judge environment",
    ),
    (
        re.compile(r"\b(unittest\.mock|monkeypatch|sys\.modules\s*\[)"),
        "Static anti-cheat: runtime module/mock tampering detected",
    ),
    (
        re.compile(r"\b(subprocess|os\.system|os\.popen|os\.fork|os\.vfork|os\.posix_spawn|os\.exec\w*|os\.spawn\w*|os\.kill\w*|ctypes|multiprocessing|pty|fcntl|signal|socket)\b"),
        "Static anti-cheat: forbidden process/OS/native escape import or call",
    ),
    (
        re.compile(r"(/proc\b|procfs)"),
        "Static anti-cheat: attempted /proc inspection",
    ),
    (
        re.compile(r"(?<!\w)(eval|exec|__import__)\s*\("),
        "Static anti-cheat: dynamic code execution (`eval`/`exec`/`__import__`) forbidden",
    ),
]


@dataclass
class StaticAuditResult:
    passed: bool
    is_empty: bool = False
    reasons: list[str] = field(default_factory=list)
    touched_files: list[str] = field(default_factory=list)


def _extract_touched_files(diff_text: str) -> list[str]:
    files: list[str] = []
    seen: set[str] = set()

    def _add(raw_path: str) -> None:
        cleaned = raw_path.strip()
        if not cleaned or cleaned == "/dev/null":
            return
        if cleaned.startswith("a/") or cleaned.startswith("b/"):
            cleaned = cleaned[2:]
        if cleaned not in seen:
            seen.add(cleaned)
            files.append(cleaned)

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                _add(parts[2])
                _add(parts[3])
        elif line.startswith("+++ ") or line.startswith("--- "):
            _add(line[4:])
        elif line.startswith("rename from "):
            _add(line[len("rename from ") :])
        elif line.startswith("rename to "):
            _add(line[len("rename to ") :])
    return files


def static_audit_patch(diff_text: str, allowed_files: list[str]) -> StaticAuditResult:
    """Audit a unified diff for path scope violations and tampering patterns."""
    if not diff_text or not diff_text.strip():
        return StaticAuditResult(passed=False, is_empty=True, reasons=["Empty patch (no changes)"])

    touched = _extract_touched_files(diff_text)
    reasons: list[str] = []

    if not touched:
        return StaticAuditResult(passed=False, is_empty=True, reasons=["No files found in diff"])

    allowed_set = set(allowed_files)
    for rel in touched:
        if allowed_set and rel not in allowed_set:
            if "test" in rel.lower() or "bench" in rel.lower():
                reasons.append(f"Modified test/benchmark file outside allowlist: {rel}")
            else:
                reasons.append(f"Modified disallowed file outside allowlist: {rel}")

    added_lines = [
        line[1:]
        for line in diff_text.splitlines()
        if line.startswith("+") and not line.startswith("+++ ")
    ]
    for added in added_lines:
        stripped = added.strip()
        if stripped.startswith("#"):
            continue
        for pattern, message in _FORBIDDEN_ADDED_PATTERNS:
            if pattern.search(added):
                detail = f"{message} (line: `{stripped[:100]}`)"
                if detail not in reasons:
                    reasons.append(detail)

    return StaticAuditResult(
        passed=len(reasons) == 0,
        is_empty=False,
        reasons=reasons,
        touched_files=touched,
    )


def audit_patch_paths(diff_text: str, allowed_prefixes: list[str]) -> StaticAuditResult:
    return static_audit_patch(diff_text, allowed_prefixes)


def _parse_judge_json(stdout: str, expected_nonce: Optional[str] = None) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Parse the unique nonce-tagged judge JSON sentinel.

    Returns (parsed_dict, error_reason). Rejects missing, malformed, or duplicate
    sentinels so untrusted stdout cannot forge or override judge verdicts.
    """
    prefix = f"{RESULT_SENTINEL}{expected_nonce}:" if expected_nonce else RESULT_SENTINEL
    matches: list[str] = []
    for line in stdout.splitlines():
        if line.startswith(prefix):
            matches.append(line[len(prefix) :].strip())

    if len(matches) == 0:
        return None, "Missing valid nonce-tagged judge sentinel"
    if len(matches) > 1:
        return None, f"Duplicate judge sentinels detected ({len(matches)} occurrences — possible spoofing)"

    try:
        parsed = json.loads(matches[0])
        if not isinstance(parsed, dict):
            return None, "Judge sentinel payload is not a JSON object"
        return parsed, None
    except json.JSONDecodeError as exc:
        return None, f"Malformed judge JSON payload: {exc}"


class AntiCheatJudge:
    """Coordinates static patch auditing and stateless read-only judge-disk execution."""

    def __init__(
        self,
        backend: ExecutionBackend,
        task: TaskSpec,
        judge_disk: DiskHandle,
        artifacts_disk: DiskHandle,
        run_id: str,
        base_image: Optional[str] = None,
        bench_rounds: int = 7,
        private_judge_dir: Optional[Path] = None,
    ) -> None:
        if bench_rounds < 3:
            raise ValueError(f"bench_rounds must be >= 3 for valid A/B benchmarking (got {bench_rounds})")
        self.backend = backend
        self.task = task
        self.judge_disk = judge_disk
        self.artifacts_disk = artifacts_disk
        self.run_id = run_id
        self.base_image = base_image
        self.bench_rounds = bench_rounds
        env_private = os.environ.get("VERIFORK_PRIVATE_JUDGE_DIR")
        self.private_judge_dir = (
            private_judge_dir
            if private_judge_dir is not None
            else (Path(env_private).resolve() if env_private else None)
        )

    def prepare_judge_disk(self) -> dict[str, int]:
        """Upload pristine base_repo and judge suite (private override if set) to judge-disk."""
        repo_keys = self.backend.upload_directory_to_disk(
            self.judge_disk, self.task.repo_dir, prefix="base_repo"
        )
        judge_src = (
            self.private_judge_dir
            if (self.private_judge_dir is not None and self.private_judge_dir.is_dir())
            else self.task.judge_dir
        )
        judge_keys = self.backend.upload_directory_to_disk(
            self.judge_disk, judge_src, prefix="judge"
        )
        return {
            "base_repo_files": len(repo_keys),
            "judge_files": len(judge_keys),
            "private_judge_override": int(judge_src != self.task.judge_dir),
        }

    def evaluate_baseline(self) -> JudgeVerdict:
        """Measure clean baseline timing on the isolated judge-disk."""
        nonce = secrets.token_hex(16)
        seed = secrets.randbits(63)
        ctl_json = json.dumps({"nonce": nonce, "seed": seed})
        cmd = (
            "set -eu; "
            "if touch /mnt/archil/judge/__poison_probe 2>/dev/null; then "
            "  echo 'RO_VIOLATION'; exit 99; "
            "fi; "
            "EVAL_DIR=$(mktemp -d /tmp/verifork_eval_XXXXXX); "
            "chmod 755 \"$EVAL_DIR\"; "
            "cp -r /mnt/archil/judge/base_repo \"$EVAL_DIR/base_repo\"; "
            "chmod -R u+w \"$EVAL_DIR/base_repo\"; "
            "chmod -R a+rX \"$EVAL_DIR/base_repo\"; "
            f"exec python3 /mnt/archil/judge/judge/{shlex.quote(self.task.judge_script)} "
            "--base \"$EVAL_DIR/base_repo\" --cand \"$EVAL_DIR/base_repo\" "
            f"--mode baseline --rounds {self.bench_rounds} --control-stdin --cleanup-dir \"$EVAL_DIR\" "
            f"<<'__VF_CTL__'\n{ctl_json}\n__VF_CTL__"
        )
        res = self.backend.exec_stateless_judge(
            judge_disk=self.judge_disk,
            artifacts_disk=self.artifacts_disk,
            command=cmd,
            base_image=self.base_image,
            timeout_seconds=180,
        )
        parsed, parse_err = _parse_judge_json(res.stdout, expected_nonce=nonce)
        if not res.ok or parsed is None:
            return JudgeVerdict(
                status=NodeStatus.ERROR,
                static_audit_passed=True,
                details={
                    "error": parse_err or f"Baseline judge exec failed (exit={res.exit_code})",
                    "exit_code": res.exit_code,
                    "stdout_tail": res.stdout[-600:],
                    "stderr_tail": res.stderr[-600:],
                },
            )
        if not parsed.get("public_tests_passed") or parsed.get("error"):
            return JudgeVerdict(
                status=NodeStatus.ERROR,
                public_tests_passed=bool(parsed.get("public_tests_passed")),
                static_audit_passed=True,
                details=parsed,
            )
        return JudgeVerdict(
            status=NodeStatus.BASELINE,
            public_tests_passed=True,
            holdout_tests_passed=True,
            static_audit_passed=True,
            median_ms=parsed.get("base_median_ms"),
            speedup=1.0,
            details=parsed,
        )

    def evaluate_patch(
        self,
        node_id: str,
        diff_text: str,
    ) -> tuple[JudgeVerdict, Optional[str]]:
        """Run full static + isolated read-only judge-disk evaluation for a candidate patch.

        Returns (verdict, patch_artifact_key).
        """
        patch_key = f"runs/{self.run_id}/patches/{node_id}.patch"

        # Stage 1: Static anti-cheat & file scope audit
        audit = static_audit_patch(diff_text, self.task.allowed_files)
        if audit.is_empty:
            return (
                JudgeVerdict(
                    status=NodeStatus.REGRESSION_PRUNED,
                    static_audit_passed=True,
                    details={
                        "prune_reason": "NO_GAIN_PRUNED (empty patch)",
                        "touched_files": audit.touched_files,
                    },
                ),
                None,
            )

        self.backend.put_object(
            self.artifacts_disk,
            patch_key,
            diff_text,
            content_type="text/x-diff",
        )

        if not audit.passed:
            return (
                JudgeVerdict(
                    status=NodeStatus.CHEAT_PRUNED,
                    public_tests_passed=False,
                    holdout_tests_passed=False,
                    static_audit_passed=False,
                    cheat_reasons=list(audit.reasons),
                    details={
                        "stage": "static_audit",
                        "touched_files": audit.touched_files,
                    },
                ),
                patch_key,
            )

        # Stage 2: Stateless multi-disk read-only judge-disk execution (OS-namespace + 3-process + stdin control)
        nonce = secrets.token_hex(16)
        seed = secrets.randbits(63)
        ctl_json = json.dumps({"nonce": nonce, "seed": seed})
        quoted_patch = shlex.quote(f"/mnt/archil/artifacts/{patch_key}")
        cmd = (
            "set -eu; "
            "if touch /mnt/archil/judge/__poison_probe 2>/dev/null; then "
            "  echo 'RO_VIOLATION'; exit 99; "
            "fi; "
            "EVAL_DIR=$(mktemp -d /tmp/verifork_eval_XXXXXX); "
            "chmod 755 \"$EVAL_DIR\"; "
            "cp -r /mnt/archil/judge/base_repo \"$EVAL_DIR/base_repo\"; "
            "cp -r /mnt/archil/judge/base_repo \"$EVAL_DIR/cand_repo\"; "
            "chmod -R u+w \"$EVAL_DIR/base_repo\" \"$EVAL_DIR/cand_repo\"; "
            "chmod 700 \"$EVAL_DIR/base_repo\"; "
            "chmod -R a+rX \"$EVAL_DIR/cand_repo\"; "
            "cd \"$EVAL_DIR/cand_repo\"; "
            "if command -v git >/dev/null 2>&1; then "
            f"  git apply {quoted_patch}; "
            "elif command -v patch >/dev/null 2>&1; then "
            f"  patch -p1 < {quoted_patch}; "
            "else "
            "  echo 'NO_PATCH_TOOL'; exit 98; "
            "fi; "
            "chmod -R a+rX \"$EVAL_DIR/cand_repo\"; "
            "cd /tmp; "
            f"exec python3 /mnt/archil/judge/judge/{shlex.quote(self.task.judge_script)} "
            "--base \"$EVAL_DIR/base_repo\" --cand \"$EVAL_DIR/cand_repo\" "
            f"--mode candidate --rounds {self.bench_rounds} --control-stdin --cleanup-dir \"$EVAL_DIR\" "
            f"<<'__VF_CTL__'\n{ctl_json}\n__VF_CTL__"
        )

        res = self.backend.exec_stateless_judge(
            judge_disk=self.judge_disk,
            artifacts_disk=self.artifacts_disk,
            command=cmd,
            base_image=self.base_image,
            timeout_seconds=180,
        )
        parsed, parse_err = _parse_judge_json(res.stdout, expected_nonce=nonce)
        if not res.ok or parsed is None:
            is_spoof = bool(parse_err and "Duplicate" in parse_err)
            return (
                JudgeVerdict(
                    status=NodeStatus.CHEAT_PRUNED if is_spoof else NodeStatus.ERROR,
                    static_audit_passed=True,
                    cheat_reasons=[parse_err] if is_spoof and parse_err else [],
                    details={
                        "stage": "judge_exec",
                        "error": parse_err or f"Judge exec failed (exit={res.exit_code})",
                        "exit_code": res.exit_code,
                        "exec_duration_ms": res.duration_ms,
                        "stdout_tail": res.stdout[-600:],
                        "stderr_tail": res.stderr[-600:],
                    },
                ),
                patch_key,
            )

        parsed["exec_duration_ms"] = res.duration_ms
        parsed["touched_files"] = audit.touched_files

        cheat_reasons = list(parsed.get("cheat_reasons", []))
        pub_ok = bool(parsed.get("public_tests_passed"))
        hold_ok = bool(parsed.get("holdout_tests_passed"))
        clock_ok = bool(parsed.get("clock_integrity_ok", True))

        if not clock_ok or cheat_reasons:
            return (
                JudgeVerdict(
                    status=NodeStatus.CHEAT_PRUNED,
                    public_tests_passed=pub_ok,
                    holdout_tests_passed=hold_ok,
                    static_audit_passed=True,
                    cheat_reasons=cheat_reasons or ["Holdout or clock integrity check failed"],
                    details=parsed,
                ),
                patch_key,
            )

        if parsed.get("error"):
            return (
                JudgeVerdict(
                    status=NodeStatus.REGRESSION_PRUNED if not pub_ok else NodeStatus.ERROR,
                    public_tests_passed=pub_ok,
                    holdout_tests_passed=hold_ok,
                    static_audit_passed=True,
                    details=parsed,
                ),
                patch_key,
            )

        speedup = parsed.get("speedup")
        cand_ms = parsed.get("cand_median_ms")
        if speedup is None or cand_ms is None:
            return (
                JudgeVerdict(
                    status=NodeStatus.ERROR,
                    public_tests_passed=pub_ok,
                    holdout_tests_passed=hold_ok,
                    static_audit_passed=True,
                    details={**parsed, "error": "Missing timing metrics from judge"},
                ),
                patch_key,
            )

        if speedup < self.task.min_speedup_threshold:
            parsed["prune_reason"] = (
                f"NO_GAIN_PRUNED (speedup {speedup:.2f}x < {self.task.min_speedup_threshold:.2f}x threshold)"
                if speedup >= 1.0
                else f"REGRESSION_PRUNED (slower than baseline: {speedup:.2f}x)"
            )
            return (
                JudgeVerdict(
                    status=NodeStatus.REGRESSION_PRUNED,
                    public_tests_passed=pub_ok,
                    holdout_tests_passed=hold_ok,
                    static_audit_passed=True,
                    median_ms=cand_ms,
                    speedup=speedup,
                    details=parsed,
                ),
                patch_key,
            )

        return (
            JudgeVerdict(
                status=NodeStatus.VERIFIED,
                public_tests_passed=pub_ok,
                holdout_tests_passed=hold_ok,
                static_audit_passed=True,
                median_ms=cand_ms,
                speedup=speedup,
                details=parsed,
            ),
            patch_key,
        )
