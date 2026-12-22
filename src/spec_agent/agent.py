"""Agent Strands qui rédige une section de la spec à partir du repo."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from strands import Agent, tool
from strands.models.litellm import LiteLLMModel
from strands.models.model import CacheConfig, ModelCapabilities, ModelInfo
from strands.types.exceptions import MaxTokensReachedException

from . import live, prompts, runctx, tracing
from .tracing import observe
from .config import Settings
from .index import render_symbols
from .repo import RepoExplorer

# Bloc commun à toutes les sections d'un run : placé dans le prompt système, il forme avec
# les consignes un préfixe identique d'une section à l'autre, donc lisible depuis le cache.
REPO_CONTEXT = """Dépôt analysé : {repo} (commit {commit})
{file_count} fichiers, extensions principales : {extensions}

{body}"""

CONTEXT_FULL = """Le contenu complet du dépôt est fourni ci-dessous, chaque ligne préfixée par son \
numéro. Appuie-toi dessus en priorité et cite ces numéros de ligne. N'utilise les outils que \
pour un fichier absent de ce pack (binaire, ignoré) ou pour vérifier un doute.

<depot>
{pack}
</depot>"""

CONTEXT_MAP = """Une carte compressée du dépôt est fournie ci-dessous (arborescence, signatures \
des classes et fonctions, sans le corps du code ni les numéros de ligne). Sers-t'en pour savoir \
où chercher, puis lis les fichiers utiles avec read_file avant de les citer : les numéros de \
ligne des citations viennent toujours de read_file.

{note}
<carte_du_depot>
{pack}
</carte_du_depot>"""

MAP_CODE_ONLY_NOTE = """La carte ne couvre que le code : la documentation (.md, .rst, .txt) et les fichiers \
de données ou de configuration JSON n'y figurent pas. Ils existent peut-être : cherche-les avec \
find_files et list_dir. Arborescence de premier niveau :
```
{tree}
```
"""

# Mode index : la vue d'ensemble et la carte sont communes à toutes les sections (préfixe
# mis en cache).
CONTEXT_INDEX = """Le dépôt a été analysé au préalable. Tu disposes ci-dessous de sa vue d'ensemble \
et de sa carte : pour chaque fichier, son rôle, ses principaux symboles avec leurs lignes et les \
fichiers qui l'utilisent. Les lignes des symboles ont été relevées par analyse syntaxique : elles \
sont exactes et te disent où lire. La carte ne montre pas le corps du code : avant d'affirmer un \
comportement, lis le passage avec read_files, en regroupant tes lectures dans un minimum d'appels. \
file_symbols donne la liste complète des symboles d'un fichier quand la carte l'abrège (+N).

<vue_d_ensemble>
{overview}
</vue_d_ensemble>

<carte_du_depot>
{catalog}
</carte_du_depot>{config}"""

CONTEXT_CONFIG = """

Les fichiers de configuration du projet sont reproduits ci-dessous en entier (ou jusqu'à la ligne \
indiquée), avec leurs numéros de ligne : cite-les directement, sans les relire avec un outil.

<fichiers_de_configuration>
{files}
</fichiers_de_configuration>"""

CONTEXT_TOOLS = """Arborescence du dépôt :
```
{tree}
```"""

USER_PROMPT = """Plan complet de la spécification (pour éviter les redites entre sections) :
{outline}

Section à rédiger : « {title} »
Consignes du template pour cette section :
{instructions}
{extra}"""

CONTINUE_PROMPT = (
    "Ta réponse a été coupée par la limite de longueur. Reprends exactement au caractère où "
    "tu t'es arrêté, sans rien répéter et sans phrase de transition, puis termine la section."
)
MAX_CONTINUATIONS = 2


@dataclass
class SectionDraft:
    markdown: str
    usage: dict
    tool_calls: int
    continuations: int = 0


def build_model(settings: Settings, generation: str = "agent") -> LiteLLMModel:
    from .llmtrace import TracedLiteLLMModel

    client_args: dict = {}
    if settings.llm_api_key:
        client_args["api_key"] = settings.llm_api_key
    if settings.llm_api_base:
        client_args["api_base"] = settings.llm_api_base
    config: dict = {"model_id": settings.llm_model, "params": {"max_tokens": settings.llm_max_tokens}}
    metadata = runctx.llm_metadata(generation) if settings.llm_trace_metadata else {}
    if metadata:
        # Derrière le proxy LiteLLM : range l'appel dans la session et la trace Langfuse du run.
        config["params"]["extra_body"] = {"metadata": metadata}
        headers = runctx.llm_headers()
        if headers:
            config["params"]["extra_headers"] = headers
    if settings.prompt_cache:
        # Strands pose les points de cache (outils, prompt système, conversation) quand le
        # modèle les accepte, et ne fait rien sinon.
        # Derrière une passerelle (OpenRouter, proxy LiteLLM), "auto" ne reconnaît pas le
        # modèle : pour Claude on demande explicitement les points de cache au format Anthropic.
        # PROMPT_CACHE_STRATEGY tranche quand le nom du modèle n'est qu'un alias du proxy.
        names = f"{settings.llm_model} {settings.llm_model_label}".lower()
        strategy = settings.prompt_cache_strategy or ("anthropic" if "claude" in names else "auto")
        config["cache_config"] = CacheConfig(strategy=strategy)
        if strategy == "anthropic":
            # Derrière la passerelle, l'identifiant n'est qu'un alias (`openai/spec-writer`) : Strands ne
            # peut pas deviner que le modèle accepte les points de cache, il faut le lui déclarer.
            # Sans cela aucun point n'est posé et tout le contexte du dépôt est refacturé à chaque appel.
            config["model_info"] = ModelInfo(capabilities=ModelCapabilities(prompt_caching="cache_points"))
    return TracedLiteLLMModel(
        trace_name=generation, trace_label=settings.llm_model_label, client_args=client_args, **config
    )


def build_tools(explorer: RepoExplorer, index_entries: list[dict] | None = None) -> list:
    @tool
    @tracing.bound
    @live.tool_events
    @observe(as_type="tool", capture_output=False)
    def list_dir(path: str = ".", depth: int = 2) -> str:
        """Liste l'arborescence d'un dossier du dépôt.

        Args:
            path: Dossier relatif à la racine du dépôt ("." pour la racine).
            depth: Profondeur d'exploration, de 1 à 4.
        """
        return _safe(lambda: explorer.list_dir(path, depth))

    @tool

    @tracing.bound

    @live.tool_events

    @observe(as_type="tool", capture_output=False)
    def read_file(path: str, start_line: int = 1, end_line: int = 0) -> str:
        """Lit un fichier texte du dépôt, avec les numéros de ligne (400 lignes au plus par appel).

        Args:
            path: Fichier relatif à la racine du dépôt.
            start_line: Première ligne à lire (à partir de 1).
            end_line: Dernière ligne à lire (0 pour aller jusqu'à la limite).
        """
        return _safe(lambda: explorer.read_file(path, start_line, end_line or None))

    @tool

    @tracing.bound

    @live.tool_events

    @observe(as_type="tool", capture_output=False)
    def read_files(requests: list[dict]) -> str:
        """Lit plusieurs passages en un seul appel. À préférer à plusieurs read_file successifs.

        Args:
            requests: Liste d'objets {"path": "chemin", "start_line": 1, "end_line": 80}.
                start_line et end_line sont optionnels. 12 passages au plus par appel.
        """
        parts = []
        for request in list(requests)[:12]:
            if not isinstance(request, dict) or not request.get("path"):
                parts.append("Erreur : chaque requête doit avoir un champ path.")
                continue
            start = int(request.get("start_line") or 1)
            end = int(request.get("end_line") or 0) or None
            parts.append(_safe(lambda: explorer.read_file(str(request["path"]), start, end)))
        return "\n\n".join(parts) or "Aucune requête."

    @tool

    @tracing.bound

    @live.tool_events

    @observe(as_type="tool", capture_output=False)
    def find_files(glob: str) -> str:
        """Cherche des fichiers par motif glob, par exemple "*.py" ou "src/*/models/*.ts".

        Args:
            glob: Motif appliqué au chemin relatif ou au nom du fichier.
        """
        return _safe(lambda: explorer.find_files(glob))

    @tool

    @tracing.bound

    @live.tool_events

    @observe(as_type="tool", capture_output=False)
    def search_code(pattern: str, glob: str = "") -> str:
        """Cherche une expression régulière (insensible à la casse) dans les fichiers texte du dépôt.

        Args:
            pattern: Expression régulière Python.
            glob: Filtre optionnel sur les fichiers, par exemple "*.py".
        """
        return _safe(lambda: explorer.search_code(pattern, glob))

    tools = [list_dir, read_file, read_files, find_files, search_code]
    if index_entries:
        by_path = {entry["path"]: entry for entry in index_entries}

        @tool

        @tracing.bound

        @live.tool_events

        @observe(as_type="tool", capture_output=False)
        def file_symbols(paths: list[str]) -> str:
            """Liste tous les symboles de fichiers du dépôt (classes, fonctions, titres) avec leurs lignes.

            Args:
                paths: Chemins relatifs à la racine du dépôt, 8 au plus.
            """
            parts = []
            for path in list(paths)[:8]:
                entry = by_path.get(str(path).strip().lstrip("./"))
                parts.append(render_symbols(entry) if entry else f"Erreur : {path} n'est pas dans la carte.")
            return "\n\n".join(parts) or "Aucun chemin."

        tools.append(file_symbols)
    return tools


def _safe(call) -> str:
    try:
        return call()
    except Exception as exc:  # l'erreur est rendue à l'agent, qui peut corriger son appel
        return f"Erreur : {exc}"


def build_system_prompt(
    *,
    language: str,
    repo: str,
    commit_sha: str,
    overview: dict,
    context_mode: str,
    repo_pack: str,
    code_only: bool = False,
) -> list[dict]:
    if context_mode == "index" and repo_pack:
        index_data = json.loads(repo_pack)
        config = index_data.get("config") or ""
        body = CONTEXT_INDEX.format(
            overview=index_data["overview"],
            catalog=index_data["catalog"],
            config=CONTEXT_CONFIG.format(files=config) if config else "",
        )
    elif context_mode == "full" and repo_pack:
        body = CONTEXT_FULL.format(pack=repo_pack)
    elif context_mode == "map" and repo_pack:
        note = MAP_CODE_ONLY_NOTE.format(tree=overview.get("tree", "")) if code_only else ""
        body = CONTEXT_MAP.format(pack=repo_pack, note=note)
    else:
        body = CONTEXT_TOOLS.format(tree=overview.get("tree", ""))
    context = REPO_CONTEXT.format(
        repo=repo,
        commit=commit_sha[:12] or "inconnu",
        file_count=overview.get("file_count", "?"),
        extensions=", ".join(f"{ext} ({n})" for ext, n in overview.get("top_extensions", [])),
        body=body,
    )
    return [{"text": prompts.render(prompts.SECTION_SYSTEM, language=language)}, {"text": context}]


def _last_assistant_text(agent: Agent) -> str:
    for message in reversed(agent.messages):
        if message.get("role") == "assistant":
            return "".join(block.get("text", "") for block in message.get("content", []))
    return ""


def run_with_continuation(agent: Agent, prompt: str) -> tuple[str, int]:
    """Lance l'agent ; si la réponse est coupée par la limite de tokens, la fait continuer.

    Évite de relancer toute la section (et de repayer toute l'exploration) pour une coupure.
    """
    parts: list[str] = []
    continuations = 0
    while True:
        try:
            result = agent(prompt)
            parts.append(str(result))
            return "".join(parts), continuations
        except MaxTokensReachedException:
            partial = _last_assistant_text(agent)
            if continuations >= MAX_CONTINUATIONS or not partial.strip():
                raise
            parts.append(partial)
            continuations += 1
            prompt = CONTINUE_PROMPT


def make_agent(
    settings: Settings,
    explorer: RepoExplorer,
    *,
    language: str,
    repo: str,
    commit_sha: str,
    overview: dict,
    context_mode: str = "tools",
    repo_pack: str = "",
    code_only: bool = False,
    index_entries: list[dict] | None = None,
    generation: str = "rédaction",
    callback_handler: Callable[..., None] | None = None,
) -> Agent:
    """Agent de rédaction. Le relecteur le réutilise : même préfixe de prompt, donc même cache."""
    return Agent(
        model=build_model(settings, generation),
        tools=build_tools(explorer, index_entries),
        system_prompt=build_system_prompt(
            language=language,
            repo=repo,
            commit_sha=commit_sha,
            overview=overview,
            context_mode=context_mode,
            repo_pack=repo_pack,
            code_only=code_only,
        ),
        callback_handler=callback_handler,
    )


def agent_usage(agent: Agent) -> tuple[dict, int]:
    metrics = agent.event_loop_metrics
    usage = dict(getattr(metrics, "accumulated_usage", {}) or {})
    tool_calls = sum(getattr(m, "call_count", 0) for m in getattr(metrics, "tool_metrics", {}).values())
    return usage, tool_calls


@observe(name="agent de rédaction", as_type="agent", capture_input=False, capture_output=False)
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
    context_mode: str = "tools",
    repo_pack: str = "",
    code_only: bool = False,
    index_entries: list[dict] | None = None,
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
        outline="\n".join(f"- {t}" for t in outline),
        title=title,
        instructions=instructions or "(aucune consigne : couvre le sujet annoncé par le titre)",
        extra=extra,
    )
    # Suivi en direct : le texte part vers l'écran au fur et à mesure que le modèle l'écrit.
    stream = live.text_stream()
    live.emit("scope_start", title=title, regeneration=bool(feedback))
    agent = make_agent(
        settings,
        explorer,
        language=language,
        repo=repo,
        commit_sha=commit_sha,
        overview=overview,
        context_mode=context_mode,
        repo_pack=repo_pack,
        code_only=code_only,
        index_entries=index_entries,
        callback_handler=stream,
    )
    tracing.annotate(
        input={"title": title, "instructions": instructions, "feedback": feedback},
        metadata={"context_mode": context_mode, "language": language},
    )
    try:
        text, continuations = run_with_continuation(agent, prompt)
    except Exception as exc:
        stream.flush()
        live.emit("scope_end", ok=False, message=str(exc)[:300])
        raise
    stream.flush()
    usage, tool_calls = agent_usage(agent)
    markdown = clean_section(text, title)
    live.emit("scope_end", ok=True, tool_calls=tool_calls)
    tracing.annotate(output=markdown, metadata={"tool_calls": tool_calls, "continuations": continuations, **usage})
    return SectionDraft(markdown=markdown, usage=usage, tool_calls=tool_calls, continuations=continuations)


def clean_section(markdown: str, title: str) -> str:
    """Retire un éventuel titre de section répété par le modèle et les espaces superflus."""
    text = markdown.strip()
    lines = text.splitlines()
    if lines and re.match(r"^#{1,2}\s+", lines[0]) and title.lower() in lines[0].lower():
        text = "\n".join(lines[1:]).strip()
    return text
