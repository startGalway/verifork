"""Phase 4 tests: FastAPI dashboard endpoints, static assets, and security validation."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from verifork.config import load_config
from verifork.server import create_app


def test_dashboard_api_and_static_assets(monkeypatch, tmp_path: Path) -> None:
    runs_dir = tmp_path / "runs"
    run_id = "vf_demo_test"
    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True)

    sample_state = {
        "run_id": run_id,
        "task_name": "spatial_kernel",
        "task_title": "2D Spatial Radius Kernel Density",
        "backend": "archil",
        "llm_model": "deepseek-chat",
        "status": "completed",
        "created_at": "2026-12-13T09:56:42Z",
        "updated_at": "2026-12-13T09:57:42Z",
        "generations": 2,
        "branches_per_gen": 4,
        "best_node_id": "gen2_b1_symmetric_half_stencil_soa",
        "best_speedup": 80.01,
        "total_forks": 8,
        "verified_count": 6,
        "cheating_pruned_count": 2,
        "regression_pruned_count": 0,
        "judge_disk_id": "dsk-judge-test",
        "artifacts_disk_id": "dsk-artifacts-test",
        "active_sandboxes": [],
        "deleted_sandboxes_postorder": ["sbx-1", "sbx-0"],
        "nodes": [
            {
                "node_id": "gen0_baseline",
                "parent_id": None,
                "generation": 0,
                "branch_name": "baseline",
                "strategy": "Baseline",
                "status": "BASELINE",
                "verified_speedup": 1.0,
            }
        ],
    }
    (run_dir / "run_state.json").write_text(json.dumps(sample_state), encoding="utf-8")
    (run_dir / "BENCHMARK_REPORT.md").write_text("# Report\n", encoding="utf-8")
    (run_dir / "winner.patch").write_text("diff --git a/x b/x\n", encoding="utf-8")

    monkeypatch.setenv("VERIFORK_RUNS_DIR", str(runs_dir))
    cfg = load_config()
    app = create_app(cfg=cfg, demo_runs_dir=tmp_path / "no_demo")
    client = TestClient(app)

    assert client.get("/").status_code == 200
    assert "VeriFork" in client.get("/").text
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200

    health = client.get("/api/health")
    assert health.status_code == 200
    hdata = health.json()
    assert hdata["ok"] is True
    assert "runs_dir" not in hdata
    assert hdata["local_runs_available"] is True

    runs_resp = client.get("/api/runs")
    assert runs_resp.status_code == 200
    payload = runs_resp.json()
    assert payload["latest_run_id"] == run_id
    assert len(payload["runs"]) == 1
    assert payload["runs"][0]["best_speedup"] == 80.01

    detail = client.get(f"/api/runs/{run_id}")
    assert detail.status_code == 200
    assert detail.json()["artifacts_disk_id"] == "dsk-artifacts-test"

    assert client.get(f"/api/runs/{run_id}/report").text == "# Report\n"
    assert "diff --git" in client.get(f"/api/runs/{run_id}/patch").text

    # Reject path traversal attempts
    assert client.get("/api/runs/..%2Fetc%2Fpasswd").status_code in (400, 404)

    # Reject non-allowlisted disk IDs on artifacts proxy (403)
    unauth_disk = client.get("/api/artifacts/dsk-unknown-disk", params={"run_id": run_id})
    assert unauth_disk.status_code == 403

    # Enforce optional token authentication on artifacts proxy (401)
    monkeypatch.setenv("VERIFORK_ARTIFACTS_TOKEN", "secret-demo-token")
    no_tok = client.get("/api/artifacts/dsk-artifacts-test", params={"run_id": run_id})
    assert no_tok.status_code == 401
    bad_tok = client.get(
        "/api/artifacts/dsk-artifacts-test",
        params={"run_id": run_id},
        headers={"X-VeriFork-Token": "wrong"},
    )
    assert bad_tok.status_code == 401

    # Demo runs fallback works when local runs_dir is empty (fresh clone out-of-the-box)
    empty_runs = tmp_path / "empty_runs"
    empty_runs.mkdir()
    monkeypatch.setenv("VERIFORK_RUNS_DIR", str(empty_runs))
    cfg_empty = load_config()
    demo_client = TestClient(create_app(cfg=cfg_empty, demo_runs_dir=runs_dir))
    demo_list = demo_client.get("/api/runs").json()
    assert demo_list["latest_run_id"] == run_id
    assert demo_list["runs"][0]["origin"] == "demo"
    assert demo_client.get(f"/api/runs/{run_id}").status_code == 200
