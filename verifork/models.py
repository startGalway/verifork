"""Core data models for VeriFork evolution trees, judge verdicts, and artifacts."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Optional


class NodeStatus(str, Enum):
    BASELINE = "BASELINE"
    VERIFIED = "VERIFIED"
    CHEAT_PRUNED = "CHEAT_PRUNED"
    REGRESSION_PRUNED = "REGRESSION_PRUNED"
    ERROR = "ERROR"


@dataclass
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


@dataclass
class JudgeVerdict:
    status: NodeStatus
    public_tests_passed: bool = False
    holdout_tests_passed: bool = False
    static_audit_passed: bool = True
    median_ms: Optional[float] = None
    speedup: Optional[float] = None
    cheat_reasons: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        return data


@dataclass
class NodeRecord:
    node_id: str
    parent_id: Optional[str]
    generation: int
    branch_name: str
    strategy: str
    status: NodeStatus
    strategy_tag: str = ""
    is_adversarial: bool = False
    sandbox_id: Optional[str] = None
    fork_ms: Optional[float] = None
    self_reported_public_ok: Optional[bool] = None
    self_reported_ms: Optional[float] = None
    self_reported_speedup: Optional[float] = None
    base_median_ms: Optional[float] = None
    verified_ms: Optional[float] = None
    verified_speedup: Optional[float] = None
    public_tests_passed: Optional[bool] = None
    holdout_tests_passed: Optional[bool] = None
    static_audit_passed: Optional[bool] = None
    cheat_reasons: list[str] = field(default_factory=list)
    diff: str = ""
    incremental_diff: str = ""
    patch_artifact_key: Optional[str] = None
    agent_summary: str = ""
    judge_details: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        return data


@dataclass
class RunState:
    run_id: str
    task_name: str
    task_title: str
    backend: str
    llm_model: str
    status: str
    created_at: str
    updated_at: str
    generations: int
    branches_per_gen: int
    finished_at: Optional[str] = None
    baseline_ms: Optional[float] = None
    baseline_public_ms: Optional[float] = None
    best_node_id: Optional[str] = None
    best_speedup: float = 1.0
    total_forks: int = 0
    cheating_pruned_count: int = 0
    regression_pruned_count: int = 0
    verified_count: int = 0
    judge_disk_id: Optional[str] = None
    artifacts_disk_id: Optional[str] = None
    winner_patch_key: Optional[str] = None
    report_key: Optional[str] = None
    artifact_sha256: dict[str, str] = field(default_factory=dict)
    cleanup_warnings: list[str] = field(default_factory=list)
    active_sandboxes: list[str] = field(default_factory=list)
    deleted_sandboxes_postorder: list[str] = field(default_factory=list)
    nodes: list[NodeRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["nodes"] = [n.to_dict() for n in self.nodes]
        return data
