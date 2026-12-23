"""Cas d'usage : consulter et publier les prompts de l'agent (Langfuse)."""

from __future__ import annotations

from spec_api.domain.errors import ConflictError, UpstreamError
from spec_api.domain.prompts import PromptSummary, PromptVersion, check_prompt_name, validate_prompt_text
from spec_api.domain.users import User

from .ports import PromptRegistry
from .users import require_admin


class PromptUseCases:
    def __init__(self, registry: PromptRegistry) -> None:
        self._registry = registry

    def _require_enabled(self) -> None:
        if not self._registry.enabled:
            raise UpstreamError("La gestion des prompts n'est pas configurée (Langfuse absent).")

    @property
    def enabled(self) -> bool:
        return self._registry.enabled

    async def all(self) -> list[PromptSummary]:
        self._require_enabled()
        return await self._registry.all()

    async def get(self, name: str, version: int | None = None) -> PromptVersion:
        self._require_enabled()
        return await self._registry.get(check_prompt_name(name), version)

    def url(self, name: str) -> str:
        return self._registry.prompt_url(name)

    async def publish(self, actor: User, name: str, text: str, commit_message: str) -> PromptVersion:
        """Publie une nouvelle version, étiquetée `production` : le worker la prend au run suivant."""
        require_admin(actor)
        self._require_enabled()
        current = await self._registry.get(check_prompt_name(name))
        validate_prompt_text(text, current.variables)
        return await self._registry.publish(current, text, commit_message.strip()[:200])

    async def restore(self, actor: User, name: str, version: int) -> PromptVersion:
        """Remet en production le texte d'une version passée, sous un nouveau numéro de version."""
        require_admin(actor)
        self._require_enabled()
        current = await self._registry.get(check_prompt_name(name))
        if version == current.version:
            raise ConflictError(f"La version {version} est déjà celle de production.")
        old = await self._registry.get(name, version)
        return await self._registry.publish(current, old.text, f"Retour à la version {version}")
