"""Configuration lue depuis l'environnement."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    environment: str = "development"
    log_level: str = "INFO"
    # Swagger et ReDoc ne sont exposés que sur demande.
    docs_enabled: bool = False

    database_url: str = "postgresql+asyncpg://specagent:specagent@postgres:5432/specagent"

    # Premier compte administrateur, créé si la base ne contient aucun compte.
    admin_email: str = ""
    admin_password: str = ""

    cookie_name: str = "spec_session"
    # À activer dès que l'application est servie en HTTPS.
    cookie_secure: bool = False
    session_lifetime_hours: int = 12
    session_idle_minutes: int = 120
    login_max_attempts: int = 5
    login_window_minutes: int = 15

    max_upload_mb: int = 200
    cache_dir: Path = Path("/tmp/spec-api")  # noqa: S108

    s3_endpoint_url: str = ""
    s3_bucket: str = "spec-agent"
    aws_region: str = "us-east-1"

    hatchet_client_token: str = ""
    hatchet_client_token_file: str = ""
    hatchet_api_url: str = Field(default="", validation_alias="HATCHET_CLIENT_SERVER_URL")

    # Redis du fil d'activité en direct, écrit par le worker (vide : pas de suivi en direct).
    events_redis_url: str = ""

    langfuse_host: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_project_id: str = ""

    litellm_base_url: str = ""
    litellm_api_key: str = ""

    # Jira Cloud, commun aux applications qui y envoient leur travail (Agent PO, Agent QA).
    # Le jeton se crée sur https://id.atlassian.com/manage-profile/security/api-tokens.
    jira_base_url: str = ""
    jira_email: str = ""
    jira_api_token: str = ""
    # Projet proposé par défaut au moment de l'envoi.
    jira_project_key: str = ""

    # Adresses vues depuis le navigateur, pour les liens de l'interface.
    hatchet_public_url: str = "http://localhost:8888"
    langfuse_public_url: str = "http://localhost:3000"
    litellm_public_url: str = "http://localhost:4000"
    s3_console_public_url: str = "http://localhost:9001"

    # Agent QA : taille maximale d'un document chargé (spécification, document de contexte).
    max_document_mb: int = 25
    # Xray Cloud : clé d'API créée dans Jira (Applications > Xray > Clés d'API).
    xray_base_url: str = "https://xray.cloud.getxray.app"
    xray_client_id: str = ""
    xray_client_secret: str = ""

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_host and self.langfuse_public_key and self.langfuse_secret_key)
