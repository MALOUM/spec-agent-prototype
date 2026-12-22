"""Index du dépôt : le dépôt est lu une fois, les sections sont écrites à partir de fiches.

- `index_batch` : un appel simple (sans boucle d'agent) lit quelques fichiers numérotés et
  produit une fiche par fichier, chaque élément gardant sa référence de lignes ;
- `build_overview` : vue d'ensemble du dépôt à partir du catalogue des fiches ;
- `select_paths` : choisit les fiches utiles à une section.

L'index est stocké sur S3 sous `index/<dépôt>/<empreinte>/` et ne dépend pas du template :
il est réutilisé par les runs suivants sur le même contenu.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import litellm

from .config import Settings
from .repo import RepoExplorer
from .template import slugify

SKIP_SUFFIXES = (".lock", ".svg", ".min.js", ".min.css", ".map", ".snap", ".ipynb")
MAX_FILE_BYTES = 150_000
# Lots petits : la réponse (une fiche par fichier) doit tenir sans être coupée.
BATCH_CHARS = 30_000
BATCH_FILES = 4

FICHES_SYSTEM = """Tu analyses des fichiers d'un dépôt pour construire un index technique. \
Pour chaque fichier fourni (lignes numérotées), produis une fiche factuelle. N'invente rien.

Réponds uniquement avec un objet JSON de la forme :
{"fiches": [{
  "path": "chemin exact du fichier",
  "role": "une phrase : à quoi sert ce fichier",
  "symbols": [{"name": "Classe.methode ou fonction", "kind": "class|function|method|constant|section",
               "lines": "L10-L42", "summary": "une phrase"}],
  "depends_on": ["modules ou chemins importés ou référencés"],
  "notes": [{"text": "comportement notable, limite, valeur par défaut, piège", "lines": "L12-L15"}]
}]}

Règles : une fiche par fichier, dans l'ordre donné. Les numéros de ligne sont ceux affichés. \
Au plus 15 symboles par fichier, les plus structurants d'abord. Pour un fichier de documentation \
ou de configuration, les symboles sont ses sections ou clés principales. Rédige en {language}."""

OVERVIEW_SYSTEM = """Tu rédiges la vue d'ensemble technique d'un dépôt à partir du catalogue de \
ses fichiers (chemin, rôle, symboles principaux, dépendances). En 60 lignes au plus, en Markdown, \
en {language} : objectif du projet, découpage en modules et rôle de chacun, flux principaux entre \
modules, points d'entrée, outillage. Cite les chemins des fichiers. N'invente rien."""

SELECT_SYSTEM = """Tu prépares la rédaction d'une section de spécification technique. À partir du \
catalogue des fichiers du dépôt, choisis les fichiers dont la fiche détaillée est utile pour \
cette section, {max_selected} au plus, les plus importants d'abord.
Réponds uniquement avec un objet JSON : {{"paths": ["chemin1", "chemin2"]}}"""


def index_prefix(repo: str, zip_path: Path) -> str:
    """Préfixe S3 de l'index, lié au contenu exact du zip."""
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()[:16]
    return f"index/{slugify(repo)}/{digest}"


def fiche_key(prefix: str, path: str) -> str:
    return f"{prefix}/files/{path}.json"


def candidate_files(explorer: RepoExplorer) -> list[tuple[str, int]]:
    files = []
    for file in explorer.iter_files():
        rel = explorer.rel(file)
        size = file.stat().st_size
        if rel.lower().endswith(SKIP_SUFFIXES) or size == 0 or size > MAX_FILE_BYTES:
            continue
        if explorer.is_text(file):
            files.append((rel, size))
    return sorted(files)


def make_batches(files: list[tuple[str, int]]) -> list[list[str]]:
    batches: list[list[str]] = []
    current: list[str] = []
    size = 0
    for path, chars in files:
        if current and (size + chars > BATCH_CHARS or len(current) >= BATCH_FILES):
            batches.append(current)
            current, size = [], 0
        current.append(path)
        size += chars
    if current:
        batches.append(current)
    return batches


def _complete(settings: Settings, model: str, system: str, user: str, max_tokens: int) -> tuple[str, dict]:
    kwargs: dict = {}
    if settings.llm_api_key:
        kwargs["api_key"] = settings.llm_api_key
    if settings.llm_api_base:
        kwargs["api_base"] = settings.llm_api_base
    response = litellm.completion(
        model=model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        max_tokens=max_tokens,
        **kwargs,
    )
    usage = getattr(response, "usage", None)
    counts = {
        "inputTokens": int(getattr(usage, "prompt_tokens", 0) or 0),
        "outputTokens": int(getattr(usage, "completion_tokens", 0) or 0),
    }
    return response.choices[0].message.content or "", counts


def parse_json(text: str) -> dict:
    """Extrait l'objet JSON d'une réponse, même entourée de texte ou d'un bloc de code."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("Réponse sans objet JSON")
    return json.loads(text[start : end + 1])


_LINES_RE = re.compile(r"L?(\d+)(?:\s*[-–]\s*L?(\d+))?")


def _valid_lines(value, total: int) -> str:
    match = _LINES_RE.fullmatch(str(value or "").strip())
    if not match:
        return ""
    first, last = int(match.group(1)), int(match.group(2) or match.group(1))
    if first < 1 or last < first or last > total:
        return ""
    return f"L{first}-L{last}" if last != first else f"L{first}"


def clean_fiche(raw: dict, path: str, total_lines: int) -> dict:
    """Normalise une fiche et retire les références de lignes hors du fichier."""
    symbols = []
    for item in (raw.get("symbols") or [])[:25]:
        if isinstance(item, dict) and item.get("name"):
            symbols.append(
                {
                    "name": str(item["name"])[:120],
                    "kind": str(item.get("kind", ""))[:20],
                    "lines": _valid_lines(item.get("lines"), total_lines),
                    "summary": str(item.get("summary", ""))[:300],
                }
            )
    notes = []
    for item in (raw.get("notes") or [])[:10]:
        if isinstance(item, dict) and item.get("text"):
            notes.append({"text": str(item["text"])[:400], "lines": _valid_lines(item.get("lines"), total_lines)})
    return {
        "path": path,
        "lines": total_lines,
        "role": str(raw.get("role", ""))[:400],
        "symbols": symbols,
        "depends_on": [str(d)[:120] for d in (raw.get("depends_on") or [])[:30]],
        "notes": notes,
    }


def _index_call(settings: Settings, explorer: RepoExplorer, paths: list[str]) -> tuple[dict[str, dict], dict]:
    """Un appel au modèle pour un groupe de fichiers. Renvoie les fiches valides par chemin."""
    blocks = []
    totals: dict[str, int] = {}
    for path in paths:
        text = explorer.resolve(path).read_text(encoding="utf-8", errors="replace").splitlines()
        totals[path] = len(text)
        numbered = "\n".join(f"{n}: {line[:400]}" for n, line in enumerate(text, 1))
        blocks.append(f'<fichier path="{path}">\n{numbered}\n</fichier>')
    system = FICHES_SYSTEM.replace("{language}", settings.language)
    text, usage = _complete(settings, settings.llm_model_index, system, "\n\n".join(blocks), 12000)
    try:
        raw = parse_json(text).get("fiches") or []
    except (ValueError, json.JSONDecodeError):
        raw = []  # réponse coupée ou mal formée : les fichiers seront repris un par un
    fiches = {}
    for item in raw:
        path = str(item.get("path", "")).strip() if isinstance(item, dict) else ""
        if path in totals:
            fiche = clean_fiche(item, path, totals[path])
            if fiche["role"]:
                fiches[path] = fiche
    return fiches, usage


def index_batch(settings: Settings, explorer: RepoExplorer, paths: list[str]) -> tuple[list[dict], dict]:
    """Indexe un lot de fichiers. Les fichiers sans fiche valide sont repris un par un.

    Renvoie seulement les fiches valides : un fichier absent du résultat n'a pas pu être indexé.
    """
    fiches, usage = _index_call(settings, explorer, paths)
    for path in [p for p in paths if p not in fiches]:
        if len(paths) == 1:
            break  # déjà tenté seul
        single, counts = _index_call(settings, explorer, [path])
        fiches.update(single)
        usage = {k: usage[k] + counts[k] for k in usage}
    return [fiches[p] for p in paths if p in fiches], usage


def catalog_entry(fiche: dict) -> dict:
    return {
        "path": fiche["path"],
        "lines": fiche["lines"],
        "role": fiche["role"],
        "symbols": [s["name"] for s in fiche["symbols"][:12]],
        "depends_on": fiche["depends_on"][:12],
    }


def add_used_by(catalog: list[dict]) -> None:
    """Déduit « utilisé par » en rapprochant les dépendances déclarées des chemins du dépôt."""
    by_stem: dict[str, list[str]] = {}
    for entry in catalog:
        path = entry["path"]
        dotted = re.sub(r"\.[^./]+$", "", path).replace("/", ".")
        for key in {path, dotted, dotted.split(".", 1)[-1], dotted.rsplit(".", 1)[-1]}:
            by_stem.setdefault(key, []).append(path)
    used: dict[str, set[str]] = {}
    for entry in catalog:
        for dep in entry["depends_on"]:
            dep = dep.strip().lstrip(".")
            targets = by_stem.get(dep) or by_stem.get(dep.rsplit(".", 1)[-1]) or []
            if len(targets) == 1 and targets[0] != entry["path"]:
                used.setdefault(targets[0], set()).add(entry["path"])
    for entry in catalog:
        entry["used_by"] = sorted(used.get(entry["path"], []))[:15]


def render_catalog(catalog: list[dict], style: str = "full") -> str:
    """`full` : rôle, symboles et « utilisé par ». `compact` : chemin et rôle seulement."""
    lines = []
    for entry in catalog:
        line = f"- {entry['path']} ({entry['lines']} lignes) : {entry['role']}"
        if style == "compact":
            lines.append(line)
            continue
        if entry["symbols"]:
            line += f" Symboles : {', '.join(entry['symbols'])}."
        if entry.get("used_by"):
            line += f" Utilisé par : {', '.join(entry['used_by'][:6])}."
        lines.append(line)
    return "\n".join(lines)


def render_fiche(fiche: dict) -> str:
    lines = [f"### {fiche['path']} ({fiche['lines']} lignes)", fiche["role"]]
    for symbol in fiche["symbols"]:
        ref = f" [{fiche['path']}:{symbol['lines']}]" if symbol["lines"] else ""
        lines.append(f"- {symbol['kind']} `{symbol['name']}`{ref} : {symbol['summary']}")
    for note in fiche["notes"]:
        ref = f" [{fiche['path']}:{note['lines']}]" if note["lines"] else ""
        lines.append(f"- Note{ref} : {note['text']}")
    if fiche["depends_on"]:
        lines.append(f"- Dépend de : {', '.join(fiche['depends_on'])}")
    return "\n".join(lines)


def build_overview(settings: Settings, repo: str, catalog: list[dict]) -> tuple[str, dict]:
    system = OVERVIEW_SYSTEM.replace("{language}", settings.language)
    return _complete(settings, settings.llm_model, system, f"Dépôt : {repo}\n\n{render_catalog(catalog)}", 4000)


def select_paths(settings: Settings, catalog: list[dict], title: str, instructions: str) -> tuple[list[str], dict]:
    if settings.index_max_fiches <= 0:
        return [], {}
    limit = settings.index_max_fiches
    system = SELECT_SYSTEM.format(max_selected=limit)
    user = f"Section : « {title} »\nConsignes : {instructions or '(aucune)'}\n\nCatalogue :\n{render_catalog(catalog)}"
    known = {entry["path"] for entry in catalog}
    text, usage = _complete(settings, settings.llm_model_index, system, user, 1500)
    try:
        paths = [p for p in parse_json(text).get("paths", []) if p in known][:limit]
    except (ValueError, json.JSONDecodeError):
        paths = []
    return paths, usage
