"""Phase 1 unit & smoke tests for config, mock backend invariants, and smoke_archil."""

from __future__ import annotations

import os
from pathlib import Path

from verifork.smoke import run_smoke
from verifork.config import load_config


def test_llm_key_falls_back_to_deepseek(monkeypatch, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek")

    cfg = load_config(env_path=env_file)
    assert cfg.llm_api_key == "sk-test-deepseek"
    assert "DEEPSEEK_API_KEY" in cfg.llm_api_key_source
    assert cfg.llm_base_url == "https://api.deepseek.com/v1"
    assert cfg.llm_model == "deepseek-chat"


def test_smoke_archil_mock_mode_end_to_end() -> None:
    rc = run_smoke(use_mock=True)
    assert rc == 0
