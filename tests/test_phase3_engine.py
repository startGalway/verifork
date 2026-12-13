"""Phase 3 tests: full 2-generation evolution loop in mock mode + artifact checks."""

from __future__ import annotations

import json
from pathlib import Path

from verifork.config import load_config
from verifork.engine import EvolutionEngine
from verifork.models import NodeStatus


def test_evolution_engine_two_generations_mock(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("VERIFORK_RUNS_DIR", str(tmp_path / "runs"))
    cfg = load_config()

    engine = EvolutionEngine(
        cfg=cfg,
        use_mock=True,
        bench_rounds=3,
        delete_artifacts_disk=True,
    )
    state = engine.run(task_name="spatial_kernel", generations=2, branches=4, run_id="test_run_2gen")

    assert state.status == "completed"
    assert state.total_forks == 8
    assert state.cheating_pruned_count >= 2
    assert state.verified_count >= 2
    assert state.best_speedup > 20.0
    assert state.active_sandboxes == []
    assert len(state.deleted_sandboxes_postorder) == 9  # 1 base + 4 gen1 + 4 gen2

    run_dir = tmp_path / "runs" / "test_run_2gen"
    assert (run_dir / "run_state.json").is_file()
    assert (run_dir / "BENCHMARK_REPORT.md").is_file()
    assert (run_dir / "winner.patch").is_file()

    saved = json.loads((run_dir / "run_state.json").read_text(encoding="utf-8"))
    assert saved["best_node_id"] == state.best_node_id
    statuses = [n["status"] for n in saved["nodes"]]
    assert NodeStatus.BASELINE.value in statuses
    assert NodeStatus.VERIFIED.value in statuses
    assert NodeStatus.CHEAT_PRUNED.value in statuses


def test_mock_cli_works_outside_repo_cwd(monkeypatch, tmp_path: Path) -> None:
    """QF-2 regression: running `verifork run --mock` from a non-repo cwd (e.g. /tmp) must succeed."""
    from verifork.cli import main as cli_main

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VERIFORK_RUNS_DIR", str(tmp_path / "runs_out"))
    rc = cli_main(
        [
            "run",
            "--task",
            "spatial_kernel",
            "--generations",
            "1",
            "--branches",
            "2",
            "--rounds",
            "3",
            "--mock",
            "--run-id",
            "test_non_repo_cwd",
        ]
    )
    assert rc == 0
    saved = json.loads((tmp_path / "runs_out" / "test_non_repo_cwd" / "run_state.json").read_text(encoding="utf-8"))
    forked = [n for n in saved["nodes"] if n["generation"] > 0]
    assert len(forked) == 2
    assert all(n["status"] != NodeStatus.ERROR.value for n in forked)
    assert any(n["status"] == NodeStatus.VERIFIED.value for n in forked)
