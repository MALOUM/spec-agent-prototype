"""Carte du dépôt : le dépôt est analysé une fois, sans modèle, puis sert de carte aux rédacteurs.

- `scan_repo` : tree-sitter relève les symboles de chaque fichier de code avec leurs lignes
  exactes ; les titres des documents et les clés des fichiers de configuration jouent le
  même rôle pour le reste du dépôt ;
- `link_files` : graphe « qui référence qui » entre fichiers, et rang de chaque fichier ;
- `describe_files` : une phrase de rôle par fichier, demandée par lots à un modèle bon
  marché, et gardée d'un commit à l'autre tant que le fichier ne change pas ;
- `build_overview` : vue d'ensemble du dépôt à partir de la carte.

L'index est stocké sur S3 sous `index/<dépôt>/<empreinte>/` et ne dépend pas du template :
il est réutilisé par les runs suivants sur le même contenu.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Sequence

import litellm

from . import prompts, runctx
from .config import Settings
from .repo import RepoExplorer
from .template import slugify
from .tracing import observe

SKIP_SUFFIXES = (".lock", ".svg", ".min.js", ".min.css", ".map", ".snap", ".ipynb")
MAX_FILE_BYTES = 400_000
MAX_SYMBOLS_PER_FILE = 150
ROLE_BATCH_FILES = 40
ROLE_WORKERS = 6
# Budget de la carte dans le prompt, en caractères (environ 35 000 tokens).
CATALOG_MAX_CHARS = 120_000

LANGUAGES = {
    ".py": "python", ".pyi": "python", ".go": "go", ".ts": "typescript", ".mts": "typescript",
    ".tsx": "tsx", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".java": "java", ".rs": "rust", ".rb": "ruby", ".php": "php",
    ".cs": "csharp", ".kt": "kotlin", ".kts": "kotlin", ".c": "c", ".h": "c", ".cc": "cpp",
    ".cpp": "cpp", ".hpp": "cpp", ".swift": "swift", ".scala": "scala",
}

# Types de nœuds tree-sitter qui déclarent un symbole, toutes grammaires confondues.
_DEF_RE = re.compile(
    r"^(?:(?:async_)?function|method|class|interface|struct|enum|trait|type(?:_alias)?|module|"
    r"namespace|object|protocol|record|constructor|singleton_method|abstract_class|mod|impl)"
    r"(?:_(?:definition|declaration|item|spec|signature|specifier))?$"
)
_KINDS = (
    ("method", "méthode"), ("constructor", "méthode"), ("function", "fonction"), ("class", "classe"),
    ("interface", "interface"), ("struct", "struct"), ("enum", "enum"), ("trait", "trait"),
    ("impl", "impl"), ("type", "type"), ("mod", "module"), ("namespace", "module"),
    ("object", "objet"), ("protocol", "interface"), ("record", "classe"),
)
# Une fois dans le corps d'une fonction, on ne descend plus : les définitions locales n'aident pas.
_BODY_STOP = ("function", "method", "constructor", "lambda", "arrow_function", "closure")
_IDENT_TYPES = {"identifier", "type_identifier", "property_identifier", "field_identifier", "constant"}
_NAME_FIELDS = ("name", "type")

def index_prefix(repo: str, zip_path: Path) -> str:
    """Préfixe S3 de l'index, lié au contenu exact du zip."""
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()[:16]
    return f"index/{slugify(repo)}/{digest}"


def roles_key(repo: str) -> str:
    """Rôles déjà écrits pour ce dépôt, par empreinte de fichier : partagés entre ses versions."""
    return f"index/{slugify(repo)}/roles.json"


def candidate_files(explorer: RepoExplorer) -> list[str]:
    files = []
    for file in explorer.iter_files():
        rel = explorer.rel(file)
        size = file.stat().st_size
        if rel.lower().endswith(SKIP_SUFFIXES) or size == 0 or size > MAX_FILE_BYTES:
            continue
        if explorer.is_text(file):
            files.append(rel)
    return sorted(files)


# -- symboles -----------------------------------------------------------------


def _kind(node_type: str) -> str:
    for needle, label in _KINDS:
        if needle in node_type:
            return label
    return "symbole"


def _node_name(node) -> str:
    for field in _NAME_FIELDS:
        child = node.child_by_field_name(field)
        if child is not None and child.end_byte - child.start_byte <= 120:
            return child.text.decode("utf-8", errors="replace").split("\n")[0].strip()
    return ""


def _top_level_names(node) -> list[tuple[str, object]]:
    """Constantes et composants déclarés au premier niveau (`X = ...`, `const X = ...`)."""
    found = []
    if node.type in ("lexical_declaration", "variable_declaration", "const_declaration", "var_declaration"):
        for child in node.named_children:
            if child.type in ("variable_declarator", "const_spec", "var_spec"):
                name = _node_name(child)
                if name:
                    found.append((name, node))
    elif node.type == "assignment" and node.parent is not None and node.parent.type != "assignment":
        # Selon la version de la grammaire Python, l'affectation est ou non enveloppée
        # dans un expression_statement : dans les deux cas, on la prend à son propre niveau.
        left = node.child_by_field_name("left")
        if left is not None and left.type == "identifier":
            found.append((left.text.decode("utf-8", errors="replace"), node))
    return found


def code_symbols(source: bytes, language: str) -> tuple[list[dict], set[str]]:
    """Symboles déclarés dans un fichier de code et identifiants qu'il emploie."""
    from tree_sitter_language_pack import get_parser

    tree = get_parser(language).parse(source)
    symbols: list[dict] = []
    idents: set[str] = set()

    def add(name: str, kind: str, node) -> None:
        if len(symbols) < MAX_SYMBOLS_PER_FILE:
            symbols.append(
                {"name": name, "kind": kind, "first": node.start_point[0] + 1, "last": node.end_point[0] + 1}
            )

    # Parcours itératif : la récursion Python déborde sur les fichiers profondément imbriqués.
    stack = [(tree.root_node, "", 0, False)]
    while stack:
        node, parent, depth, in_body = stack.pop()
        if node.type in _IDENT_TYPES:
            idents.add(node.text.decode("utf-8", errors="replace"))
            continue
        prefix, child_in_body = parent, in_body
        if not in_body:
            if _DEF_RE.match(node.type):
                name = _node_name(node)
                if name:
                    full = f"{parent}.{name}" if parent else name
                    add(full, _kind(node.type), node)
                    if any(word in node.type for word in _BODY_STOP):
                        child_in_body = True
                    else:
                        prefix = full
            elif depth <= 3:
                for name, owner in _top_level_names(node):
                    add(f"{parent}.{name}" if parent else name, "constante", owner)
        for child in reversed(node.children):
            stack.append((child, prefix, depth + 1, child_in_body))
    symbols.sort(key=lambda s: (s["first"], -s["last"]))
    return symbols, idents


_MD_HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_RST_UNDERLINE = re.compile(r"^([=\-~^\"'`#*+])\1{2,}\s*$")
_CONFIG_KEY = {
    ".toml": re.compile(r"^\[+([^\]]+)\]+\s*$"),
    ".yml": re.compile(r"^([A-Za-z_][\w.-]*):"),
    ".yaml": re.compile(r"^([A-Za-z_][\w.-]*):"),
    ".json": re.compile(r'^ {0,2}"([^"]+)"\s*:'),
    ".ini": re.compile(r"^\[([^\]]+)\]\s*$"),
    ".cfg": re.compile(r"^\[([^\]]+)\]\s*$"),
}


def text_symbols(lines: list[str], suffix: str) -> list[dict]:
    """Titres d'un document ou clés principales d'un fichier de configuration."""
    marks: list[tuple[int, str, str]] = []
    if suffix in (".md", ".mdx", ".markdown"):
        fenced = False
        for number, line in enumerate(lines, 1):
            if line.lstrip().startswith("```"):
                fenced = not fenced
            match = None if fenced else _MD_HEADING.match(line)
            if match:
                marks.append((number, match.group(2)[:100], "titre"))
    elif suffix in (".rst", ".txt"):
        for number in range(1, len(lines)):
            title = lines[number - 1].strip()
            if title and _RST_UNDERLINE.match(lines[number]) and len(lines[number].strip()) >= len(title):
                if not _RST_UNDERLINE.match(title):
                    marks.append((number, title[:100], "titre"))
    elif suffix in _CONFIG_KEY:
        pattern = _CONFIG_KEY[suffix]
        for number, line in enumerate(lines, 1):
            match = pattern.match(line)
            if match:
                marks.append((number, match.group(1)[:100], "clé"))
    symbols = []
    for position, (first, name, kind) in enumerate(marks[:MAX_SYMBOLS_PER_FILE]):
        last = marks[position + 1][0] - 1 if position + 1 < len(marks) else len(lines)
        symbols.append({"name": name, "kind": kind, "first": first, "last": max(first, last)})
    return symbols


def scan_file(explorer: RepoExplorer, path: str) -> tuple[dict, set[str]]:
    raw = explorer.resolve(path).read_bytes()
    lines = raw.decode("utf-8", errors="replace").splitlines()
    suffix = Path(path).suffix.lower()
    symbols: list[dict] = []
    idents: set[str] = set()
    language = LANGUAGES.get(suffix)
    if language:
        try:
            symbols, idents = code_symbols(raw, language)
        except Exception:  # noqa: BLE001 - grammaire absente ou fichier illisible : pas de symboles
            symbols, idents = [], set()
    else:
        symbols = text_symbols(lines, suffix)
    head = [line.strip()[:140] for line in lines if line.strip()][:10]
    entry = {
        "path": path,
        "lines": len(lines),
        "sha": hashlib.sha256(raw).hexdigest()[:20],
        "code": bool(language),
        "symbols": symbols,
        "head": head,
        "role": "",
        "used_by": [],
        "rank": 0.0,
    }
    return entry, idents


@observe(name="carte tree-sitter", capture_input=False, capture_output=False)
def scan_repo(explorer: RepoExplorer) -> list[dict]:
    """Carte brute du dépôt : symboles, liens entre fichiers et rang, sans appel à un modèle."""
    entries: list[dict] = []
    idents: dict[str, set[str]] = {}
    for path in candidate_files(explorer):
        entry, names = scan_file(explorer, path)
        entries.append(entry)
        idents[path] = names
    link_files(entries, idents)
    return entries


# -- liens entre fichiers ---------------------------------------------------


def link_files(entries: list[dict], idents: dict[str, set[str]]) -> None:
    """Relie les fichiers par les noms qu'ils emploient, puis classe fichiers et symboles.

    Un fichier A « utilise » B s'il emploie un nom déclaré dans B. Un nom déclaré dans
    plusieurs fichiers compte moins, et plus du tout au-delà de cinq : c'est une
    approximation par les noms, pas une résolution des imports.
    """
    defined: dict[str, set[str]] = {}
    for entry in entries:
        if not entry["code"]:
            continue
        for symbol in entry["symbols"]:
            short = symbol["name"].rsplit(".", 1)[-1]
            if len(short) >= 3:
                defined.setdefault(short, set()).add(entry["path"])

    weights: dict[str, dict[str, float]] = {}  # source -> cible -> poids
    referenced: dict[tuple[str, str], int] = {}  # (fichier, nom) -> nombre de fichiers qui l'emploient
    for source, names in idents.items():
        for name in names:
            owners = defined.get(name)
            if not owners or len(owners) > 5:
                continue
            for owner in owners:
                if owner == source:
                    continue
                weights.setdefault(source, {})[owner] = weights.get(source, {}).get(owner, 0.0) + 1.0 / len(owners)
                referenced[(owner, name)] = referenced.get((owner, name), 0) + 1

    paths = [entry["path"] for entry in entries]
    rank = dict.fromkeys(paths, 1.0 / max(1, len(paths)))
    for _ in range(25):  # PageRank simple
        nxt = dict.fromkeys(paths, 0.15 / max(1, len(paths)))
        for source, targets in weights.items():
            total = sum(targets.values())
            for target, weight in targets.items():
                nxt[target] += 0.85 * rank[source] * weight / total
        rank = nxt

    users: dict[str, list[tuple[float, str]]] = {}
    for source, targets in weights.items():
        for target, weight in targets.items():
            users.setdefault(target, []).append((weight, source))
    for entry in entries:
        path = entry["path"]
        entry["rank"] = round(rank[path] * len(paths), 4)
        entry["used_by"] = [source for _, source in sorted(users.get(path, []), key=lambda u: (-u[0], u[1]))[:8]]
        for symbol in entry["symbols"]:
            symbol["refs"] = referenced.get((path, symbol["name"].rsplit(".", 1)[-1]), 0)


# -- appels au modèle -----------------------------------------------------------


def _complete(
    settings: Settings,
    model: str,
    system: str,
    user: str,
    max_tokens: int,
    generation: str = "appel",
    reasoning: str = "",
    context: str = "",
    files: Sequence[tuple[str, str, bytes]] = (),
) -> tuple[str, dict]:
    """Appel simple au modèle. `context` : long texte commun à plusieurs appels (un document entier),
    placé avant `user` et marqué comme préfixe à mettre en cache de prompt : les appels suivants le
    relisent à tarif réduit. Les jetons lus ou écrits en cache sont alors rendus avec le décompte.

    `files` : fichiers joints à la question, `(nom, type MIME, contenu)`. Ils partent en base64 dans
    un bloc `file`, le format que la passerelle LiteLLM traduit pour chaque fournisseur (Bedrock,
    Anthropic, OpenRouter). Leur contenu n'est pas recopié dans les traces."""
    kwargs: dict = {}
    metadata = runctx.llm_metadata(generation) if settings.llm_trace_metadata else {}
    if metadata:
        kwargs["extra_body"] = {"metadata": metadata}
        headers = runctx.llm_headers()
        if headers:
            kwargs["extra_headers"] = headers
    if settings.llm_api_key:
        kwargs["api_key"] = settings.llm_api_key
    if settings.llm_api_base:
        kwargs["api_base"] = settings.llm_api_base
    if reasoning:
        # Effort de raisonnement demandé au modèle (« none » le coupe). Les contrôles sont des
        # classifications : sans cette limite, le raisonnement fait l'essentiel de leur sortie.
        kwargs["reasoning_effort"] = reasoning
    content: str | list[dict] = user
    if context:
        block: dict = {"type": "text", "text": context}
        names = f"{model} {settings.label_of(model)}".lower()
        strategy = settings.prompt_cache_strategy or ("anthropic" if "claude" in names else "auto")
        if settings.prompt_cache and strategy == "anthropic":
            # Claude ne met en cache que ce qu'on lui désigne ; les autres fournisseurs reconnaissent
            # seuls un préfixe identique d'un appel à l'autre.
            block["cache_control"] = {"type": "ephemeral"}
        content = [block, {"type": "text", "text": user}]
    traced = [{"role": "system", "content": system}, {"role": "user", "content": content}]
    messages = traced
    if files:
        parts = content if isinstance(content, list) else [{"type": "text", "text": user}]
        attached = [
            {
                "type": "file",
                "file": {"filename": name, "file_data": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"},
            }
            for name, mime, data in files
        ]
        noted = [{"type": "text", "text": f"[fichier joint : {name}, {len(data)} octets]"} for name, _, data in files]
        messages = [traced[0], {"role": "user", "content": [*parts, *attached]}]
        traced = [traced[0], {"role": "user", "content": [*parts, *noted]}]
    from . import llmtrace

    with llmtrace.generation(
        generation, settings.label_of(model), traced, {"max_tokens": max_tokens, "reasoning_effort": reasoning}
    ) as observed:
        response = litellm.completion(model=model, messages=messages, max_tokens=max_tokens, **kwargs)
        usage = getattr(response, "usage", None)
        details = getattr(usage, "prompt_tokens_details", None)
        counts = {
            "inputTokens": int(getattr(usage, "prompt_tokens", 0) or 0),
            "outputTokens": int(getattr(usage, "completion_tokens", 0) or 0),
        }
        text = response.choices[0].message.content or ""
        billed = getattr(usage, "cost", None)
        cache = {
            "cacheReadInputTokens": int(getattr(details, "cached_tokens", 0) or 0),
            "cacheWriteInputTokens": int(getattr(details, "cache_creation_tokens", 0) or 0),
        }
        observed.finish(text, {**counts, **cache}, float(billed) if isinstance(billed, (int, float)) else None)
    if context:
        counts.update({key: value for key, value in cache.items() if value})
    return text, counts


def parse_json(text: str) -> dict:
    """Extrait l'objet JSON d'une réponse, même entourée de texte ou d'un bloc de code."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("Réponse sans objet JSON")
    return json.loads(text[start : end + 1])


def add_usage(total: dict, counts: dict) -> None:
    for key, value in counts.items():
        total[key] = total.get(key, 0) + value


def _role_block(entry: dict) -> str:
    names = ", ".join(s["name"] for s in top_symbols(entry, 15))
    head = "\n".join(entry["head"])
    return f'<fichier path="{entry["path"]}" lignes="{entry["lines"]}">\n{head}\nSymboles : {names or "(aucun)"}\n</fichier>'


def _roles_call(settings: Settings, batch: list[dict]) -> tuple[dict[str, str], dict]:
    system = prompts.render(prompts.INDEX_ROLES, language=settings.language)
    user = "\n\n".join(map(_role_block, batch))
    text, usage = _complete(settings, settings.llm_model_index, system, user, 4000, "rôles des fichiers")
    try:
        raw = parse_json(text).get("roles") or {}
    except (ValueError, json.JSONDecodeError):
        raw = {}
    known = {entry["path"] for entry in batch}
    roles = {path: str(role).strip()[:300] for path, role in raw.items() if path in known and str(role).strip()}
    return roles, usage


@observe(name="rôles des fichiers", capture_input=False, capture_output=False)
def describe_files(settings: Settings, entries: list[dict], known_roles: dict[str, str]) -> dict:
    """Donne un rôle à chaque fichier. `known_roles` (empreinte -> rôle) évite de refaire l'inchangé.

    Renvoie la consommation et le nombre de fichiers décrits ou repris.
    """
    for entry in entries:
        entry["role"] = known_roles.get(entry["sha"], "")
    todo = [entry for entry in entries if not entry["role"]]
    reused = len(entries) - len(todo)
    batches = [todo[i : i + ROLE_BATCH_FILES] for i in range(0, len(todo), ROLE_BATCH_FILES)]
    usage = {"inputTokens": 0, "outputTokens": 0}
    calls = 0

    def run(batch: list[dict]) -> tuple[dict[str, str], dict, int]:
        roles, counts = _roles_call(settings, batch)
        attempts = 1
        missing = [entry for entry in batch if entry["path"] not in roles]
        if missing and len(missing) < len(batch):  # réponse partielle : on redemande le reste une fois
            more, extra = _roles_call(settings, missing)
            roles.update(more)
            add_usage(counts, extra)
            attempts = 2
        return roles, counts, attempts

    if batches:
        with ThreadPoolExecutor(max_workers=ROLE_WORKERS) as pool:
            for batch, (roles, counts, attempts) in zip(batches, pool.map(runctx.carry(run), batches)):
                add_usage(usage, counts)
                calls += attempts
                for entry in batch:
                    entry["role"] = roles.get(entry["path"], "")
    for entry in entries:
        if entry["role"]:
            known_roles[entry["sha"]] = entry["role"]
        else:  # le modèle n'a rien renvoyé : la première ligne du fichier sert de description
            entry["role"] = (entry["head"][0] if entry["head"] else "")[:120]
    return {"usage": usage, "calls": calls, "described": len(todo), "reused": reused}


@observe(name="vue d'ensemble du dépôt", capture_input=False, capture_output=False)
def build_overview(settings: Settings, repo: str, entries: list[dict]) -> tuple[str, dict]:
    system = prompts.render(prompts.INDEX_OVERVIEW, language=settings.language)
    catalog = render_catalog(entries, max_chars=90_000)
    user = f"Dépôt : {repo}\n\n{catalog}"
    return _complete(settings, settings.llm_model, system, user, 4000, "vue d'ensemble")


# -- rendu ----------------------------------------------------------------------


def top_symbols(entry: dict, limit: int) -> list[dict]:
    """Les symboles les plus employés ailleurs d'abord, puis dans l'ordre du fichier."""
    if limit <= 0:
        return []
    ranked = sorted(entry["symbols"], key=lambda s: (-s.get("refs", 0), s["name"].count("."), s["first"]))[:limit]
    return sorted(ranked, key=lambda s: s["first"])


def _span(symbol: dict) -> str:
    return f"L{symbol['first']}" + (f"-L{symbol['last']}" if symbol["last"] != symbol["first"] else "")


def _render(entries: list[dict], limits: dict[str, int]) -> str:
    lines = []
    for entry in entries:
        line = f"- {entry['path']} ({entry['lines']} lignes) : {entry['role']}"
        symbols = top_symbols(entry, limits[entry["path"]])
        if symbols:
            line += "\n    symboles : " + ", ".join(f"{s['name']} {_span(s)}" for s in symbols)
            hidden = len(entry["symbols"]) - len(symbols)
            if hidden > 0:
                line += f" (+{hidden})"
        if entry["used_by"] and limits[entry["path"]] > 0:
            line += "\n    utilisé par : " + ", ".join(entry["used_by"][:5])
        lines.append(line)
    return "\n".join(lines)


def render_catalog(entries: list[dict], max_chars: int = CATALOG_MAX_CHARS) -> str:
    """Carte du dépôt pour le prompt. Les fichiers les mieux classés gardent le plus de symboles."""
    order = sorted(entries, key=lambda e: -e["rank"])
    third = max(1, len(order) // 3)
    base = {e["path"]: (14 if i < third else 8 if i < 2 * third else 4) for i, e in enumerate(order)}
    for factor in (1.0, 0.6, 0.35, 0.2, 0.1, 0.0):
        limits = {path: int(count * factor) for path, count in base.items()}
        text = _render(entries, limits)
        if len(text) <= max_chars:
            break
    return text


def render_symbols(entry: dict) -> str:
    """Tous les symboles d'un fichier, pour l'outil `file_symbols`."""
    lines = [f"# {entry['path']} ({entry['lines']} lignes) : {entry['role']}"]
    for symbol in entry["symbols"]:
        refs = f", employé par {symbol['refs']} fichiers" if symbol.get("refs") else ""
        lines.append(f"- {symbol['kind']} {symbol['name']} [{entry['path']}:{_span(symbol)}]{refs}")
    if not entry["symbols"]:
        lines.append("(aucun symbole relevé : lis le fichier)")
    if entry["used_by"]:
        lines.append("Utilisé par : " + ", ".join(entry["used_by"]))
    return "\n".join(lines)
