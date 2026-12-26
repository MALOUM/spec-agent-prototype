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
    # Nom du modèle affiché dans la spec (derrière un proxy, `llm_model` n'est qu'un alias).
    llm_model_label: str = ""
    # "anthropic" force les points de cache au format Anthropic, "auto" laisse Strands décider.
    prompt_cache_strategy: str = ""
    # Joindre aux appels les champs de traçage lus par le proxy LiteLLM (session, trace, étiquettes).
    llm_trace_metadata: bool = False
    langfuse_host: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    trace_strands_spans: bool = False
    # Redis du fil d'activité en direct (vide : pas de suivi en direct).
    events_redis_url: str = ""
    prompt_cache_ttl_s: float = 60.0
    # Vrais modèles derrière les alias de l'index et de la relecture (pour les traces).
    llm_model_index_label: str = ""
    llm_model_review_label: str = ""
    # Effort de raisonnement des contrôles : "none" le coupe, vide laisse le modèle décider.
    # Citations : sans raisonnement, un tiers des verdicts changent (bien plus de « partiel » et
    # de « non »), donc "low" et non "none".
    review_reasoning_citations: str = "low"
    review_reasoning_coherence: str = "low"
    # Agent QA : modèle d'embeddings de la recherche dans les documents (vide : recherche lexicale seule).
    embedding_model: str = ""
    # Agent QA : base PostgreSQL (extension pgvector) où sont rangés les passages des documents.
    qa_database_url: str = ""
    # Jusqu'à cette taille (caractères), la spécification est lue en un seul appel ; au-delà,
    # elle est lue par parties puis les exigences relevées sont consolidées. C'est la longueur de
    # la réponse qui limite un appel unique, pas celle du document : une réponse coupée fait
    # basculer sur la lecture par parties.
    qa_single_pass_max_chars: int = 40_000
    # Au-delà du seuil et jusqu'à cette taille, chaque partie est lue avec le document entier sous
    # les yeux du modèle (mis en cache de prompt). Plus long : lecture par parties, avec le plan seul.
    # Bien en deçà de la fenêtre du modèle : la qualité de lecture baisse avant que le contexte soit plein.
    qa_context_max_chars: int = 250_000
    # Nombre de lectures indépendantes de chaque partie. Une seconde lecture retrouve des exigences
    # que la première a manquées : seules celles dont l'extrait cité porte sur un autre endroit
    # du texte sont ajoutées. 1 : une seule lecture.
    qa_extract_passes: int = 2
    # À l'ingestion, le modèle écrit pour chaque passage une phrase qui le situe dans son
    # document ; elle est indexée avec lui (mots et vecteur).
    qa_chunk_context: bool = True
    # Lecteur des PDF : "model" (transcription par le modèle de lecture, par lots de pages),
    # "docling" (modèles locaux de Docling, image construite avec `WITH_DOCLING=true`) ou
    # "simple" (texte seul, sans structure ni tableaux).
    qa_pdf_reader: str = "model"
    # Modèle qui transcrit les PDF. Il doit accepter les PDF en entrée (Claude, Gemini) ; derrière
    # OpenRouter, les autres modèles reçoivent le texte extrait par OpenRouter.
    llm_model_reader: str = ""
    llm_model_reader_label: str = ""
    # Pages confiées à un appel. C'est la longueur de la transcription qui limite un lot : une
    # réponse coupée le fait recouper en deux.
    qa_pdf_batch_pages: int = 10
    # Structure des documents par Docling : lecture des Word, PowerPoint et HTML, et découpage en
    # passages de tous les documents. Aucun modèle n'est chargé pour cela.
    qa_docling: bool = True
    # Reconnaissance de caractères sur les pages sans couche de texte (lecteur "docling" seulement :
    # le modèle de lecture voit les pages numérisées en image).
    qa_ocr: bool = True
    qa_ocr_languages: tuple[str, ...] = ("fr", "en")
    qa_max_pages: int = 300

    def label_of(self, model: str) -> str:
        """Vrai modèle derrière un alias du proxy, pour les traces."""
        if model == self.llm_model:
            return self.llm_model_label or model
        if model == self.llm_model_review and self.llm_model_review_label:
            return self.llm_model_review_label
        if model == self.llm_model_index and self.llm_model_index_label:
            return self.llm_model_index_label
        if model == self.llm_model_reader and self.llm_model_reader_label:
            return self.llm_model_reader_label
        return model


def _pdf_reader(value: str) -> str:
    value = value.lower()
    if value not in ("model", "docling", "simple"):
        raise ValueError(f"QA_PDF_READER={value!r} : valeurs possibles « model », « docling », « simple ».")
    return value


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
        worker_slots=int(_env("WORKER_SLOTS", "8")),
        repo_pack_max_tokens=int(_env("REPO_PACK_MAX_TOKENS", "120000")),
        prompt_cache=_env("PROMPT_CACHE", "true").lower() not in ("0", "false", "no"),
        index_enabled=_env("INDEX_ENABLED", "true").lower() not in ("0", "false", "no"),
        review_enabled=_env("REVIEW_ENABLED", "true").lower() not in ("0", "false", "no"),
        review_fix_imprecise=_env("REVIEW_FIX_IMPRECISE", "false").lower() in ("1", "true", "yes"),
        llm_model_review=_env("LLM_MODEL_REVIEW") or _env("LLM_MODEL_INDEX") or model,
        llm_model_label=_env("LLM_MODEL_LABEL") or model,
        prompt_cache_strategy=_env("PROMPT_CACHE_STRATEGY").lower(),
        llm_trace_metadata=_env("LLM_TRACE_METADATA", "false").lower() in ("1", "true", "yes"),
        langfuse_host=_env("LANGFUSE_HOST"),
        langfuse_public_key=_env("LANGFUSE_PUBLIC_KEY"),
        langfuse_secret_key=_env("LANGFUSE_SECRET_KEY"),
        events_redis_url=_env("EVENTS_REDIS_URL"),
        trace_strands_spans=_env("TRACE_STRANDS_SPANS", "false").lower() in ("1", "true", "yes"),
        prompt_cache_ttl_s=float(_env("PROMPT_CACHE_TTL_S", "60")),
        llm_model_index_label=_env("LLM_MODEL_INDEX_LABEL"),
        llm_model_review_label=_env("LLM_MODEL_REVIEW_LABEL"),
        review_reasoning_citations=_env("REVIEW_REASONING_CITATIONS", "low").lower(),
        review_reasoning_coherence=_env("REVIEW_REASONING_COHERENCE", "low").lower(),
        embedding_model=_env("EMBEDDING_MODEL"),
        qa_database_url=_env("QA_DATABASE_URL"),
        qa_single_pass_max_chars=int(_env("QA_SINGLE_PASS_MAX_CHARS", "40000")),
        qa_context_max_chars=int(_env("QA_CONTEXT_MAX_CHARS", "250000")),
        qa_extract_passes=max(1, min(int(_env("QA_EXTRACT_PASSES", "2")), 4)),
        qa_chunk_context=_env("QA_CHUNK_CONTEXT", "true").lower() not in ("0", "false", "no"),
        qa_pdf_reader=_pdf_reader(_env("QA_PDF_READER", "model")),
        llm_model_reader=_env("LLM_MODEL_READER") or model,
        llm_model_reader_label=_env("LLM_MODEL_READER_LABEL"),
        qa_pdf_batch_pages=max(1, min(int(_env("QA_PDF_BATCH_PAGES", "10")), 50)),
        qa_docling=_env("QA_DOCLING", "true").lower() not in ("0", "false", "no"),
        qa_ocr=_env("QA_OCR", "true").lower() not in ("0", "false", "no"),
        qa_ocr_languages=tuple(code.strip().lower() for code in _env("QA_OCR_LANGUAGES", "fr,en").split(",") if code.strip()),
        qa_max_pages=int(_env("QA_MAX_PAGES", "300")),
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
