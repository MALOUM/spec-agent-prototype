"""Agent Strands qui rédige une section de la spec à partir du repo."""

from __future__ import annotations

import re
from dataclasses import dataclass

from strands import Agent, tool
from strands.models.litellm import LiteLLMModel

from .config import Settings
from .repo import RepoExplorer

SYSTEM_PROMPT = """Tu es un architecte logiciel senior. Tu rédiges UNE section d'une \
spécification technique détaillée à partir du code source d'un dépôt, que tu explores \
avec tes outils (lecture seule).

Méthode
- Explore avant d'écrire : repère les fichiers utiles (list_dir, find_files, search_code) \
puis lis-les (read_file). Ne te fie jamais au seul nom d'un fichier.
- N'affirme que ce que tu as lu dans le dépôt. N'invente ni fichier, ni fonction, ni comportement.

Règles de rédaction
- Langue de rédaction : {language}.
- Réponds uniquement avec le contenu Markdown de la section, sans le titre de la section \
(il est ajouté automatiquement) et sans phrase d'introduction du type « Voici la section ».
- Sous-titres à partir du niveau 3 (###).
- Chaque affirmation technique porte une citation de la forme [chemin/fichier.ext:L10-L42] \
(chemin relatif à la racine du dépôt, numéros de lignes tels qu'affichés par read_file). \
Ne cite que des lignes que tu as réellement lues.
- Quand une information est absente, ambiguë ou déduite sans preuve directe, signale-le \
sur une ligne dédiée : `> ⚠️ **Incertain** : <ce qui manque ou ce qui est supposé>`.
- Les diagrammes sont en Mermaid, dans un bloc ```mermaid, avec une syntaxe valide \
(identifiants de nœuds sans espaces ni accents, libellés entre guillemets doubles).
- Sois précis et concret : noms de modules, de classes, de fonctions, de variables \
d'environnement, formats de données.
- Vise une section dense de 150 lignes au plus : va à l'essentiel, sans recopier de longs \
extraits de code.
"""

USER_PROMPT = """Dépôt : {repo} (commit {commit})

Vue d'ensemble du dépôt ({file_count} fichiers, extensions principales : {extensions}) :
```
{tree}
```

Plan complet de la spécification (pour éviter les redites entre sections) :
{outline}

Section à rédiger : « {title} »
Consignes du template pour cette section :
{instructions}
{extra}"""


@dataclass
class SectionDraft:
    markdown: str
    usage: dict
    tool_calls: int


def build_model(settings: Settings) -> LiteLLMModel:
    client_args: dict = {}
    if settings.llm_api_key:
        client_args["api_key"] = settings.llm_api_key
    if settings.llm_api_base:
        client_args["api_base"] = settings.llm_api_base
    return LiteLLMModel(
        client_args=client_args,
        model_id=settings.llm_model,
        params={"max_tokens": settings.llm_max_tokens},
    )


def build_tools(explorer: RepoExplorer) -> list:
    @tool
    def list_dir(path: str = ".", depth: int = 2) -> str:
        """Liste l'arborescence d'un dossier du dépôt.

        Args:
            path: Dossier relatif à la racine du dépôt ("." pour la racine).
            depth: Profondeur d'exploration, de 1 à 4.
        """
        return _safe(lambda: explorer.list_dir(path, depth))

    @tool
    def read_file(path: str, start_line: int = 1, end_line: int = 0) -> str:
        """Lit un fichier texte du dépôt, avec les numéros de ligne (400 lignes au plus par appel).

        Args:
            path: Fichier relatif à la racine du dépôt.
            start_line: Première ligne à lire (à partir de 1).
            end_line: Dernière ligne à lire (0 pour aller jusqu'à la limite).
        """
        return _safe(lambda: explorer.read_file(path, start_line, end_line or None))

    @tool
    def find_files(glob: str) -> str:
        """Cherche des fichiers par motif glob, par exemple "*.py" ou "src/*/models/*.ts".

        Args:
            glob: Motif appliqué au chemin relatif ou au nom du fichier.
        """
        return _safe(lambda: explorer.find_files(glob))

    @tool
    def search_code(pattern: str, glob: str = "") -> str:
        """Cherche une expression régulière (insensible à la casse) dans les fichiers texte du dépôt.

        Args:
            pattern: Expression régulière Python.
            glob: Filtre optionnel sur les fichiers, par exemple "*.py".
        """
        return _safe(lambda: explorer.search_code(pattern, glob))

    return [list_dir, read_file, find_files, search_code]


def _safe(call) -> str:
    try:
        return call()
    except Exception as exc:  # l'erreur est rendue à l'agent, qui peut corriger son appel
        return f"Erreur : {exc}"


def write_section(
    settings: Settings,
    explorer: RepoExplorer,
    *,
    repo: str,
    commit_sha: str,
    overview: dict,
    outline: list[str],
    title: str,
    instructions: str,
    language: str,
    feedback: str = "",
    previous_markdown: str = "",
) -> SectionDraft:
    extra = ""
    if feedback:
        extra = (
            "\nUne première version de cette section a été relue par un humain.\n"
            f"Retour du relecteur à prendre en compte :\n{feedback}\n"
        )
        if previous_markdown:
            extra += f"\nVersion précédente :\n<version_precedente>\n{previous_markdown}\n</version_precedente>\n"

    prompt = USER_PROMPT.format(
        repo=repo,
        commit=commit_sha[:12] or "inconnu",
        file_count=overview.get("file_count", "?"),
        extensions=", ".join(f"{ext} ({n})" for ext, n in overview.get("top_extensions", [])),
        tree=overview.get("tree", ""),
        outline="\n".join(f"- {t}" for t in outline),
        title=title,
        instructions=instructions or "(aucune consigne : couvre le sujet annoncé par le titre)",
        extra=extra,
    )
    agent = Agent(
        model=build_model(settings),
        tools=build_tools(explorer),
        system_prompt=SYSTEM_PROMPT.format(language=language),
        callback_handler=None,
    )
    result = agent(prompt)
    usage = dict(getattr(result.metrics, "accumulated_usage", {}) or {})
    tool_calls = sum(
        getattr(m, "call_count", 0) for m in getattr(result.metrics, "tool_metrics", {}).values()
    )
    return SectionDraft(markdown=clean_section(str(result), title), usage=usage, tool_calls=tool_calls)


def clean_section(markdown: str, title: str) -> str:
    """Retire un éventuel titre de section répété par le modèle et les espaces superflus."""
    text = markdown.strip()
    lines = text.splitlines()
    if lines and re.match(r"^#{1,2}\s+", lines[0]) and title.lower() in lines[0].lower():
        text = "\n".join(lines[1:]).strip()
    return text
