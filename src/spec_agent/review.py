"""Relecture automatique : vérifier ce qui a été écrit, puis corriger seulement ce qui cloche.

Trois contrôles, puis une correction ciblée par section :

- `verify_citations` : chaque citation est confrontée aux lignes citées par un modèle bon
  marché (l'extrait montre-t-il ce que la phrase affirme ?). Quand la bonne plage de lignes
  est visible juste à côté, elle est proposée et `fix_line_ranges` la reporte sans agent ;
- `find_contradictions` : un appel lit toutes les sections et relève ce qui se contredit
  (un décompte et sa liste, un nom, une valeur) ;
- `mermaid_errors` : les diagrammes passent par le vrai analyseur Mermaid ;
- `correct_section` : pour les défauts restants (citation non étayée, contradiction, diagramme
  en erreur), l'agent de rédaction relit le code et renvoie des remplacements. Le reste de la
  section n'est pas réécrit.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import agent as agent_mod
from .citations import CITATION_RE, MERMAID_RE, find_citations
from .config import Settings
from .index import _complete, add_usage, parse_json
from .repo import RepoExplorer

VERIFY_BATCH = 8
VERIFY_WORKERS = 6
EXCERPT_LINES = 80
# Lignes montrées autour de la plage citée, pour repérer une citation décalée de quelques lignes.
EXCERPT_MARGIN = 12
MAX_IMPRECISE_ISSUES = 10
MAX_FIXED_SPAN = 80
MAX_ISSUES = 24

VERIFY_SYSTEM = """Tu vérifies les citations d'une spécification technique. Pour chaque item, on te \
donne une phrase de la spec, la citation visée et l'extrait de code cité (lignes numérotées). \
Dis si l'extrait étaye ce que la phrase affirme à propos de cette citation.

- "oui" : l'extrait montre bien ce qui est affirmé ;
- "partiel" : bon endroit, mais les lignes sont décalées ou l'affirmation dépasse ce que montre l'extrait ;
- "non" : l'extrait ne montre pas cela, ou il contredit la phrase.

L'extrait montre aussi quelques lignes avant et après la plage citée. Si le verdict n'est pas "oui" \
et que la plage qui étaye exactement la phrase est visible dans l'extrait, donne-la dans "lignes" \
(par exemple "L12-L20") ; sinon laisse "lignes" vide.

Réponds uniquement avec un objet JSON : {"items": [{"id": 0, "verdict": "oui|partiel|non", \
"raison": "15 mots au plus, vide si oui", "lignes": ""}]}. Un objet par item, dans l'ordre."""

COHERENCE_SYSTEM = """Tu relis une spécification technique découpée en sections, écrites séparément. \
Relève ce qui se contredit, entre deux sections ou à l'intérieur d'une seule : un décompte qui ne \
correspond pas à la liste qui le suit, un même élément nommé ou chiffré différemment, deux \
affirmations incompatibles, un renvoi vers un passage qui n'existe pas. Ne relève ni le style, ni \
les redites, ni ce qui manque.

Réponds uniquement avec un objet JSON : {"problemes": [{"sections": ["identifiant"], \
"probleme": "ce qui se contredit, 30 mots au plus", "extraits": ["un passage exact de la spec, 15 mots au plus"]}]}. \
10 problèmes au plus, les plus nets d'abord. Liste vide s'il n'y en a pas."""

CORRECT_PROMPT = """Tu as rédigé la section « {title} » ci-dessous. Une relecture a relevé les défauts \
numérotés qui suivent. Pour chacun, relis le code concerné avec read_files (regroupe tes lectures), \
puis corrige le passage : rectifie l'affirmation, ajuste la plage de lignes citée, ou, si le code ne \
permet pas de trancher, remplace l'affirmation par une ligne `> ⚠️ **Incertain** : …`. Ne touche à \
rien d'autre.

<section>
{markdown}
</section>

<defauts>
{issues}
</defauts>

Réponds uniquement avec un objet JSON :
{{"edits": [{{"old": "passage copié à l'identique depuis la section (une ligne ou une phrase)", \
"new": "son remplacement"}}], "non_resolus": ["numéro et raison, pour les défauts laissés tels quels"]}}
`old` doit apparaître une seule fois dans la section. Si un défaut n'en est pas un après \
vérification, ne produis pas d'edit pour lui."""


# -- citations ----------------------------------------------------------------


def citation_claims(markdown: str) -> list[dict]:
    """Une entrée par plage citée : la ligne de la spec qui la porte et la plage visée."""
    claims = []
    seen = set()
    for line in markdown.splitlines():
        for match in CITATION_RE.finditer(line):
            ranges = find_citations(match.group(0))
            for path, first, last in ranges:
                key = (line, path, first, last)
                if key not in seen:
                    seen.add(key)
                    label = f"{path}:L{first}" + (f"-L{last}" if last != first else "")
                    claims.append(
                        {
                            "line": line.strip()[:700],
                            "path": path,
                            "first": first,
                            "last": last,
                            "label": label,
                            # Texte exact de la citation, quand elle ne porte qu'une plage :
                            # c'est ce qui permet de la réécrire sans ambiguïté.
                            "raw": match.group(0) if len(ranges) == 1 else "",
                        }
                    )
    return claims


def excerpt_window(total: int, first: int, last: int) -> tuple[int, int]:
    return max(1, first - EXCERPT_MARGIN), min(total, min(last, first + EXCERPT_LINES) + EXCERPT_MARGIN)


def excerpt(explorer: RepoExplorer, path: str, first: int, last: int) -> str | None:
    total = explorer.line_count(path)
    if not total or first < 1 or last < first or last > total:
        return None
    lines = explorer.resolve(path).read_text(encoding="utf-8", errors="replace").splitlines()
    start, end = excerpt_window(len(lines), first, last)
    return "\n".join(f"{n}: {lines[n - 1][:200]}" for n in range(start, end + 1))


_SUGGESTED = re.compile(r"L?(\d+)(?:\s*[-–]\s*L?(\d+))?")


def suggested_range(value, claim: dict, total: int) -> tuple[int, int] | None:
    """Plage proposée par le vérificateur, gardée seulement si elle était visible dans l'extrait."""
    match = _SUGGESTED.fullmatch(str(value or "").strip())
    if not match:
        return None
    first, last = int(match.group(1)), int(match.group(2) or match.group(1))
    start, end = excerpt_window(total, claim["first"], claim["last"])
    if first < start or last > end or last < first or last - first > MAX_FIXED_SPAN:
        return None
    if (first, last) == (claim["first"], claim["last"]):
        return None
    return first, last


def _verify_batch(settings: Settings, batch: list[dict]) -> tuple[list[dict], dict]:
    parts = [
        f"### Item {i}\nPhrase : {c['line']}\nCitation : [{c['label']}]\nExtrait :\n```\n{c['excerpt']}\n```"
        for i, c in enumerate(batch)
    ]
    text, usage = _complete(settings, settings.llm_model_review, VERIFY_SYSTEM, "\n\n".join(parts), 4000)
    verdicts: dict[int, dict] = {}
    try:
        for item in parse_json(text).get("items") or []:
            if isinstance(item, dict) and str(item.get("verdict", "")).lower() in ("oui", "partiel", "non"):
                verdicts[int(item.get("id", -1))] = item
    except (ValueError, TypeError, json.JSONDecodeError):
        verdicts = {}
    results = []
    for i, claim in enumerate(batch):
        item = verdicts.get(i)
        verdict = str(item["verdict"]).lower() if item else "inconnu"
        better = None
        if item and verdict != "oui" and claim["raw"]:
            better = suggested_range(item.get("lignes"), claim, claim["total"])
        results.append(
            {
                "label": claim["label"],
                "line": claim["line"],
                "path": claim["path"],
                "raw": claim["raw"],
                # Sans réponse exploitable, la citation n'est ni validée ni mise en cause.
                "verdict": verdict,
                "reason": str(item.get("raison", ""))[:200] if item else "",
                "better": better,
            }
        )
    return results, usage


def verify_citations(settings: Settings, explorer: RepoExplorer, markdown: str) -> tuple[list[dict], dict]:
    """Confronte chaque citation valide aux lignes citées. Renvoie un verdict par citation."""
    claims = []
    for claim in citation_claims(markdown):
        text = excerpt(explorer, claim["path"], claim["first"], claim["last"])
        if text is not None:  # les citations invalides sont déjà signalées par check_section
            claims.append({**claim, "excerpt": text, "total": explorer.line_count(claim["path"]) or 0})
    batches = [claims[i : i + VERIFY_BATCH] for i in range(0, len(claims), VERIFY_BATCH)]
    usage = {"inputTokens": 0, "outputTokens": 0}
    results: list[dict] = []
    if batches:
        with ThreadPoolExecutor(max_workers=VERIFY_WORKERS) as pool:
            for batch_results, counts in pool.map(lambda b: _verify_batch(settings, b), batches):
                results += batch_results
                add_usage(usage, counts)
    return results, usage


def fix_line_ranges(markdown: str, verdicts: list[dict]) -> tuple[str, int]:
    """Reporte les plages de lignes proposées par le vérificateur. Renvoie le texte et le nombre de reports.

    Une citation n'est réécrite que dans la ligne où elle a été jugée, et seulement si cette
    ligne est unique dans la section : la même citation peut être juste ailleurs.
    """
    lines = markdown.splitlines()
    fixed = 0
    for verdict in verdicts:
        if not verdict.get("better") or not verdict.get("raw"):
            continue
        first, last = verdict["better"]
        span = f"L{first}" + (f"-L{last}" if last != first else "")
        hits = [i for i, line in enumerate(lines) if line.strip()[:700] == verdict["line"] and verdict["raw"] in line]
        if len(hits) != 1 or lines[hits[0]].count(verdict["raw"]) != 1:
            continue
        lines[hits[0]] = lines[hits[0]].replace(verdict["raw"], f"[{verdict['path']}:{span}]")
        verdict["fixed"] = True
        fixed += 1
    return "\n".join(lines) + ("\n" if markdown.endswith("\n") else ""), fixed


# -- cohérence ------------------------------------------------------------------


def find_contradictions(settings: Settings, sections: list[dict]) -> tuple[list[dict], dict]:
    """`sections` : liste de {"id", "title", "markdown"}. Renvoie les contradictions relevées."""
    body = "\n\n".join(
        f'<section id="{s["id"]}" titre="{s["title"]}">\n{s["markdown"]}\n</section>' for s in sections
    )
    text, usage = _complete(settings, settings.llm_model, COHERENCE_SYSTEM, body, 8000)
    known = {s["id"] for s in sections}
    problems = []
    try:
        raw = parse_json(text).get("problemes") or []
    except (ValueError, json.JSONDecodeError):
        raw = []
    for item in raw[:12]:
        if not isinstance(item, dict) or not item.get("probleme"):
            continue
        ids = [sid for sid in item.get("sections") or [] if sid in known]
        if ids:
            problems.append(
                {
                    "sections": ids,
                    "problem": str(item["probleme"])[:400],
                    "quotes": [str(q)[:300] for q in (item.get("extraits") or [])[:3]],
                }
            )
    return problems, usage


# -- diagrammes -------------------------------------------------------------------


def mermaid_script() -> Path | None:
    script = Path(os.environ.get("MERMAID_CHECK", "/opt/mermaid-check/check.mjs"))
    return script if script.is_file() and shutil.which("node") else None


def mermaid_errors(markdown: str) -> list[str] | None:
    """Erreurs de syntaxe des diagrammes, par le vrai analyseur Mermaid. None s'il est absent."""
    blocks = MERMAID_RE.findall(markdown)
    script = mermaid_script()
    if script is None:
        return None
    if not blocks:
        return []
    try:
        done = subprocess.run(
            ["node", str(script)], input=json.dumps(blocks), capture_output=True, text=True, timeout=120, check=True
        )
        results = json.loads(done.stdout.strip().splitlines()[-1])
    except (subprocess.SubprocessError, OSError, ValueError, IndexError):
        return None
    errors = []
    for number, error in enumerate(results, 1):
        if error:
            errors.append(f"diagramme {number} : {' '.join(str(error).split())[:300]}")
    return errors


# -- correction -------------------------------------------------------------------


def section_issues(
    verdicts: list[dict],
    contradictions: list[dict],
    section_id: str,
    invalid: list[str],
    diagrams: list[str],
    include_imprecise: bool = False,
) -> list[str]:
    """Liste des défauts à remettre au correcteur, les plus graves d'abord.

    Par défaut, les citations seulement imprécises n'y figurent pas : soit leur plage a été
    reportée par `fix_line_ranges`, soit elles restent comptées dans le rapport. Avec
    `include_imprecise`, l'agent les reprend aussi (plus précis, nettement plus cher).
    """
    issues = [f"Citation invalide : [{label}]. Retrouve le bon fichier et les bonnes lignes." for label in invalid]
    issues += [f"Diagramme Mermaid en erreur de syntaxe, {error}" for error in diagrams]
    for verdict in verdicts:
        if verdict["verdict"] == "non" and not verdict.get("fixed"):
            issues.append(
                f"La citation [{verdict['label']}] n'étaye pas la phrase « {verdict['line'][:300]} » : {verdict['reason']}"
            )
    for problem in contradictions:
        if section_id in problem["sections"]:
            quotes = " / ".join(f"« {q} »" for q in problem["quotes"])
            others = [sid for sid in problem["sections"] if sid != section_id]
            where = f" (avec la section {', '.join(others)})" if others else ""
            issues.append(f"Contradiction{where} : {problem['problem']} {quotes}".strip())
    if include_imprecise:
        imprecise = [v for v in verdicts if v["verdict"] == "partiel" and not v.get("fixed")]
        issues += [
            f"La citation [{v['label']}] est imprécise pour la phrase « {v['line'][:300]} » : {v['reason']}"
            for v in imprecise[:MAX_IMPRECISE_ISSUES]
        ]
    return issues[:MAX_ISSUES]


def apply_edits(markdown: str, edits: list) -> tuple[str, int, int]:
    """Applique les remplacements dont le passage d'origine est présent une seule fois."""
    applied = rejected = 0
    for edit in edits:
        old = str(edit.get("old", "")) if isinstance(edit, dict) else ""
        new = str(edit.get("new", "")) if isinstance(edit, dict) else ""
        if old.strip() and old != new and markdown.count(old) == 1:
            markdown = markdown.replace(old, new)
            applied += 1
        elif old.strip() and old != new and markdown.count(old.strip()) == 1:
            markdown = markdown.replace(old.strip(), new.strip())
            applied += 1
        else:
            rejected += 1
    return markdown, applied, rejected


def correct_section(
    settings: Settings, explorer: RepoExplorer, common: dict, title: str, markdown: str, issues: list[str]
) -> dict:
    """Fait corriger une section par l'agent. Renvoie le texte corrigé et le détail de l'opération."""
    agent = agent_mod.make_agent(settings, explorer, **common)
    prompt = CORRECT_PROMPT.format(
        title=title, markdown=markdown, issues="\n".join(f"{n}. {issue}" for n, issue in enumerate(issues, 1))
    )
    text, _ = agent_mod.run_with_continuation(agent, prompt)
    usage, tool_calls = agent_mod.agent_usage(agent)
    try:
        data = parse_json(text)
    except (ValueError, json.JSONDecodeError):
        data = {}
    edits = data.get("edits") if isinstance(data.get("edits"), list) else []
    corrected, applied, rejected = apply_edits(markdown, edits)
    # Un remplacement ne doit jamais casser un bloc de code : dans ce cas on garde l'original.
    if corrected.count("```") % 2 and not markdown.count("```") % 2:
        corrected, applied, rejected = markdown, 0, len(edits)
    return {
        "markdown": corrected,
        "edits_applied": applied,
        "edits_rejected": rejected,
        "unresolved": [str(item)[:300] for item in (data.get("non_resolus") or [])[:MAX_ISSUES]],
        "usage": usage,
        "tool_calls": tool_calls,
    }


def strip_uncertain_duplicates(markdown: str) -> str:
    """Retire les lignes d'incertitude strictement répétées à la suite par une correction."""
    return re.sub(r"(^> ⚠️[^\n]*\n)(?:\1)+", r"\1", markdown, flags=re.MULTILINE)
