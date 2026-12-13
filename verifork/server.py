"""FastAPI backend for the VeriFork Evolution Tree & Anti-Cheat Audit Dashboard."""

from __future__ import annotations

import json
import os
import re
import secrets
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from verifork.config import VeriForkConfig, load_config

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _validate_safe_id(value: str, label: str) -> str:
    if not value or not _SAFE_ID_RE.match(value) or ".." in value:
        raise HTTPException(status_code=400, detail=f"Invalid {label}: {value!r}")
    return value


def _summarize_run(data: dict[str, Any]) -> dict[str, Any]:
    nodes = data.get("nodes") or []
    return {
        "run_id": data.get("run_id", ""),
        "task_name": data.get("task_name", ""),
        "task_title": data.get("task_title", ""),
        "backend": data.get("backend", ""),
        "llm_model": data.get("llm_model", ""),
        "status": data.get("status", "unknown"),
        "created_at": data.get("created_at", ""),
        "updated_at": data.get("updated_at", ""),
        "finished_at": data.get("finished_at"),
        "generations": data.get("generations", 0),
        "branches_per_gen": data.get("branches_per_gen", 0),
        "best_node_id": data.get("best_node_id"),
        "best_speedup": data.get("best_speedup", 1.0),
        "total_forks": data.get("total_forks", 0),
        "verified_count": data.get("verified_count", 0),
        "cheating_pruned_count": data.get("cheating_pruned_count", 0),
        "regression_pruned_count": data.get("regression_pruned_count", 0),
        "judge_disk_id": data.get("judge_disk_id"),
        "artifacts_disk_id": data.get("artifacts_disk_id"),
        "node_count": len(nodes),
        "sandboxes_reclaimed": len(data.get("deleted_sandboxes_postorder") or []),
        "active_sandboxes_count": len(data.get("active_sandboxes") or []),
    }


def create_app(
    cfg: Optional[VeriForkConfig] = None,
    web_dir: Optional[Path] = None,
    demo_runs_dir: Optional[Path] = None,
) -> FastAPI:
    config = cfg or load_config()
    repo_root = Path(__file__).resolve().parent.parent
    resolved_web_dir = (web_dir or (repo_root / "web")).resolve()
    resolved_demo_dir = (demo_runs_dir or (repo_root / "demo_runs")).resolve()

    def _candidate_run_dirs() -> list[tuple[Path, str]]:
        dirs: list[tuple[Path, str]] = [(config.runs_dir, "local")]
        if resolved_demo_dir.is_dir() and resolved_demo_dir != config.runs_dir:
            dirs.append((resolved_demo_dir, "demo"))
        return dirs

    def _locate_run_dir(run_id: str) -> Optional[tuple[Path, str]]:
        for base_dir, origin in _candidate_run_dirs():
            cand = base_dir / run_id
            if (cand / "run_state.json").is_file():
                return cand, origin
        return None

    def _allowed_artifact_disks() -> set[str]:
        allowed: set[str] = set()
        raw_env = os.environ.get("VERIFORK_ALLOWED_ARTIFACT_DISKS", "")
        for item in raw_env.split(","):
            cleaned = item.strip()
            if cleaned:
                allowed.add(cleaned)
        for base_dir, _ in _candidate_run_dirs():
            if not base_dir.is_dir():
                continue
            for child in base_dir.iterdir():
                state_file = child / "run_state.json"
                if not state_file.is_file():
                    continue
                try:
                    data = json.loads(state_file.read_text(encoding="utf-8"))
                    disk_id = data.get("artifacts_disk_id")
                    if isinstance(disk_id, str) and disk_id.strip():
                        allowed.add(disk_id.strip())
                except (OSError, json.JSONDecodeError):
                    continue
        return allowed

    app = FastAPI(
        title="VeriFork Dashboard",
        description="Anti-Cheating Evolutionary Code Optimization Agent on Archil",
        version="0.1.0",
    )

    if resolved_web_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(resolved_web_dir)), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        index_file = resolved_web_dir / "index.html"
        if not index_file.is_file():
            raise HTTPException(status_code=404, detail="Dashboard UI not found in web/index.html")
        return FileResponse(index_file, media_type="text/html")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "local_runs_available": config.runs_dir.is_dir(),
            "runs_dir_name": config.runs_dir.name,
            "demo_runs_available": resolved_demo_dir.is_dir(),
            "archil_configured": config.has_archil_key,
            "archil_region": config.archil_region,
            "llm_model": config.llm_model,
            "artifacts_token_required": bool(os.environ.get("VERIFORK_ARTIFACTS_TOKEN")),
        }

    @app.get("/api/runs")
    def list_runs() -> dict[str, Any]:
        runs: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for base_dir, origin in _candidate_run_dirs():
            if not base_dir.is_dir():
                continue
            for child in base_dir.iterdir():
                if not child.is_dir():
                    continue
                state_file = child / "run_state.json"
                if not state_file.is_file():
                    continue
                try:
                    data = json.loads(state_file.read_text(encoding="utf-8"))
                    rid = data.get("run_id") if isinstance(data, dict) else None
                    if isinstance(rid, str) and rid and rid not in seen_ids:
                        seen_ids.add(rid)
                        summary = _summarize_run(data)
                        summary["origin"] = origin
                        runs.append(summary)
                except (OSError, json.JSONDecodeError):
                    continue

        runs.sort(
            key=lambda r: (
                1 if r.get("origin") == "local" else 0,
                r.get("created_at") or "",
                r.get("run_id") or "",
            ),
            reverse=True,
        )
        latest_id = runs[0]["run_id"] if runs else None
        latest_meta_path = config.runs_dir / "latest.json"
        if latest_meta_path.is_file():
            try:
                latest_meta = json.loads(latest_meta_path.read_text(encoding="utf-8"))
                if isinstance(latest_meta, dict) and latest_meta.get("run_id"):
                    cand_id = str(latest_meta["run_id"])
                    if any(r["run_id"] == cand_id for r in runs):
                        latest_id = cand_id
            except (OSError, json.JSONDecodeError):
                pass

        return {"runs": runs, "latest_run_id": latest_id}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> JSONResponse:
        safe_id = _validate_safe_id(run_id, "run_id")
        located = _locate_run_dir(safe_id)
        if located is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {safe_id}")
        run_dir, origin = located
        state_file = run_dir / "run_state.json"
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            data["_origin"] = origin
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=500, detail=f"Failed to read run_state.json: {exc}") from exc
        return JSONResponse(content=data)

    @app.get("/api/runs/{run_id}/report")
    def get_run_report(run_id: str) -> PlainTextResponse:
        safe_id = _validate_safe_id(run_id, "run_id")
        located = _locate_run_dir(safe_id)
        if located is None:
            raise HTTPException(status_code=404, detail=f"Report not found for run: {safe_id}")
        report_file = located[0] / "BENCHMARK_REPORT.md"
        if not report_file.is_file():
            raise HTTPException(status_code=404, detail=f"Report not found for run: {safe_id}")
        return PlainTextResponse(report_file.read_text(encoding="utf-8"), media_type="text/markdown")

    @app.get("/api/runs/{run_id}/patch")
    def get_run_patch(run_id: str) -> PlainTextResponse:
        safe_id = _validate_safe_id(run_id, "run_id")
        located = _locate_run_dir(safe_id)
        if located is None:
            raise HTTPException(status_code=404, detail=f"Winner patch not found for run: {safe_id}")
        patch_file = located[0] / "winner.patch"
        if not patch_file.is_file():
            raise HTTPException(status_code=404, detail=f"Winner patch not found for run: {safe_id}")
        return PlainTextResponse(patch_file.read_text(encoding="utf-8"), media_type="text/plain")

    @app.get("/api/artifacts/{disk_id}")
    def fetch_from_artifacts_disk(
        disk_id: str,
        run_id: str = Query(..., description="Run ID stored on the Archil artifacts-disk"),
        token: Optional[str] = Query(default=None, description="Optional read-only access token"),
        x_verifork_token: Optional[str] = Header(default=None, alias="X-VeriFork-Token"),
    ) -> JSONResponse:
        """Read `runs/{run_id}/run_state.json` from an allowlisted persistent Archil artifacts-disk."""
        safe_disk = _validate_safe_id(disk_id, "disk_id")
        safe_run = _validate_safe_id(run_id, "run_id")

        required_token = os.environ.get("VERIFORK_ARTIFACTS_TOKEN")
        if required_token:
            supplied = x_verifork_token or token or ""
            if not secrets.compare_digest(supplied, required_token):
                raise HTTPException(status_code=401, detail="Invalid or missing VeriFork artifacts access token.")

        allowed_disks = _allowed_artifact_disks()
        if safe_disk not in allowed_disks:
            raise HTTPException(
                status_code=403,
                detail=(
                    f"Disk {safe_disk!r} is not in the allowlist of known VeriFork artifacts disks. "
                    "Add it to VERIFORK_ALLOWED_ARTIFACT_DISKS to authorize direct cloud proxy access."
                ),
            )

        if not config.has_archil_key:
            raise HTTPException(
                status_code=503,
                detail="ARCHIL_API_KEY is not configured on this server; cannot fetch remote artifacts-disk.",
            )
        assert config.archil_api_key is not None
        try:
            from archil import Archil

            client = Archil(api_key=config.archil_api_key, region=config.archil_region)
            try:
                disk = client.disks.get(safe_disk)
                raw_bytes = disk.get_object(f"runs/{safe_run}/run_state.json")
                data = json.loads(raw_bytes.decode("utf-8"))
                data["_source"] = f"archil://disks/{safe_disk}/runs/{safe_run}/run_state.json"
                return JSONResponse(content=data)
            finally:
                client.close()
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if status_code == 404 or "not found" in str(exc).lower():
                raise HTTPException(
                    status_code=404,
                    detail=f"Artifact runs/{safe_run}/run_state.json or disk {safe_disk} not found.",
                ) from exc
            raise HTTPException(
                status_code=502,
                detail=f"Failed to read runs/{safe_run}/run_state.json from Archil disk {safe_disk}: {exc}",
            ) from exc

    return app


def run_server(host: str = "127.0.0.1", port: int = 8080, cfg: Optional[VeriForkConfig] = None) -> None:
    import uvicorn

    app = create_app(cfg=cfg)
    uvicorn.run(app, host=host, port=port, log_level="info")
