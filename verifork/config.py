"""Configuration and environment resolution for VeriFork."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv


DEFAULT_ARCHIL_REGION = "aws-us-east-1"
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_LLM_MODEL = "deepseek-chat"


@dataclass(frozen=True)
class VeriForkConfig:
    archil_api_key: Optional[str]
    archil_region: str
    archil_base_image: Optional[str]
    llm_api_key: Optional[str]
    llm_api_key_source: str
    llm_base_url: str
    llm_model: str
    runs_dir: Path

    @property
    def has_archil_key(self) -> bool:
        return bool(self.archil_api_key and self.archil_api_key.strip())

    @property
    def has_llm_key(self) -> bool:
        return bool(self.llm_api_key and self.llm_api_key.strip())


def load_config(env_path: Optional[Path] = None) -> VeriForkConfig:
    """Load configuration from .env and process environment.

    LLM_API_KEY automatically falls back to DEEPSEEK_API_KEY when unset.
    """
    if env_path is not None:
        load_dotenv(dotenv_path=env_path, override=False)
    else:
        load_dotenv(override=False)

    archil_api_key = os.environ.get("ARCHIL_API_KEY") or None
    archil_region = os.environ.get("ARCHIL_REGION") or DEFAULT_ARCHIL_REGION
    archil_base_image = os.environ.get("ARCHIL_BASE_IMAGE") or None

    explicit_llm_key = os.environ.get("LLM_API_KEY") or None
    deepseek_key = os.environ.get("DEEPSEEK_API_KEY") or None
    if explicit_llm_key:
        llm_api_key = explicit_llm_key
        llm_api_key_source = "LLM_API_KEY"
    elif deepseek_key:
        llm_api_key = deepseek_key
        llm_api_key_source = "DEEPSEEK_API_KEY (fallback)"
    else:
        llm_api_key = None
        llm_api_key_source = "missing"

    llm_base_url = os.environ.get("LLM_BASE_URL") or DEFAULT_LLM_BASE_URL
    llm_model = os.environ.get("LLM_MODEL") or DEFAULT_LLM_MODEL
    runs_dir = Path(os.environ.get("VERIFORK_RUNS_DIR", ".verifork_runs")).resolve()

    return VeriForkConfig(
        archil_api_key=archil_api_key,
        archil_region=archil_region,
        archil_base_image=archil_base_image,
        llm_api_key=llm_api_key,
        llm_api_key_source=llm_api_key_source,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
        runs_dir=runs_dir,
    )
