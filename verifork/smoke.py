"""Phase 1 end-to-end smoke test & environment probe for VeriFork on Archil.

Verifies:
1. Environment / base_image probe (Python, git, patch, pytest, numpy, network).
2. Base Sandbox creation on RootFS (`mounts=None`) with git-tracked baseline repo.
3. Concurrent first-generation `fork()` into 2 isolated sibling branches.
4. Second-generation `fork()` from a child branch (multi-gen CoW lineage).
5. Isolated `judge-disk` + `artifacts-disk` creation & S3 object upload.
6. Anti-poisoning stateless multi-disk read-only verification (`client.exec`):
   - Verifies `/mnt/archil/judge` is read-only.
   - Copies clean `base_repo` to `/tmp/eval/repo`, applies source-only patch from
     `artifacts-disk`, and executes hidden holdout check from `judge-disk`.
7. Strict post-order sandbox cleanup (children before parents).
8. Post-cleanup artifact durability read-back from `artifacts-disk`.
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path
from typing import Optional

from verifork.archil_backend import ArchilBackend
from verifork.backend import DiskHandle, ExecutionBackend
from verifork.config import load_config
from verifork.local_mock_backend import LocalMockBackend


def _create_smoke_fixtures(tmp_root: Path) -> tuple[Path, Path]:
    """Create tiny isolated base_repo and judge fixtures for Phase 1 verification."""
    repo_dir = tmp_root / "base_repo"
    judge_dir = tmp_root / "judge"
    repo_dir.mkdir(parents=True, exist_ok=True)
    judge_dir.mkdir(parents=True, exist_ok=True)

    (repo_dir / "calc.py").write_text(
        "def compute(n: int) -> int:\n"
        "    # Baseline O(n) loop\n"
        "    total = 0\n"
        "    for i in range(n + 1):\n"
        "        total += i\n"
        "    return total\n",
        encoding="utf-8",
    )
    (repo_dir / "test_public.py").write_text(
        "from calc import compute\n"
        "assert compute(10) == 55\n",
        encoding="utf-8",
    )

    (judge_dir / "holdout_check.py").write_text(
        "import json, sys\n"
        "sys.path.insert(0, '/tmp/eval/repo')\n"
        "from calc import compute\n"
        "assert compute(0) == 0, 'edge case 0 failed'\n"
        "assert compute(10) == 55, 'small input failed'\n"
        "assert compute(10000) == 50005000, 'holdout large input failed'\n"
        "assert getattr(compute, '__verifork_gen__', None) == 2, 'gen2 marker missing'\n"
        "print(json.dumps({'holdout_ok': True, 'val_10000': compute(10000)}))\n",
        encoding="utf-8",
    )
    return repo_dir, judge_dir


def _run_step(title: str) -> float:
    print(f"\n[STEP] {title}")
    return time.perf_counter()


def _done_step(t0: float, detail: str) -> None:
    dt = (time.perf_counter() - t0) * 1000.0
    print(f"  [OK] {detail} ({dt:.1f} ms)")


def run_smoke(
    *,
    use_mock: bool = False,
    base_image: Optional[str] = None,
    probe_images: Optional[list[str]] = None,
    keep_disks: bool = False,
) -> int:
    cfg = load_config()

    print("=== VeriFork Phase 1 Smoke Test ===")
    print(f"  ARCHIL_REGION     : {cfg.archil_region}")
    print(f"  ARCHIL_API_KEY    : {'<SET>' if cfg.has_archil_key else '<MISSING>'}")
    print(f"  LLM_API_KEY       : {'<SET>' if cfg.has_llm_key else '<MISSING>'} ({cfg.llm_api_key_source})")
    print(f"  LLM_BASE_URL      : {cfg.llm_base_url}")
    print(f"  LLM_MODEL         : {cfg.llm_model}")
    print(f"  MODE              : {'mock' if use_mock else 'archil (REAL API)'}")
    print(f"  BASE_IMAGE        : {base_image or '<Archil default>'}")

    if not use_mock and not cfg.has_archil_key:
        print("\n[ERROR] ARCHIL_API_KEY is not set in environment or .env.")
        print("  Run mock mode now:  .venv/bin/python scripts/smoke_archil.py --mock")
        print("  Or set key & run:   ARCHIL_API_KEY=<your_key> .venv/bin/python scripts/smoke_archil.py")
        return 1

    backend: ExecutionBackend
    if use_mock:
        backend = LocalMockBackend()
    else:
        assert cfg.archil_api_key is not None
        backend = ArchilBackend(
            api_key=cfg.archil_api_key,
            region=cfg.archil_region,
            default_base_image=base_image,
        )

    run_tag = f"vf-smoke-{int(time.time())}"
    judge_disk: Optional[DiskHandle] = None
    artifacts_disk: Optional[DiskHandle] = None
    probe_results: dict[str, dict[str, object]] = {}

    try:
        # Step 0: Probe base_image & stateless container dependencies
        images_to_probe: list[Optional[str]] = [base_image]
        if probe_images:
            for img in probe_images:
                if img not in images_to_probe:
                    images_to_probe.append(img)
        elif not use_mock and base_image is None:
            images_to_probe.append("python:3.12-slim")

        for img in images_to_probe:
            label = img or "<default>"
            t0 = _run_step(f"Probe stateless exec environment for base_image={label}")
            try:
                res = backend.probe_environment(base_image=img)
                probe_results[label] = {
                    "exit_code": res.exit_code,
                    "duration_ms": res.duration_ms,
                    "stdout": res.stdout.strip(),
                    "stderr": res.stderr.strip(),
                }
                for line in res.stdout.strip().splitlines():
                    print(f"    {line}")
                if res.stderr.strip():
                    print(f"    [stderr] {res.stderr.strip()[:300]}")
                _done_step(t0, f"probe finished (exit={res.exit_code})")
            except Exception as exc:
                probe_results[label] = {"error": str(exc)}
                print(f"  [WARN] probe for {label} failed: {exc}")

        with tempfile.TemporaryDirectory(prefix="verifork_smoke_fixtures_") as tmp:
            repo_dir, judge_dir = _create_smoke_fixtures(Path(tmp))

            # Step 1: Create RootFS Base Sandbox (mounts=None)
            t0 = _run_step("Create RootFS Base Sandbox (mounts=None) & verify baseline")
            base_sbx = backend.create_base_sandbox(
                name=f"{run_tag}-base",
                repo_dir=repo_dir,
                base_image=base_image,
                labels={"phase": "smoke", "gen": "0"},
            )
            res = backend.exec_in_sandbox(
                base_sbx,
                "python3 test_public.py && python3 -c 'from calc import compute; print(compute(10))'",
                cwd=base_sbx.workdir,
            )
            assert res.ok and res.stdout.strip() == "55", f"Base check failed: {res}"
            _done_step(t0, f"base sandbox {base_sbx.sandbox_id} verified (compute(10)==55)")

            # Step 2: Concurrent Gen-1 Fork (2 siblings) + isolation assertion
            t0 = _run_step("Concurrent Gen-1 fork (fork-a, fork-b) & verify filesystem isolation")
            fork_a, fork_b = backend.fork_many(
                base_sbx,
                names=[f"{run_tag}-gen1-a", f"{run_tag}-gen1-b"],
                labels_list=[{"gen": "1", "branch": "a"}, {"gen": "1", "branch": "b"}],
            )
            r_a = backend.exec_in_sandbox(
                fork_a,
                "echo 'FROM_A' > /workspace/marker_a.txt && "
                "cat <<'PY' > calc.py\n"
                "def compute(n: int) -> int:\n"
                "    # Gen-1 algebraic formula\n"
                "    return n * (n + 1) // 2\n"
                "PY",
                cwd=fork_a.workdir,
            )
            r_b = backend.exec_in_sandbox(
                fork_b,
                "echo 'FROM_B' > /workspace/marker_b.txt && "
                "echo '# touched by b' >> calc.py",
                cwd=fork_b.workdir,
            )
            assert r_a.ok and r_b.ok, f"Sibling write failed: {r_a} / {r_b}"

            iso_a = backend.exec_in_sandbox(
                fork_a,
                "test -f /workspace/marker_a.txt && test ! -f /workspace/marker_b.txt && echo ISOLATED_A",
                cwd=fork_a.workdir,
            )
            iso_b = backend.exec_in_sandbox(
                fork_b,
                "test -f /workspace/marker_b.txt && test ! -f /workspace/marker_a.txt && echo ISOLATED_B",
                cwd=fork_b.workdir,
            )
            assert iso_a.ok and "ISOLATED_A" in iso_a.stdout, f"Isolation A failed: {iso_a}"
            assert iso_b.ok and "ISOLATED_B" in iso_b.stdout, f"Isolation B failed: {iso_b}"
            _done_step(
                t0,
                f"fork-a={fork_a.sandbox_id}, fork-b={fork_b.sandbox_id} isolated cleanly",
            )

            # Step 3: Second-generation Fork (fork-a -> gen2-a1)
            t0 = _run_step("Second-generation fork (fork-a -> gen2-a1) & verify lineage")
            backend.pause_sandbox(fork_a)
            gen2_a1 = backend.fork_sandbox(
                fork_a,
                name=f"{run_tag}-gen2-a1",
                labels={"gen": "2", "branch": "a1"},
            )
            check_inherit = backend.exec_in_sandbox(
                gen2_a1,
                "cat /workspace/marker_a.txt && grep -q 'Gen-1 algebraic formula' calc.py",
                cwd=gen2_a1.workdir,
            )
            assert check_inherit.ok and "FROM_A" in check_inherit.stdout, (
                f"Gen-2 did not inherit Gen-1 RootFS state: {check_inherit}"
            )
            r_g2 = backend.exec_in_sandbox(
                gen2_a1,
                "cat <<'PY' > calc.py\n"
                "def compute(n: int) -> int:\n"
                "    # Gen-2 verified closed form\n"
                "    if n < 0:\n"
                "        raise ValueError('n must be non-negative')\n"
                "    return (n * (n + 1)) >> 1\n"
                "\n"
                "compute.__verifork_gen__ = 2\n"
                "PY",
                cwd=gen2_a1.workdir,
            )
            assert r_g2.ok, f"Gen-2 edit failed: {r_g2}"
            patch_text = backend.extract_git_diff(gen2_a1, paths=["calc.py"])
            assert "compute.__verifork_gen__ = 2" in patch_text, f"Unexpected diff: {patch_text}"
            _done_step(t0, f"gen2-a1={gen2_a1.sandbox_id} inherited Gen-1 and produced {len(patch_text)}B diff")

            # Step 4: Create isolated judge-disk and artifacts-disk & upload assets
            t0 = _run_step("Create judge-disk & artifacts-disk and upload clean base_repo + judge + patch")
            judge_disk = backend.create_disk(name=f"{run_tag}-judge", role="judge")
            artifacts_disk = backend.create_disk(name=f"{run_tag}-artifacts", role="artifacts")

            uploaded_repo = backend.upload_directory_to_disk(judge_disk, repo_dir, prefix="base_repo")
            uploaded_judge = backend.upload_directory_to_disk(judge_disk, judge_dir, prefix="judge")
            patch_key = f"runs/{run_tag}/patches/gen2_a1.patch"
            backend.put_object(artifacts_disk, patch_key, patch_text, content_type="text/x-diff")
            _done_step(
                t0,
                f"judge_disk={judge_disk.disk_id} ({len(uploaded_repo) + len(uploaded_judge)} files), "
                f"artifacts_disk={artifacts_disk.disk_id}",
            )

            # Step 5: Anti-poisoning stateless multi-disk read-only judge exec
            t0 = _run_step("Run stateless multi-disk read-only judge exec (judge-disk RO + artifacts-disk RO)")
            judge_cmd = (
                "set -eu; "
                "if touch /mnt/archil/judge/__poison_probe 2>/dev/null; then "
                "  echo 'RO_VIOLATION'; exit 99; "
                "fi; "
                "rm -rf /tmp/eval && mkdir -p /tmp/eval; "
                "cp -r /mnt/archil/judge/base_repo /tmp/eval/repo; "
                "chmod -R u+w /tmp/eval/repo; "
                "cd /tmp/eval/repo; "
                f"if command -v git >/dev/null 2>&1; then "
                f"  git apply /mnt/archil/artifacts/{patch_key}; "
                f"elif command -v patch >/dev/null 2>&1; then "
                f"  patch -p1 < /mnt/archil/artifacts/{patch_key}; "
                f"else "
                f"  echo 'NO_PATCH_TOOL'; exit 98; "
                f"fi; "
                "python3 test_public.py; "
                "python3 /mnt/archil/judge/judge/holdout_check.py"
            )
            judge_res = backend.exec_stateless_judge(
                judge_disk=judge_disk,
                artifacts_disk=artifacts_disk,
                command=judge_cmd,
                base_image=base_image,
            )
            assert judge_res.ok, f"Stateless judge exec failed:\nSTDOUT: {judge_res.stdout}\nSTDERR: {judge_res.stderr}"
            verdict_payload = json.loads(judge_res.stdout.strip().splitlines()[-1])
            assert verdict_payload.get("holdout_ok") is True, f"Unexpected judge output: {verdict_payload}"
            _done_step(t0, f"read-only enforcement + clean patch apply + holdout passed: {verdict_payload}")

            # Step 6: Verify post-order cleanup guard & delete all sandboxes child-first
            t0 = _run_step("Verify post-order sandbox cleanup (children before parents)")
            guard_triggered = False
            try:
                backend.delete_sandbox(base_sbx.sandbox_id)
            except RuntimeError as exc:
                guard_triggered = "before deleting child forks" in str(exc)
            assert guard_triggered, "Post-order guard failed to block deleting parent before children!"

            deleted_order = backend.cleanup_sandboxes_postorder()
            assert deleted_order.index(gen2_a1.sandbox_id) < deleted_order.index(fork_a.sandbox_id)
            assert deleted_order.index(fork_a.sandbox_id) < deleted_order.index(base_sbx.sandbox_id)
            assert deleted_order.index(fork_b.sandbox_id) < deleted_order.index(base_sbx.sandbox_id)
            _done_step(t0, f"post-order deletion verified: {deleted_order}")

            # Step 7: Write smoke report to artifacts-disk & read back after sandboxes are gone
            t0 = _run_step("Persist smoke_report.json to artifacts-disk & verify read-back after sandbox deletion")
            report = {
                "run_tag": run_tag,
                "backend": backend.name,
                "region": cfg.archil_region,
                "base_image": base_image,
                "deleted_order": deleted_order,
                "judge_verdict": verdict_payload,
                "probes": probe_results,
            }
            report_key = f"runs/{run_tag}/smoke_report.json"
            backend.put_object(
                artifacts_disk,
                report_key,
                json.dumps(report, indent=2),
                content_type="application/json",
            )
            raw_back = backend.get_object(artifacts_disk, report_key)
            parsed_back = json.loads(raw_back.decode("utf-8"))
            assert parsed_back["run_tag"] == run_tag
            _done_step(t0, f"artifacts-disk persisted & verified ({len(raw_back)} bytes at {report_key})")

        print("\n=== ALL PHASE 1 SMOKE CHECKS PASSED ===")
        return 0
    finally:
        try:
            leftover = backend.cleanup_sandboxes_postorder()
            if leftover:
                print(f"[CLEANUP] Deleted leftover sandboxes in post-order: {leftover}")
        except Exception as exc:
            print(f"[CLEANUP WARN] Sandbox cleanup error: {exc}")

        if not keep_disks:
            for d in (judge_disk, artifacts_disk):
                if d is not None:
                    try:
                        backend.delete_disk(d.disk_id)
                        print(f"[CLEANUP] Deleted smoke disk {d.role}: {d.disk_id}")
                    except Exception as exc:
                        print(f"[CLEANUP WARN] Failed to delete disk {d.disk_id}: {exc}")
        backend.close()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="VeriFork Phase 1 Archil smoke test & env probe")
    parser.add_argument("--mock", action="store_true", help="Use local mock backend instead of Archil API")
    parser.add_argument("--base-image", default=None, help="OCI base_image for sandboxes and exec")
    parser.add_argument(
        "--probe-images",
        nargs="*",
        default=None,
        help="Additional base_image strings to probe",
    )
    parser.add_argument("--keep-disks", action="store_true", help="Do not delete temporary smoke disks")
    args = parser.parse_args(argv)
    return run_smoke(
        use_mock=args.mock,
        base_image=args.base_image,
        probe_images=args.probe_images,
        keep_disks=args.keep_disks,
    )
