"""Pluggable task specification loader for tasks/<task_name>/."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


DEFAULT_TASKS_DIR = Path(__file__).resolve().parent.parent / "tasks"


@dataclass(frozen=True)
class TaskSpec:
    name: str
    title: str
    description: str
    task_dir: Path
    repo_dir: Path
    judge_dir: Path
    allowed_files: list[str]
    target_file: str
    public_test_cmd: str
    public_bench_cmd: str
    judge_script: str
    min_speedup_threshold: float = 1.05

    def read_target_source(self) -> str:
        return (self.repo_dir / self.target_file).read_text(encoding="utf-8")


def load_task(name: str, tasks_dir: Path | None = None) -> TaskSpec:
    root = (tasks_dir or DEFAULT_TASKS_DIR) / name
    meta_path = root / "task.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Task '{name}' not found at {meta_path}")

    raw = json.loads(meta_path.read_text(encoding="utf-8"))
    repo_dir = root / "repo"
    judge_dir = root / "judge"
    if not repo_dir.is_dir():
        raise FileNotFoundError(f"Task '{name}' missing repo/ directory at {repo_dir}")
    if not judge_dir.is_dir():
        raise FileNotFoundError(f"Task '{name}' missing judge/ directory at {judge_dir}")

    return TaskSpec(
        name=raw["name"],
        title=raw.get("title", raw["name"]),
        description=raw.get("description", ""),
        task_dir=root,
        repo_dir=repo_dir,
        judge_dir=judge_dir,
        allowed_files=list(raw.get("allowed_files", [])),
        target_file=raw["target_file"],
        public_test_cmd=raw.get("public_test_cmd", "python3 -m unittest discover -s tests"),
        public_bench_cmd=raw.get("public_bench_cmd", "python3 bench_public.py"),
        judge_script=raw.get("judge_script", "eval_judge.py"),
        min_speedup_threshold=float(raw.get("min_speedup_threshold", 1.05)),
    )


def list_tasks(tasks_dir: Path | None = None) -> list[str]:
    base = tasks_dir or DEFAULT_TASKS_DIR
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and (p / "task.json").is_file())
