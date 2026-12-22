"""Cas d'usage : templates de spécification."""

from __future__ import annotations

from spec_api.domain.errors import ConflictError, NotFoundError, PermissionDeniedError
from spec_api.domain.templates import ParsedTemplate, Template, parse_template, validate_template
from spec_api.domain.users import User

from .ports import Clock, TemplateRepository, TokenService, UnitOfWork


class TemplateUseCases:
    def __init__(
        self, templates: TemplateRepository, tokens: TokenService, clock: Clock, uow: UnitOfWork
    ) -> None:
        self._templates = templates
        self._tokens = tokens
        self._clock = clock
        self._uow = uow

    async def all(self) -> list[Template]:
        return await self._templates.all()

    async def get(self, template_id: str) -> Template:
        template = await self._templates.get(template_id)
        if template is None:
            raise NotFoundError("Template introuvable.")
        return template

    @staticmethod
    def preview(content: str) -> ParsedTemplate:
        return parse_template(content)

    async def create(self, actor: User, *, name: str, description: str, content: str) -> Template:
        validate_template(name, content)
        name = name.strip()
        if await self._templates.get_by_name(name):
            raise ConflictError("Un template porte déjà ce nom.")
        now = self._clock.now()
        template = Template(
            id=self._tokens.new_id(),
            name=name,
            description=description.strip()[:500],
            content=content,
            is_default=False,
            created_by=actor.id,
            created_at=now,
            updated_at=now,
        )
        await self._templates.add(template)
        await self._uow.commit()
        return template

    async def update(
        self, actor: User, template_id: str, *, name: str, description: str, content: str
    ) -> Template:
        template = await self.get(template_id)
        self._check_can_edit(actor, template)
        validate_template(name, content)
        name = name.strip()
        other = await self._templates.get_by_name(name)
        if other and other.id != template.id:
            raise ConflictError("Un template porte déjà ce nom.")
        template.name = name
        template.description = description.strip()[:500]
        template.content = content
        template.updated_at = self._clock.now()
        await self._templates.update(template)
        await self._uow.commit()
        return template

    async def delete(self, actor: User, template_id: str) -> None:
        template = await self.get(template_id)
        self._check_can_edit(actor, template)
        if template.is_default:
            raise ConflictError("Le template par défaut ne peut pas être supprimé.")
        await self._templates.delete(template.id)
        await self._uow.commit()

    @staticmethod
    def _check_can_edit(actor: User, template: Template) -> None:
        if not actor.is_admin and template.created_by != actor.id:
            raise PermissionDeniedError(
                "Seuls l'auteur du template et les administrateurs peuvent le modifier."
            )

    async def ensure_default(self, name: str, content: str) -> None:
        """Installe le template fourni avec l'application s'il n'y en a aucun par défaut."""
        if any(t.is_default for t in await self._templates.all()):
            return
        now = self._clock.now()
        await self._templates.add(
            Template(
                id=self._tokens.new_id(),
                name=name,
                description="Template fourni avec l'application.",
                content=content,
                is_default=True,
                created_by=None,
                created_at=now,
                updated_at=now,
            )
        )
        await self._uow.commit()
