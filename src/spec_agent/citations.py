"""Vérification des citations, des incertitudes et des blocs Mermaid d'une section."""

from __future__ import annotations

import re

from .repo import RepoExplorer

# Format demandé à l'agent : [chemin/fichier.py:L10-L42] ou [chemin/fichier.py:L10]
CITATION_RE = re.compile(r"\[([^\[\]\s:]+):L(\d+)(?:-L?(\d+))?\]")
UNCERTAIN_RE = re.compile(r"^>\s*⚠️", re.MULTILINE)
MERMAID_RE = re.compile(r"```mermaid\s*\n(.*?)```", re.DOTALL)
MERMAID_TYPES = (
    "flowchart", "graph", "sequenceDiagram", "classDiagram", "stateDiagram", "erDiagram",
    "journey", "gantt", "pie", "mindmap", "timeline", "gitGraph", "C4Context", "C4Container",
    "C4Component", "quadrantChart", "requirementDiagram", "sankey-beta", "xychart-beta",
    "block-beta", "architecture-beta",
)


def check_section(markdown: str, explorer: RepoExplorer) -> dict:
    citations = CITATION_RE.findall(markdown)
    invalid: list[str] = []
    cache: dict[str, int | None] = {}
    for path, start, end in citations:
        if path not in cache:
            cache[path] = explorer.line_count(path)
        total = cache[path]
        first, last = int(start), int(end or start)
        label = f"{path}:L{first}" + (f"-L{last}" if end else "")
        if total is None:
            invalid.append(f"{label} (fichier introuvable)")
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
