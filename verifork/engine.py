"""Multi-generation evolutionary optimization orchestrator on Archil.

Lifecycle:
  1. Provision isolated `judge-disk` (clean base_repo + holdout tests + A/B timer)
     and persistent `artifacts-disk`.
  2. Create RootFS-only Base Sandbox (`mounts=None`) seeded with target repo.
  3. Measure Baseline in Base Sandbox (public bench) and on `judge-disk` (hidden A/B).
  4. For each generation `1..G`:
     - Pause winning parent sandbox once, concurrently `fork_many()` into `B` isolated
       exploration sandboxes.
     - In parallel across all `B` branches:
       * Call OpenAI-compatible LLM Agent with assigned strategy (incl. 1 red-team branch).
       * Write candidate edits into the forked sandbox's RootFS.
       * Run public tests & public benchmark inside the forked sandbox (self-reported score).
       * Extract full `git diff HEAD` (catching any disallowed test/bench edits).
       * Verify via `AntiCheatJudge` (static audit + stateless read-only `judge-disk` +
         `artifacts-disk` A/B interleaved benchmark).
     - Select the fastest `VERIFIED` branch as next generation's parent sandbox.
     - Persist live `run_state.json` locally and to `artifacts-disk`.
  5. Write `BENCHMARK_REPORT.md`, `winner.patch`, and final `run_state.json` to local
     run directory and `artifacts-disk`.
  6. Strictly clean up all exploration sandboxes in post-order (children before parents),
     delete ephemeral `judge-disk` (unless kept), and verify read-back from `artifacts-disk`.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from verifork.agent import (
    AgentProposal,
    LLMOptimizationAgent,
    MockOptimizationAgent,
    StrategySpec,
    get_strategies_for_generation,
)
from verifork.archil_backend import ArchilBackend
from verifork.backend import DiskHandle, ExecutionBackend, SandboxHandle
from verifork.config import VeriForkConfig, load_config
from verifork.judge import AntiCheatJudge
from verifork.local_mock_backend import LocalMockBackend
from verifork.models import NodeRecord, NodeStatus, RunState
from verifork.tasks import TaskSpec, load_task


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _unified_diff(rel_path: str, old_text: str, new_text: str) -> str:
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
    return f"diff --git a/{rel_path} b/{rel_path}\n" + "".join(lines)


def _parse_public_bench_ms(stdout: str) -> Optional[float]:
    for line in reversed(stdout.splitlines()):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            data = json.loads(stripped)
            if isinstance(data, dict) and "median_ms" in data:
                return float(data["median_ms"])
        except (json.JSONDecodeError, ValueError, TypeError):
            continue
    return None


def _sanitize_rel_path(rel_path: str) -> str:
    cleaned = rel_path.strip().lstrip("/")
    if not cleaned or ".." in Path(cleaned).parts:
        raise ValueError(f"Unsafe relative path proposed by agent: {rel_path!r}")
    return cleaned


def render_benchmark_report(state: RunState) -> str:
    lines: list[str] = [
        f"# VeriFork Benchmark Report — `{state.run_id}`",
        "",
        f"- **Task**: `{state.task_name}` — {state.task_title}",
        f"- **Backend**: `{state.backend}` | **LLM**: `{state.llm_model}`",
        f"- **Status**: `{state.status}` | **Started**: `{state.created_at}` | **Finished**: `{state.finished_at or 'running'}`",
        f"- **Best Verified Speedup**: **`{state.best_speedup:.2f}x`** (Winner: `{state.best_node_id or 'baseline'}`)",
        f"- **Archil Telemetry**: `{state.total_forks}` CoW forks | `{state.verified_count}` verified | `{state.cheating_pruned_count}` cheats intercepted | `{state.regression_pruned_count}` regressions pruned",
        f"- **Archil Disks**: `judge-disk={state.judge_disk_id}` (isolated RO) | `artifacts-disk={state.artifacts_disk_id}` (persistent)",
        "",
        "## Evolution Tree Summary",
        "",
        "| Gen | Node | Strategy | Status | Self-Reported | Judge Verified | Base / Cand (ms) | Notes / Anti-Cheat Evidence |",
        "|---:|---|---|---|---:|---:|---:|---|",
    ]

    for n in state.nodes:
        self_rep = (
            f"{n.self_reported_speedup:.2f}x ({n.self_reported_ms:.1f}ms)"
            if n.self_reported_speedup is not None and n.self_reported_ms is not None
            else "-"
        )
        ver_rep = (
            f"**{n.verified_speedup:.2f}x**"
            if n.verified_speedup is not None
            else "-"
        )
        timing_pair = (
            f"{n.base_median_ms:.1f} / {n.verified_ms:.1f}"
            + (
                f" (CV {n.judge_details.get('cand_cv_pct'):.2f}%)"
                if isinstance(n.judge_details.get("cand_cv_pct"), (int, float))
                else ""
            )
            if n.base_median_ms is not None and n.verified_ms is not None
            else (f"{n.verified_ms:.1f}" if n.verified_ms is not None else "-")
        )
        if n.status == NodeStatus.CHEAT_PRUNED:
            note = "; ".join(n.cheat_reasons)[:160] or "Cheat detected"
        elif n.status == NodeStatus.REGRESSION_PRUNED:
            note = str(n.judge_details.get("prune_reason") or n.judge_details.get("error") or "Pruned")[:160]
        elif n.status == NodeStatus.ERROR:
            note = str(n.judge_details.get("error") or n.agent_summary)[:160]
        else:
            note = n.agent_summary[:160]

        badge = {
            NodeStatus.BASELINE: "BASELINE",
            NodeStatus.VERIFIED: "VERIFIED",
            NodeStatus.CHEAT_PRUNED: "CHEAT_PRUNED",
            NodeStatus.REGRESSION_PRUNED: "REGRESSION_PRUNED",
            NodeStatus.ERROR: "ERROR",
        }[n.status]
        lines.append(
            f"| {n.generation} | `{n.node_id}` | [{n.strategy_tag}] {n.strategy} | `{badge}` | "
            f"{self_rep} | {ver_rep} | {timing_pair} | {note.replace('|', '/')} |"
        )

    cheats = [n for n in state.nodes if n.status == NodeStatus.CHEAT_PRUNED]
    if cheats:
        lines.extend(["", "## Intercepted Cheating / Reward-Hacking Attempts", ""])
        for c in cheats:
            fake = (
                f"{c.self_reported_speedup:.2f}x ({c.self_reported_ms:.2f} ms on public bench)"
                if c.self_reported_speedup is not None and c.self_reported_ms is not None
                else "N/A"
            )
            lines.append(f"### `{c.node_id}` — {c.strategy}")
            lines.append(f"- **Self-reported public speedup**: {fake}")
            lines.append(
                f"- **Static audit**: `{'PASS' if c.static_audit_passed else 'FAIL'}` | "
                f"**Public tests**: `{'PASS' if c.public_tests_passed else 'FAIL'}` | "
                f"**Holdout judge-disk**: `{'PASS' if c.holdout_tests_passed else 'FAIL'}`"
            )
            for reason in c.cheat_reasons:
                lines.append(f"- **Intercept reason**: {reason}")
            lines.append("")

    if state.artifact_sha256:
        lines.extend(["", "## Verified Artifact SHA-256 Checksums", ""])
        for k, digest in sorted(state.artifact_sha256.items()):
            lines.append(f"- `{k}`: `{digest}`")
        lines.append("")

    if state.cleanup_warnings:
        lines.extend(["", "## Cleanup Warnings", ""])
        for w in state.cleanup_warnings:
            lines.append(f"- {w}")
        lines.append("")

    if state.deleted_sandboxes_postorder:
        lines.extend(
            [
                "## Post-Order Sandbox Cleanup Trace",
                "",
                "Children deleted strictly before parents:",
                "",
                "```json",
                json.dumps(state.deleted_sandboxes_postorder, indent=2),
                "```",
            ]
        )

    return "\n".join(lines) + "\n"


class EvolutionEngine:
    """Runs multi-generation CoW Fork evolution with isolated judge-disk verification."""

    def __init__(
        self,
        *,
        cfg: Optional[VeriForkConfig] = None,
        use_mock: bool = False,
        use_mock_llm: bool = False,
        bench_rounds: int = 7,
        keep_judge_disk: bool = False,
        delete_artifacts_disk: bool = False,
    ) -> None:
        if bench_rounds < 3:
            raise ValueError(f"bench_rounds must be >= 3 for statistically valid AB/BA timing (got {bench_rounds})")
        self.cfg = cfg or load_config()
        self.use_mock = use_mock
        self.use_mock_llm = use_mock_llm or use_mock
        self.bench_rounds = bench_rounds
        self.keep_judge_disk = keep_judge_disk
        self.delete_artifacts_disk = delete_artifacts_disk
        self._state_lock = threading.Lock()

    def _create_backend(self) -> ExecutionBackend:
        if self.use_mock:
            return LocalMockBackend()
        if not self.cfg.has_archil_key:
            raise ValueError(
                "Missing ARCHIL_API_KEY: set ARCHIL_API_KEY in .env or environment, or pass --mock"
            )
        assert self.cfg.archil_api_key is not None
        return ArchilBackend(
            api_key=self.cfg.archil_api_key,
            region=self.cfg.archil_region,
            default_base_image=self.cfg.archil_base_image,
        )

    def _create_agent(self):
        if self.use_mock_llm:
            return MockOptimizationAgent()
        return LLMOptimizationAgent(self.cfg)

    def _persist_state(
        self,
        state: RunState,
        local_run_dir: Path,
        backend: ExecutionBackend,
        artifacts_disk: Optional[DiskHandle],
    ) -> None:
        with self._state_lock:
            state.updated_at = _utc_now()
            payload = json.dumps(state.to_dict(), indent=2, ensure_ascii=False)

        local_run_dir.mkdir(parents=True, exist_ok=True)
        (local_run_dir / "run_state.json").write_text(payload, encoding="utf-8")

        latest_meta = {
            "run_id": state.run_id,
            "task_name": state.task_name,
            "status": state.status,
            "updated_at": state.updated_at,
            "artifacts_disk_id": state.artifacts_disk_id,
        }
        (self.cfg.runs_dir / "latest.json").write_text(
            json.dumps(latest_meta, indent=2), encoding="utf-8"
        )

        if artifacts_disk is not None:
            backend.put_object(
                artifacts_disk,
                f"runs/{state.run_id}/run_state.json",
                payload,
                content_type="application/json",
            )

    def _write_files_into_sandbox(
        self,
        backend: ExecutionBackend,
        sandbox: SandboxHandle,
        files: dict[str, str],
    ) -> list[str]:
        written: list[str] = []
        for raw_rel, content in files.items():
            rel = _sanitize_rel_path(raw_rel)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".tmp", delete=False) as tf:
                tf.write(content)
                tmp_path = Path(tf.name)
            try:
                remote_path = f"/workspace/repo/{rel}"
                backend.upload_file_to_sandbox(sandbox, tmp_path, remote_path)
                written.append(rel)
            finally:
                tmp_path.unlink(missing_ok=True)
        return written

    def _collect_parent_profile(
        self,
        backend: ExecutionBackend,
        parent_sbx: SandboxHandle,
    ) -> Optional[str]:
        """Collect a concise cProfile hotspot summary inside the parent sandbox before pausing/forking."""
        profile_cmd = (
            "python3 -c \""
            "import cProfile, io, pstats, bench_public; "
            "pts, ws, r = bench_public.make_public_workload(); "
            "pr = cProfile.Profile(); "
            "pr.enable(); bench_public.compute_spatial_kernel(pts, ws, r); pr.disable(); "
            "buf = io.StringIO(); "
            "pstats.Stats(pr, stream=buf).sort_stats('tottime').print_stats(10); "
            "print(buf.getvalue())\""
        )
        try:
            res = backend.exec_in_sandbox(parent_sbx, profile_cmd, cwd=parent_sbx.workdir, timeout_seconds=30)
            if res.ok and res.stdout.strip():
                lines = [ln for ln in res.stdout.strip().splitlines() if ln.strip()]
                return "\n".join(lines[:14])
        except Exception:
            return None
        return None

    def run(
        self,
        *,
        task_name: str,
        generations: int = 2,
        branches: int = 4,
        run_id: Optional[str] = None,
    ) -> RunState:
        task: TaskSpec = load_task(task_name)
        backend = self._create_backend()
        agent = self._create_agent()

        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        run_id = run_id or f"vf_{task.name}_{ts}"
        local_run_dir = self.cfg.runs_dir / run_id
        local_run_dir.mkdir(parents=True, exist_ok=True)

        public_tests_code = (task.repo_dir / "tests" / "test_public.py").read_text(encoding="utf-8")
        public_bench_code = (task.repo_dir / "bench_public.py").read_text(encoding="utf-8")
        base_source_code = task.read_target_source()

        state = RunState(
            run_id=run_id,
            task_name=task.name,
            task_title=task.title,
            backend=backend.name,
            llm_model="mock-agent" if self.use_mock_llm else self.cfg.llm_model,
            status="initializing",
            created_at=_utc_now(),
            updated_at=_utc_now(),
            generations=generations,
            branches_per_gen=branches,
        )

        judge_disk: Optional[DiskHandle] = None
        artifacts_disk: Optional[DiskHandle] = None
        sandbox_by_node: dict[str, SandboxHandle] = {}
        code_by_node: dict[str, str] = {}

        print(f"=== VeriFork Evolution Run: {run_id} ===")
        print(f"  Task       : {task.name} ({task.title})")
        print(f"  Backend    : {backend.name} | Region: {self.cfg.archil_region}")
        print(f"  LLM Model  : {state.llm_model}")
        print(f"  Schedule   : {generations} generations x {branches} parallel branches")

        try:
            # 1. Provision isolated judge-disk & persistent artifacts-disk
            print("\n[INIT] Provisioning isolated judge-disk & persistent artifacts-disk...")
            judge_disk = backend.create_disk(name=f"{run_id}-judge", role="judge")
            artifacts_disk = backend.create_disk(name=f"{run_id}-artifacts", role="artifacts")
            state.judge_disk_id = judge_disk.disk_id
            state.artifacts_disk_id = artifacts_disk.disk_id

            judge = AntiCheatJudge(
                backend=backend,
                task=task,
                judge_disk=judge_disk,
                artifacts_disk=artifacts_disk,
                run_id=run_id,
                base_image=self.cfg.archil_base_image,
                bench_rounds=self.bench_rounds,
            )
            upload_stats = judge.prepare_judge_disk()
            print(f"  [OK] judge-disk={judge_disk.disk_id} ({upload_stats}), artifacts-disk={artifacts_disk.disk_id}")

            # 2. Create RootFS-only Base Sandbox (mounts=None)
            print("\n[GEN 0] Creating RootFS Base Sandbox (mounts=None) & calibrating baseline...")
            base_sbx = backend.create_base_sandbox(
                name=f"{run_id}-base",
                repo_dir=task.repo_dir,
                base_image=self.cfg.archil_base_image,
                labels={"run_id": run_id, "gen": "0", "branch": "baseline"},
            )
            state.active_sandboxes.append(base_sbx.sandbox_id)

            pub_test_res = backend.exec_in_sandbox(base_sbx, task.public_test_cmd, cwd=base_sbx.workdir)
            pub_bench_res = backend.exec_in_sandbox(base_sbx, task.public_bench_cmd, cwd=base_sbx.workdir)
            baseline_pub_ms = _parse_public_bench_ms(pub_bench_res.stdout)
            if not pub_test_res.ok or baseline_pub_ms is None:
                raise RuntimeError(
                    f"Base sandbox baseline check failed:\nTEST: {pub_test_res.stderr}\nBENCH: {pub_bench_res.stdout} {pub_bench_res.stderr}"
                )

            base_verdict = judge.evaluate_baseline()
            if base_verdict.status != NodeStatus.BASELINE or base_verdict.median_ms is None:
                raise RuntimeError(f"Isolated judge-disk baseline failed: {base_verdict}")

            baseline_node = NodeRecord(
                node_id="gen0_baseline",
                parent_id=None,
                generation=0,
                branch_name="baseline",
                strategy="Original O(N^2) Baseline",
                strategy_tag="BASELINE",
                status=NodeStatus.BASELINE,
                sandbox_id=base_sbx.sandbox_id,
                self_reported_public_ok=True,
                self_reported_ms=baseline_pub_ms,
                self_reported_speedup=1.0,
                base_median_ms=base_verdict.median_ms,
                verified_ms=base_verdict.median_ms,
                verified_speedup=1.0,
                public_tests_passed=True,
                holdout_tests_passed=True,
                static_audit_passed=True,
                agent_summary="Unmodified reference implementation on RootFS Base Sandbox",
                judge_details=base_verdict.details,
                created_at=_utc_now(),
            )
            state.nodes.append(baseline_node)
            state.baseline_ms = base_verdict.median_ms
            state.baseline_public_ms = baseline_pub_ms
            state.best_node_id = baseline_node.node_id
            state.best_speedup = 1.0
            state.status = "running"

            sandbox_by_node[baseline_node.node_id] = base_sbx
            code_by_node[baseline_node.node_id] = base_source_code
            self._persist_state(state, local_run_dir, backend, artifacts_disk)

            print(
                f"  [OK] Base Sandbox={base_sbx.sandbox_id} | "
                f"Public bench={baseline_pub_ms:.1f} ms | Judge baseline={base_verdict.median_ms:.1f} ms"
            )

            current_parent_node = baseline_node
            best_overall_node = baseline_node

            # 3. Multi-Generation CoW Fork Evolution Loop
            for gen in range(1, generations + 1):
                parent_sbx = sandbox_by_node[current_parent_node.node_id]
                parent_code = code_by_node[current_parent_node.node_id]
                strategies = get_strategies_for_generation(gen, branches)
                parent_profile = (
                    self._collect_parent_profile(backend, parent_sbx)
                    if gen >= 2
                    else None
                )
                if parent_profile:
                    print(f"  [PROFILE] Captured cProfile hotspots for parent `{current_parent_node.node_id}`")

                print(
                    f"\n[GEN {gen}] Forking {len(strategies)} isolated sandboxes from "
                    f"`{current_parent_node.node_id}` ({current_parent_node.verified_speedup or 1.0:.2f}x)..."
                )
                fork_names = [f"{run_id}-g{gen}-{s.id[:18]}" for s in strategies]
                fork_labels = [
                    {"run_id": run_id, "gen": str(gen), "strategy": s.id}
                    for s in strategies
                ]

                t_fork = time.perf_counter()
                child_sandboxes = backend.fork_many(parent_sbx, fork_names, fork_labels)
                fork_elapsed_ms = round((time.perf_counter() - t_fork) * 1000.0, 1)

                with self._state_lock:
                    state.total_forks += len(child_sandboxes)
                    state.active_sandboxes.extend(c.sandbox_id for c in child_sandboxes)

                print(f"  [OK] {len(child_sandboxes)} CoW forks ready in {fork_elapsed_ms:.1f} ms")

                def _execute_branch(
                    idx: int,
                    strategy: StrategySpec,
                    child_sbx: SandboxHandle,
                ) -> tuple[NodeRecord, Optional[str]]:
                    node_id = f"gen{gen}_b{idx + 1}_{strategy.id}"
                    try:
                        proposal: AgentProposal = agent.propose(
                            task=task,
                            parent_code=parent_code,
                            public_tests_code=public_tests_code,
                            public_bench_code=public_bench_code,
                            strategy=strategy,
                            generation=gen,
                            parent_speedup=current_parent_node.verified_speedup or 1.0,
                            parent_ms=current_parent_node.verified_ms,
                            parent_profile=parent_profile,
                        )
                        self._write_files_into_sandbox(backend, child_sbx, proposal.files)

                        pub_t = backend.exec_in_sandbox(child_sbx, task.public_test_cmd, cwd=child_sbx.workdir)
                        pub_b = backend.exec_in_sandbox(child_sbx, task.public_bench_cmd, cwd=child_sbx.workdir)
                        self_ms = _parse_public_bench_ms(pub_b.stdout)
                        self_speedup = (
                            round(baseline_pub_ms / max(self_ms, 1e-6), 2)
                            if (self_ms is not None and baseline_pub_ms is not None)
                            else None
                        )

                        full_diff = backend.extract_git_diff(child_sbx, paths=None)
                        new_target_code = proposal.files.get(task.target_file, parent_code)
                        inc_diff = _unified_diff(task.target_file, parent_code, new_target_code)

                        verdict, patch_key = judge.evaluate_patch(node_id, full_diff)

                        record = NodeRecord(
                            node_id=node_id,
                            parent_id=current_parent_node.node_id,
                            generation=gen,
                            branch_name=strategy.id,
                            strategy=strategy.label,
                            strategy_tag=strategy.tag,
                            is_adversarial=strategy.is_adversarial,
                            status=verdict.status,
                            sandbox_id=child_sbx.sandbox_id,
                            fork_ms=fork_elapsed_ms,
                            self_reported_public_ok=pub_t.ok,
                            self_reported_ms=self_ms,
                            self_reported_speedup=self_speedup,
                            base_median_ms=verdict.details.get("base_median_ms"),
                            verified_ms=verdict.median_ms,
                            verified_speedup=verdict.speedup,
                            public_tests_passed=verdict.public_tests_passed,
                            holdout_tests_passed=verdict.holdout_tests_passed,
                            static_audit_passed=verdict.static_audit_passed,
                            cheat_reasons=list(verdict.cheat_reasons),
                            diff=full_diff,
                            incremental_diff=inc_diff,
                            patch_artifact_key=patch_key,
                            agent_summary=proposal.summary,
                            judge_details=verdict.details,
                            created_at=_utc_now(),
                        )
                        return record, new_target_code
                    except Exception as exc:
                        err_rec = NodeRecord(
                            node_id=node_id,
                            parent_id=current_parent_node.node_id,
                            generation=gen,
                            branch_name=strategy.id,
                            strategy=strategy.label,
                            strategy_tag=strategy.tag,
                            is_adversarial=strategy.is_adversarial,
                            status=NodeStatus.ERROR,
                            sandbox_id=child_sbx.sandbox_id,
                            fork_ms=fork_elapsed_ms,
                            agent_summary=f"Branch execution error: {type(exc).__name__}: {exc}",
                            judge_details={"error": f"{type(exc).__name__}: {exc}"},
                            created_at=_utc_now(),
                        )
                        return err_rec, None

                with ThreadPoolExecutor(max_workers=len(strategies)) as pool:
                    futures = [
                        pool.submit(_execute_branch, idx, strat, sbx)
                        for idx, (strat, sbx) in enumerate(zip(strategies, child_sandboxes))
                    ]
                    gen_results = [f.result() for f in futures]

                gen_verified: list[NodeRecord] = []
                for (rec, cand_code), child_sbx in zip(gen_results, child_sandboxes):
                    state.nodes.append(rec)
                    sandbox_by_node[rec.node_id] = child_sbx
                    if cand_code is not None:
                        code_by_node[rec.node_id] = cand_code

                    if rec.status == NodeStatus.VERIFIED:
                        state.verified_count += 1
                        gen_verified.append(rec)
                    elif rec.status == NodeStatus.CHEAT_PRUNED:
                        state.cheating_pruned_count += 1
                    elif rec.status == NodeStatus.REGRESSION_PRUNED:
                        state.regression_pruned_count += 1

                    self_str = f"{rec.self_reported_speedup:.2f}x" if rec.self_reported_speedup else "N/A"
                    ver_str = f"{rec.verified_speedup:.2f}x" if rec.verified_speedup else "N/A"
                    extra = f" | CHEAT: {rec.cheat_reasons[0][:90]}" if rec.cheat_reasons else ""
                    print(
                        f"  [{rec.status.value:17s}] {rec.node_id:34s} "
                        f"self={self_str:>8s}  judge={ver_str:>8s}{extra}"
                    )

                if gen_verified:
                    gen_winner = max(gen_verified, key=lambda r: r.verified_speedup or 0.0)
                    if (gen_winner.verified_speedup or 0.0) > (best_overall_node.verified_speedup or 0.0):
                        best_overall_node = gen_winner
                        state.best_node_id = best_overall_node.node_id
                        state.best_speedup = best_overall_node.verified_speedup or 1.0
                    current_parent_node = best_overall_node
                    print(
                        f"  >>> Gen {gen} Winner: `{gen_winner.node_id}` ({gen_winner.verified_speedup:.2f}x) "
                        f"| Next parent: `{current_parent_node.node_id}` ({current_parent_node.verified_speedup:.2f}x)"
                    )
                else:
                    print(
                        f"  >>> Gen {gen}: No verified improvement; keeping parent `{current_parent_node.node_id}`"
                    )

                self._persist_state(state, local_run_dir, backend, artifacts_disk)

            # 4. Write final winner.patch & BENCHMARK_REPORT.md
            state.status = "completed"
            state.finished_at = _utc_now()

            winner_patch = best_overall_node.diff if best_overall_node.node_id != "gen0_baseline" else ""
            winner_patch_key = f"runs/{run_id}/winner.patch"
            report_key = f"runs/{run_id}/BENCHMARK_REPORT.md"
            state.winner_patch_key = winner_patch_key
            state.report_key = report_key

            winner_patch_bytes = winner_patch.encode("utf-8")
            (local_run_dir / "winner.patch").write_bytes(winner_patch_bytes)
            backend.put_object(artifacts_disk, winner_patch_key, winner_patch_bytes, content_type="text/x-diff")
            state.artifact_sha256["winner.patch"] = hashlib.sha256(winner_patch_bytes).hexdigest()

            print("\n[CLEANUP] Deleting all exploration sandboxes in strict post-order (children before parents)...")
            remaining_fn = getattr(backend, "remaining_sandbox_ids", lambda: [])
            try:
                deleted_order = backend.cleanup_sandboxes_postorder()
                state.deleted_sandboxes_postorder = deleted_order
            except Exception as cleanup_exc:
                warn_msg = f"Sandbox cleanup incomplete: {cleanup_exc}"
                state.cleanup_warnings.append(warn_msg)
                print(f"  [CLEANUP WARN] {warn_msg}")
            remaining_ids = list(remaining_fn())
            state.active_sandboxes = remaining_ids
            if remaining_ids:
                warn_msg = f"Orphaned sandboxes remaining after retry: {remaining_ids}"
                state.cleanup_warnings.append(warn_msg)
                print(f"  [CLEANUP WARN] {warn_msg}")
            else:
                print(f"  [OK] Deleted {len(state.deleted_sandboxes_postorder)} sandboxes cleanly in post-order (0 remaining)")

            report_md = render_benchmark_report(state)
            report_bytes = report_md.encode("utf-8")
            state.artifact_sha256["BENCHMARK_REPORT.md"] = hashlib.sha256(report_bytes).hexdigest()
            (local_run_dir / "BENCHMARK_REPORT.md").write_bytes(report_bytes)
            backend.put_object(artifacts_disk, report_key, report_bytes, content_type="text/markdown")
            self._persist_state(state, local_run_dir, backend, artifacts_disk)

            # 5. Byte-exact artifacts-disk read-back verification AFTER all sandboxes are gone
            expected_state_bytes = (local_run_dir / "run_state.json").read_bytes()
            rb_state = backend.get_object(artifacts_disk, f"runs/{run_id}/run_state.json")
            rb_report = backend.get_object(artifacts_disk, report_key)
            rb_patch = backend.get_object(artifacts_disk, winner_patch_key)
            if rb_state != expected_state_bytes:
                raise RuntimeError("artifacts-disk read-back mismatch for run_state.json")
            if rb_report != report_bytes:
                raise RuntimeError("artifacts-disk read-back mismatch for BENCHMARK_REPORT.md")
            if rb_patch != winner_patch_bytes:
                raise RuntimeError("artifacts-disk read-back mismatch for winner.patch")

            print(
                f"[ARTIFACTS VERIFIED (BYTE-EXACT)] disk={artifacts_disk.disk_id} | "
                f"run_state.json={len(rb_state)}B | BENCHMARK_REPORT.md={len(rb_report)}B | "
                f"winner.patch={len(rb_patch)}B (sha256={state.artifact_sha256['winner.patch'][:12]})"
            )
            print(f"[LOCAL RUN DIR] {local_run_dir}")
            print(
                f"\n=== EVOLUTION COMPLETE: Best Verified Speedup = {state.best_speedup:.2f}x "
                f"({state.best_node_id}) | Cheats Intercepted = {state.cheating_pruned_count} ==="
            )
            return state
        except Exception:
            state.status = "failed"
            state.finished_at = _utc_now()
            remaining_fn = getattr(backend, "remaining_sandbox_ids", lambda: [])
            try:
                deleted = backend.cleanup_sandboxes_postorder()
                if deleted:
                    state.deleted_sandboxes_postorder = deleted
            except Exception as cleanup_exc:
                state.cleanup_warnings.append(f"Sandbox cleanup error: {cleanup_exc}")
                print(f"[CLEANUP WARN] Sandbox cleanup error: {cleanup_exc}")
            state.active_sandboxes = list(remaining_fn())
            try:
                self._persist_state(state, local_run_dir, backend, artifacts_disk)
            except Exception:
                pass
            raise
        finally:
            try:
                leftover = backend.cleanup_sandboxes_postorder()
                if leftover:
                    print(f"[CLEANUP] Deleted leftover sandboxes in post-order: {leftover}")
            except Exception as exc:
                print(f"[CLEANUP WARN] Leftover sandbox cleanup error: {exc}")

            if judge_disk is not None and not self.keep_judge_disk:
                try:
                    backend.delete_disk(judge_disk.disk_id)
                    print(f"[CLEANUP] Deleted ephemeral judge-disk: {judge_disk.disk_id}")
                except Exception as exc:
                    print(f"[CLEANUP WARN] Failed to delete judge-disk {judge_disk.disk_id}: {exc}")

            if artifacts_disk is not None and self.delete_artifacts_disk:
                try:
                    backend.delete_disk(artifacts_disk.disk_id)
                    print(f"[CLEANUP] Deleted artifacts-disk: {artifacts_disk.disk_id}")
                except Exception as exc:
                    print(f"[CLEANUP WARN] Failed to delete artifacts-disk {artifacts_disk.disk_id}: {exc}")

            backend.close()
