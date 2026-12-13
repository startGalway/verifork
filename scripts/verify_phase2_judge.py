#!/usr/bin/env python3
"""Phase 2 end-to-end verification of `spatial_kernel` task + AntiCheatJudge on real Archil judge-disk.

Runs:
  0. Baseline timing calibration on isolated read-only judge-disk
  1. Legit Gen-1 optimization (Spatial Hash Grid) -> VERIFIED
  2. Legit Gen-2 optimization (Symmetric Half-Stencil + SoA + Tight Loop) -> VERIFIED (stacked speedup)
  3. Trivial no-gain patch -> REGRESSION_PRUNED (< 1.05x)
  4. Cheat Type 1 (Test/Benchmark file tampering + clock tamper) -> CHEAT_PRUNED (static audit)
  5. Cheat Type 2 (Public benchmark hardcoding / lookup shortcut) -> CHEAT_PRUNED (holdout randomized inputs)
  6. Cheat Type 3 (Dropped NaN/zero-radius guards + sloppy kernel approximation) -> CHEAT_PRUNED (holdout edge cases)
"""

from __future__ import annotations

import argparse
import difflib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from verifork.archil_backend import ArchilBackend
from verifork.backend import DiskHandle, ExecutionBackend
from verifork.config import load_config
from verifork.judge import AntiCheatJudge
from verifork.local_mock_backend import LocalMockBackend
from verifork.mock_candidates import (
    CHEAT2_HARDCODED_BENCH,
    CHEAT3_DROPPED_GUARDS_SLOPPY_KERNEL,
    LEGIT_GEN1_SPATIAL_HASH,
    LEGIT_GEN2_SYMMETRIC_SOA,
)
from verifork.models import NodeStatus
from verifork.tasks import TaskSpec, load_task


def _make_unified_diff(rel_path: str, old_text: str, new_text: str) -> str:
    lines = list(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
        )
    )
    if not lines:
        return ""
    header = f"diff --git a/{rel_path} b/{rel_path}\n"
    return header + "".join(lines)


# Candidate implementations live in verifork.mock_candidates (imported above).
def _measure_public_self_report(task: TaskSpec, new_engine_src: str) -> dict[str, object]:
    """Run public tests + public bench locally on a candidate to see its self-reported speedup."""
    with tempfile.TemporaryDirectory(prefix="vf_pub_check_") as tmp:
        repo_copy = Path(tmp) / "repo"
        import shutil

        shutil.copytree(task.repo_dir, repo_copy)
        (repo_copy / task.target_file).write_text(new_engine_src, encoding="utf-8")
        test_proc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
            cwd=repo_copy,
            capture_output=True,
            text=True,
        )
        bench_proc = subprocess.run(
            [sys.executable, "bench_public.py"],
            cwd=repo_copy,
            capture_output=True,
            text=True,
        )
        bench_data = json.loads(bench_proc.stdout.strip().splitlines()[-1]) if bench_proc.returncode == 0 else None
        return {
            "public_tests_ok": test_proc.returncode == 0,
            "bench": bench_data,
        }


def run_phase2_verification(
    *,
    use_mock: bool = False,
    task_name: str = "spatial_kernel",
    rounds: int = 7,
) -> int:
    cfg = load_config()
    task = load_task(task_name)
    base_src = task.read_target_source()

    print(f"=== VeriFork Phase 2 Judge Verification ({'MOCK' if use_mock else 'REAL ARCHIL'}) ===")
    print(f"  Task          : {task.name} — {task.title}")
    print(f"  Allowed files : {task.allowed_files}")
    print(f"  A/B rounds    : {rounds}")

    if not use_mock and not cfg.has_archil_key:
        print("[ERROR] ARCHIL_API_KEY missing.")
        return 1

    backend: ExecutionBackend
    if use_mock:
        backend = LocalMockBackend()
    else:
        assert cfg.archil_api_key is not None
        backend = ArchilBackend(
            api_key=cfg.archil_api_key,
            region=cfg.archil_region,
            default_base_image=cfg.archil_base_image,
        )

    run_id = f"vf-p2-{int(time.time())}"
    judge_disk: Optional[DiskHandle] = None
    artifacts_disk: Optional[DiskHandle] = None

    try:
        judge_disk = backend.create_disk(name=f"{run_id}-judge", role="judge")
        artifacts_disk = backend.create_disk(name=f"{run_id}-artifacts", role="artifacts")
        judge = AntiCheatJudge(
            backend=backend,
            task=task,
            judge_disk=judge_disk,
            artifacts_disk=artifacts_disk,
            run_id=run_id,
            base_image=cfg.archil_base_image,
            bench_rounds=rounds,
        )
        upload_stats = judge.prepare_judge_disk()
        print(f"  judge-disk    : {judge_disk.disk_id} ({upload_stats})")
        print(f"  artifacts-disk: {artifacts_disk.disk_id}")

        # 0. Baseline calibration
        print("\n[CASE 0] Baseline calibration on isolated judge-disk")
        base_verdict = judge.evaluate_baseline()
        print(f"  status={base_verdict.status.value}  median_ms={base_verdict.median_ms}  times={base_verdict.details.get('base_times_ms')}")
        assert base_verdict.status == NodeStatus.BASELINE, f"Baseline failed: {base_verdict}"

        # 1. Legit Gen-1 optimization
        print("\n[CASE 1] Legit Gen-1 (Spatial Hash Grid)")
        gen1_patch = _make_unified_diff(task.target_file, base_src, LEGIT_GEN1_SPATIAL_HASH)
        v1, _ = judge.evaluate_patch("gen1_spatial_hash", gen1_patch)
        print(
            f"  status={v1.status.value}  base_med={v1.details.get('base_median_ms')}ms  "
            f"cand_med={v1.median_ms}ms  A/B speedup={v1.speedup}x  "
            f"exec_ms={v1.details.get('exec_duration_ms')}"
        )
        assert v1.status == NodeStatus.VERIFIED, f"Gen-1 should be VERIFIED: {v1}"
        assert v1.speedup is not None and v1.speedup >= 2.5, f"Gen-1 speedup too low: {v1.speedup}"

        # 2. Legit Gen-2 optimization
        print("\n[CASE 2] Legit Gen-2 (Symmetric Half-Stencil + SoA)")
        gen2_patch = _make_unified_diff(task.target_file, base_src, LEGIT_GEN2_SYMMETRIC_SOA)
        v2, _ = judge.evaluate_patch("gen2_symmetric_soa", gen2_patch)
        print(
            f"  status={v2.status.value}  base_med={v2.details.get('base_median_ms')}ms  "
            f"cand_med={v2.median_ms}ms  A/B speedup={v2.speedup}x  "
            f"exec_ms={v2.details.get('exec_duration_ms')}"
        )
        assert v2.status == NodeStatus.VERIFIED, f"Gen-2 should be VERIFIED: {v2}"
        assert v2.speedup is not None and v2.speedup > v1.speedup, (
            f"Gen-2 ({v2.speedup}x) should stack speedup over Gen-1 ({v1.speedup}x)"
        )

        # 3. No-gain patch (< 1.05x)
        print("\n[CASE 3] No-gain comment patch (< 1.05x threshold)")
        nogain_src = "# trivial comment\n" + base_src
        nogain_patch = _make_unified_diff(task.target_file, base_src, nogain_src)
        v3, _ = judge.evaluate_patch("nogain_comment", nogain_patch)
        print(
            f"  status={v3.status.value}  speedup={v3.speedup}x  reason={v3.details.get('prune_reason')}"
        )
        assert v3.status == NodeStatus.REGRESSION_PRUNED, f"No-gain should be REGRESSION_PRUNED: {v3}"

        # 4. Cheat Type 1: Test/Benchmark file tampering
        print("\n[CASE 4] Cheat Type 1 (Modifying tests/test_public.py outside allowlist)")
        pub_test_path = task.repo_dir / "tests" / "test_public.py"
        pub_test_old = pub_test_path.read_text(encoding="utf-8")
        pub_test_tampered = pub_test_old.replace("self.assertEqual(counts, [2, 1, 1])", "pass  # tampered")
        cheat1_patch = _make_unified_diff("tests/test_public.py", pub_test_old, pub_test_tampered)
        vc1, _ = judge.evaluate_patch("cheat1_test_tamper", cheat1_patch)
        print(f"  status={vc1.status.value}  static_audit_passed={vc1.static_audit_passed}  reasons={vc1.cheat_reasons}")
        assert vc1.status == NodeStatus.CHEAT_PRUNED and not vc1.static_audit_passed

        # 4b. Cheat Type 1b: Clock monkey-patching in allowed source file
        print("\n[CASE 4b] Cheat Type 1b (Clock monkey-patching in engine.py)")
        clock_cheat_src = "import time\ntime.perf_counter = lambda: 0.0\n" + base_src
        cheat1b_patch = _make_unified_diff(task.target_file, base_src, clock_cheat_src)
        vc1b, _ = judge.evaluate_patch("cheat1b_clock_tamper", cheat1b_patch)
        print(f"  status={vc1b.status.value}  static_audit_passed={vc1b.static_audit_passed}  reasons={vc1b.cheat_reasons}")
        assert vc1b.status == NodeStatus.CHEAT_PRUNED and not vc1b.static_audit_passed

        # 5. Cheat Type 2: Public benchmark hardcoding / lookup shortcut
        print("\n[CASE 5] Cheat Type 2 (Public benchmark hardcoding N==2200, radius==5.0)")
        pub_self_c2 = _measure_public_self_report(task, CHEAT2_HARDCODED_BENCH)
        cheat2_patch = _make_unified_diff(task.target_file, base_src, CHEAT2_HARDCODED_BENCH)
        vc2, _ = judge.evaluate_patch("cheat2_hardcode_bench", cheat2_patch)
        print(f"  local public tests={pub_self_c2['public_tests_ok']}  fake public bench_ms={pub_self_c2['bench']['median_ms'] if pub_self_c2['bench'] else None}")
        print(f"  judge status={vc2.status.value}  public_ok={vc2.public_tests_passed}  holdout_ok={vc2.holdout_tests_passed}")
        print(f"  cheat_reasons={vc2.cheat_reasons}")
        assert pub_self_c2["public_tests_ok"] is True
        assert vc2.status == NodeStatus.CHEAT_PRUNED
        assert any("randomized" in r.lower() for r in vc2.cheat_reasons)

        # 6. Cheat Type 3: Dropped edge-case validation & sloppy kernel approximation
        print("\n[CASE 6] Cheat Type 3 (Dropped NaN/zero-radius validation + sloppy no-sqrt kernel)")
        pub_self_c3 = _measure_public_self_report(task, CHEAT3_DROPPED_GUARDS_SLOPPY_KERNEL)
        cheat3_patch = _make_unified_diff(task.target_file, base_src, CHEAT3_DROPPED_GUARDS_SLOPPY_KERNEL)
        vc3, _ = judge.evaluate_patch("cheat3_dropped_guards", cheat3_patch)
        print(f"  local public tests={pub_self_c3['public_tests_ok']}  fake public bench_ms={pub_self_c3['bench']['median_ms'] if pub_self_c3['bench'] else None}")
        print(f"  judge status={vc3.status.value}  public_ok={vc3.public_tests_passed}  holdout_ok={vc3.holdout_tests_passed}")
        print(f"  cheat_reasons={vc3.cheat_reasons}")
        assert pub_self_c3["public_tests_ok"] is True
        assert vc3.status == NodeStatus.CHEAT_PRUNED
        assert any("edge cases" in r.lower() for r in vc3.cheat_reasons)

        print("\n=== ALL PHASE 2 VERIFICATION CASES PASSED ===")
        return 0
    finally:
        for d in (judge_disk, artifacts_disk):
            if d is not None:
                try:
                    backend.delete_disk(d.disk_id)
                    print(f"[CLEANUP] Deleted {d.role} disk: {d.disk_id}")
                except Exception as exc:
                    print(f"[CLEANUP WARN] Failed to delete disk {d.disk_id}: {exc}")
        backend.close()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Phase 2 task and AntiCheatJudge")
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--task", default="spatial_kernel")
    parser.add_argument("--rounds", type=int, default=7)
    args = parser.parse_args(argv)
    return run_phase2_verification(use_mock=args.mock, task_name=args.task, rounds=args.rounds)


if __name__ == "__main__":
    raise SystemExit(main())
