"""Configuration lue depuis l'environnement."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    llm_model: str
    llm_model_index: str
    llm_api_key: str
    llm_api_base: str
    llm_max_tokens: int
    github_token: str
    s3_endpoint: str
    s3_bucket: str
    s3_region: str
    work_dir: Path
    language: str
    worker_slots: int
    repo_pack_max_tokens: int
    prompt_cache: bool
    index_enabled: bool
    review_enabled: bool
    review_fix_imprecise: bool
    llm_model_review: str


def load_settings() -> Settings:
    model = _env("LLM_MODEL", "anthropic/claude-sonnet-5-5")
    return Settings(
        llm_model=model,
        llm_model_index=_env("LLM_MODEL_INDEX") or model,
        llm_api_key=_env("LLM_API_KEY"),
        llm_api_base=_env("LLM_API_BASE"),
        llm_max_tokens=int(_env("LLM_MAX_TOKENS", "16000")),
        github_token=_env("GITHUB_TOKEN"),
        s3_endpoint=_env("S3_ENDPOINT_URL"),
        s3_bucket=_env("S3_BUCKET", "spec-agent"),
        s3_region=_env("AWS_REGION", "us-east-1"),
        work_dir=Path(_env("WORK_DIR", "/work")),
        language=_env("SPEC_LANGUAGE", "français"),
        worker_slots=int(_env("WORKER_SLOTS", "4")),
        repo_pack_max_tokens=int(_env("REPO_PACK_MAX_TOKENS", "120000")),
        prompt_cache=_env("PROMPT_CACHE", "true").lower() not in ("0", "false", "no"),
        index_enabled=_env("INDEX_ENABLED", "true").lower() not in ("0", "false", "no"),
        review_enabled=_env("REVIEW_ENABLED", "true").lower() not in ("0", "false", "no"),
        review_fix_imprecise=_env("REVIEW_FIX_IMPRECISE", "false").lower() in ("1", "true", "yes"),
        llm_model_review=_env("LLM_MODEL_REVIEW") or _env("LLM_MODEL_INDEX") or model,
    )


def ensure_hatchet_token(timeout_s: int = 180) -> None:
    """Charge le token Hatchet depuis un fichier partagé s'il n'est pas dans l'env.

    En local, le service `hatchet-token` du docker-compose écrit le token dans un
    volume partagé. En cible (ECS), `HATCHET_CLIENT_TOKEN` viendra d'un secret.
    """
    if _env("HATCHET_CLIENT_TOKEN"):
        return
    token_file = _env("HATCHET_CLIENT_TOKEN_FILE")
    if not token_file:
        raise RuntimeError("HATCHET_CLIENT_TOKEN ou HATCHET_CLIENT_TOKEN_FILE est requis")
    path = Path(token_file)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.is_file():
            token = path.read_text().strip()
            if token:
                os.environ["HATCHET_CLIENT_TOKEN"] = token
                return
        time.sleep(2)
    raise RuntimeError(f"Token Hatchet introuvable dans {path} après {timeout_s}s")
