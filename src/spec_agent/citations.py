"""Vérification des citations, des incertitudes et des blocs Mermaid d'une section."""

from __future__ import annotations

import re

from .repo import RepoExplorer

# Format demandé à l'agent : [chemin/fichier.py:L10-L42] ou [chemin/fichier.py:L10].
# Les variantes courantes des modèles sont acceptées : sans « L » ([f.py:10-42]) et
# plusieurs plages dans une même citation ([f.py:L3-L6, L42-L46]).
_RANGE = r"L?\d+(?:\s*[-–]\s*L?\d+)?"
CITATION_RE = re.compile(rf"\[([^\[\]\s:]+):({_RANGE}(?:\s*,\s*{_RANGE})*)\]")
_RANGE_RE = re.compile(r"L?(\d+)(?:\s*[-–]\s*L?(\d+))?")


def find_citations(markdown: str) -> list[tuple[str, int, int]]:
    """Renvoie (chemin, première ligne, dernière ligne) pour chaque plage citée."""
    found = []
    for path, ranges in CITATION_RE.findall(markdown):
        for start, end in _RANGE_RE.findall(ranges):
            found.append((path, int(start), int(end or start)))
    return found


def repair_paths(markdown: str, explorer: RepoExplorer) -> tuple[str, int]:
    """Complète les chemins abrégés ([app.py:L3] pour src/pkg/app.py).

    Un chemin introuvable est remplacé seulement si un seul fichier du dépôt se termine par
    lui : dans le doute, la citation est laissée telle quelle et signalée invalide.
    """
    all_files: list[str] | None = None
    resolved: dict[str, str | None] = {}
    fixed = 0

    def replace(match: re.Match) -> str:
        nonlocal all_files, fixed
        path = match.group(1)
        if path not in resolved:
            resolved[path] = None
            if explorer.line_count(path) is None:
                if all_files is None:
                    all_files = [explorer.rel(f) for f in explorer.iter_files()]
                suffix = "/" + path.lstrip("./")
                candidates = [f for f in all_files if f.endswith(suffix)]
                if len(candidates) == 1:
                    resolved[path] = candidates[0]
        target = resolved[path]
        if target is None:
            return match.group(0)
        fixed += 1
        return f"[{target}:{match.group(2)}]"

    return CITATION_RE.sub(replace, markdown), fixed


UNCERTAIN_RE = re.compile(r"^>\s*⚠️", re.MULTILINE)
MERMAID_RE = re.compile(r"```mermaid\s*\n(.*?)```", re.DOTALL)
MERMAID_TYPES = (
    "flowchart", "graph", "sequenceDiagram", "classDiagram", "stateDiagram", "erDiagram",
    "journey", "gantt", "pie", "mindmap", "timeline", "gitGraph", "C4Context", "C4Container",
    "C4Component", "quadrantChart", "requirementDiagram", "sankey-beta", "xychart-beta",
    "block-beta", "architecture-beta",
)


def check_section(markdown: str, explorer: RepoExplorer) -> dict:
    citations = find_citations(markdown)
    invalid: list[str] = []
    cache: dict[str, int | None] = {}
    for path, first, last in citations:
        if path not in cache:
            cache[path] = explorer.line_count(path)
        total = cache[path]
        label = f"{path}:L{first}" + (f"-L{last}" if last != first else "")
        if total is None:
            invalid.append(f"{label} (fichier introuvable)")
        elif total == 0 and first == last == 1:
            continue  # fichier vide (ex. py.typed) : le citer en L1 est acceptable
        elif first < 1 or last < first or last > total:
            invalid.append(f"{label} (le fichier a {total} lignes)")

    mermaid_issues: list[str] = []
    blocks = MERMAID_RE.findall(markdown)
    for block in blocks:
        first_line = next((l.strip() for l in block.splitlines() if l.strip() and not l.strip().startswith("%%")), "")
        if not first_line.startswith(MERMAID_TYPES):
            mermaid_issues.append(f"type de diagramme non reconnu : {first_line[:60]!r}")
    if markdown.count("```") % 2:
        mermaid_issues.append("bloc de code non fermé")

    return {
        "citations": len(citations),
        "cited_files": sorted({c[0] for c in citations}),
        "invalid_citations": invalid,
        "uncertainties": len(UNCERTAIN_RE.findall(markdown)),
        "mermaid_blocks": len(blocks),
        "mermaid_issues": mermaid_issues,
    }
