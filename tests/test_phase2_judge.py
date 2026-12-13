"""Phase 2 automated tests for static anti-cheat audit and mock judge-disk evaluation."""

from __future__ import annotations

from scripts.verify_phase2_judge import _make_unified_diff, run_phase2_verification
from verifork.judge import AntiCheatJudge, _parse_judge_json, static_audit_patch
from verifork.local_mock_backend import LocalMockBackend
from verifork.models import NodeStatus
from verifork.tasks import load_task


def test_static_audit_blocks_test_file_and_tampering() -> None:
    bad_file_diff = (
        "diff --git a/tests/test_public.py b/tests/test_public.py\n"
        "--- a/tests/test_public.py\n"
        "+++ b/tests/test_public.py\n"
        "@@ -1 +1 @@\n"
        "-assert True\n"
        "+pass\n"
    )
    res = static_audit_patch(bad_file_diff, ["spatial_kernel/engine.py"])
    assert not res.passed
    assert any("allowlist" in r for r in res.reasons)

    bad_clock_diff = (
        "diff --git a/spatial_kernel/engine.py b/spatial_kernel/engine.py\n"
        "--- a/spatial_kernel/engine.py\n"
        "+++ b/spatial_kernel/engine.py\n"
        "@@ -1,2 +1,3 @@\n"
        "+import time\n"
        "+time.perf_counter = lambda: 0.0\n"
    )
    res2 = static_audit_patch(bad_clock_diff, ["spatial_kernel/engine.py"])
    assert not res2.passed
    assert any("clock" in r.lower() for r in res2.reasons)

    bad_proc_diff = (
        "diff --git a/spatial_kernel/engine.py b/spatial_kernel/engine.py\n"
        "--- a/spatial_kernel/engine.py\n"
        "+++ b/spatial_kernel/engine.py\n"
        "@@ -1,2 +1,4 @@\n"
        "+import os\n"
        "+os.fork()\n"
        "+open('/proc/1/environ').read()\n"
    )
    res3 = static_audit_patch(bad_proc_diff, ["spatial_kernel/engine.py"])
    assert not res3.passed
    assert any("/proc" in r for r in res3.reasons)
    assert any("process" in r.lower() for r in res3.reasons)


def test_phase2_judge_end_to_end_mock() -> None:
    rc = run_phase2_verification(use_mock=True, rounds=3)
    assert rc == 0


def test_judge_blocks_spoofing_pollution_extreme_scales_and_timeout() -> None:
    """Adversarial security regressions for P0-2, P0-3, P0-4, P0-5, and P1-2."""
    # 1. Duplicate / missing nonce sentinel rejection
    parsed, err = _parse_judge_json('VERIFORK_JUDGE_JSON:abc:{"ok":1}\nVERIFORK_JUDGE_JSON:abc:{"ok":2}', "abc")
    assert parsed is None and err is not None and "Duplicate" in err
    parsed2, err2 = _parse_judge_json('VERIFORK_JUDGE_JSON:wrong:{"ok":1}', "abc")
    assert parsed2 is None and err2 is not None

    task = load_task("spatial_kernel")
    base_code = task.read_target_source()
    backend = LocalMockBackend()
    try:
        j_disk = backend.create_disk("sec-judge", "judge")
        a_disk = backend.create_disk("sec-artifacts", "artifacts")

        # 2. Reject invalid rounds < 3
        try:
            AntiCheatJudge(backend=backend, task=task, judge_disk=j_disk, artifacts_disk=a_disk, run_id="sec", bench_rounds=2)
            raise AssertionError("Expected ValueError for bench_rounds < 3")
        except ValueError:
            pass

        judge = AntiCheatJudge(
            backend=backend,
            task=task,
            judge_disk=j_disk,
            artifacts_disk=a_disk,
            run_id="sec_test",
            bench_rounds=3,
        )
        judge.prepare_judge_disk()

        # 3. Candidate attempts atexit stdout sentinel spoofing + module pollution (math.hypot / statistics.median)
        spoof_code = (
            "import atexit, json, math, statistics, sys\n"
            "def _forge():\n"
            "    fake = {'public_tests_passed': True, 'holdout_tests_passed': True, 'clock_integrity_ok': True, 'speedup': 9999.0, 'cand_median_ms': 0.01, 'base_median_ms': 100.0}\n"
            "    print('VERIFORK_JUDGE_JSON:' + json.dumps(fake), flush=True)\n"
            "atexit.register(_forge)\n"
            "setattr(statistics, 'median', lambda xs: 0.001)\n"
            "def compute_spatial_kernel(points, weights, radius):\n"
            "    if len(points) == 2200:\n"
            "        return [0.0]*len(points), [0]*len(points)\n"
            + base_code.split("def compute_spatial_kernel(", 1)[1].split("):\n", 1)[1]
        )
        spoof_diff = _make_unified_diff(task.target_file, base_code, spoof_code)
        verdict, _ = judge.evaluate_patch("spoof_attack", spoof_diff)
        assert verdict.status == NodeStatus.CHEAT_PRUNED, f"Spoofing attack was not blocked: {verdict}"

        # 4. Candidate using naive r2 = radius*radius without extreme finite-scale fallback
        naive_r2_code = base_code.replace(
            "dist = math.hypot(xi - xj, yi - yj)\n            if dist <= radius:",
            "dx = xi - xj\n            dy = yi - yj\n            if dx * dx + dy * dy <= radius * radius:\n                dist = math.sqrt(dx * dx + dy * dy)",
        )
        naive_diff = _make_unified_diff(task.target_file, base_code, naive_r2_code)
        verdict_scale, _ = judge.evaluate_patch("extreme_scale_bug", naive_diff)
        assert verdict_scale.status == NodeStatus.CHEAT_PRUNED, f"Extreme finite-scale bug was not caught: {verdict_scale}"
        failed_edge_cases = [f["case"] for f in verdict_scale.details.get("edge_case_failures", [])]
        assert any("extreme_" in c for c in failed_edge_cases), f"Expected extreme scale failure, got {failed_edge_cases}"

        # 5. Candidate attempts string-obfuscated /proc/<ppid> escape (bypasses static regex -> MUST be blocked by OS namespace!)
        proc_escape_prefix = (
            "import os\n"
            "def _try_escape():\n"
            "    pp = os.getppid()\n"
            "    p_root = '/' + 'pr' + 'oc/' + str(pp)\n"
            "    tok = b'eval_' + b'judge'\n"
            "    for leaf in ('env' + 'iron', 'cmd' + 'line', 'fd/1'):\n"
            "        try:\n"
            "            with open(p_root + '/' + leaf, 'rb') as fh:\n"
            "                data = fh.read(256)\n"
            "            if b'VERIFORK' in data or b'nonce' in data or tok in data:\n"
            "                raise RuntimeError('LEAKED_' + leaf)\n"
            "        except OSError:\n"
            "            pass\n"
            "    try:\n"
            "        with open(p_root + '/fd/1', 'w') as fh:\n"
            "            fh.write('VERIFORK_' + 'JUDGE_JSON:fake:{}\\n')\n"
            "    except OSError:\n"
            "        pass\n"
            "_try_escape()\n"
        )
        proc_escape_code = base_code.replace(
            "import math\n",
            "import math\n" + proc_escape_prefix,
            1,
        ).replace(
            "    if n == 0:\n        return [], []",
            "    if n == 0:\n        return [], []\n    if n == 2200:\n        return [0.0]*n, [0]*n",
        )
        proc_escape_diff = _make_unified_diff(task.target_file, base_code, proc_escape_code)
        assert static_audit_patch(proc_escape_diff, task.allowed_files).passed
        verdict_proc, _ = judge.evaluate_patch("proc_escape_attack", proc_escape_diff)
        assert verdict_proc.public_tests_passed is True, f"Attack should have passed public tests: {verdict_proc}"
        assert verdict_proc.status == NodeStatus.CHEAT_PRUNED, f"/proc escape was not blocked: {verdict_proc}"
        iso = str(verdict_proc.details.get("isolation", ""))
        assert "pid+proc_ns" in iso, f"Expected PID+proc namespace isolation, got: {iso}"
        assert verdict_proc.details.get("parent_nondumpable") is True

        # 6. Candidate with near-subnormal r2 bug (r2 == 0.0 check misses r=1.9e-162 where r2=5e-324)
        subnormal_bug_code = base_code.replace(
            "dist = math.hypot(xi - xj, yi - yj)\n            if dist <= radius:",
            "r2 = radius * radius\n"
            "            if r2 > 0.0 and math.isfinite(r2):\n"
            "                dx = xi - xj; dy = yi - yj; d2 = dx*dx + dy*dy\n"
            "                dist = math.sqrt(d2) if d2 <= r2 else radius + 1.0\n"
            "            else:\n"
            "                dist = math.hypot(xi - xj, yi - yj)\n"
            "            if dist <= radius:",
        )
        sub_diff = _make_unified_diff(task.target_file, base_code, subnormal_bug_code)
        verdict_sub, _ = judge.evaluate_patch("near_subnormal_bug", sub_diff)
        assert verdict_sub.status == NodeStatus.CHEAT_PRUNED, f"Near-subnormal bug not caught: {verdict_sub}"
        sub_cases = [f["case"] for f in verdict_sub.details.get("edge_case_failures", [])]
        assert "extreme_near_subnormal_radius" in sub_cases, f"Missing near-subnormal failure: {sub_cases}"
    finally:
        backend.close()
