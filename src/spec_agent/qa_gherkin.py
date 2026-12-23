"""Gherkin : analyse, contrôle et remise en forme des scénarios.

L'analyse passe par l'analyseur officiel de Cucumber (`gherkin-official`), le même langage que
celui qu'attend Xray à l'import : un scénario accepté ici l'est là-bas. Chaque scénario est
réécrit sous une forme canonique (indentation, tableaux alignés), ce qui rend les comparaisons
et les modifications à la main prévisibles.

Ce fichier existe à l'identique dans le worker (`spec_agent/qa_gherkin.py`) et dans l'API
(`spec_api/domain/gherkin.py`), qui ne partagent pas de code : `tests/test_api_contract.py`
vérifie qu'ils ne divergent pas.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from gherkin.errors import CompositeParserException, ParserError
from gherkin.parser import Parser

MAX_SCENARIO_CHARS = 8000
_SPACE = re.compile(r"\s+")


class GherkinError(ValueError):
    """Gherkin refusé : le message est écrit pour l'utilisateur (et pour le modèle qui corrige)."""


@dataclass
class ParsedScenario:
    name: str
    keyword: str
    tags: list[str]
    # Texte canonique du scénario, étiquettes comprises.
    gherkin: str
    steps: int
    outline: bool
    problems: list[str] = field(default_factory=list)


@dataclass
class ParsedFeature:
    name: str
    description: str
    tags: list[str]
    # Étapes communes (`Background`), en texte canonique ; vide s'il n'y en a pas.
    background: str
    scenarios: list[ParsedScenario]


def _errors(exc: Exception) -> str:
    errors = exc.errors if isinstance(exc, CompositeParserException) else [exc]
    messages = []
    for error in errors[:3]:
        location = getattr(error, "location", None) or {}
        text = str(error)
        text = re.sub(r"^\(\d+:\d+\):\s*", "", text)
        unexpected = re.search(r"got '(.*)'$", text, re.DOTALL)
        if unexpected:
            # Le message de l'analyseur énumère sa grammaire : on dit plutôt ce qui gêne.
            text = (
                f"« {unexpected.group(1).strip()[:80]} » n'est pas attendu ici (une étape commence par "
                "Given, When, Then, And ou But)"
            )
        line = location.get("line")
        messages.append(f"ligne {line} : {text}" if line else text)
    return " ; ".join(messages)


def _cell(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "\\n")


def _table(rows: list[dict[str, Any]], indent: str) -> list[str]:
    cells = [[_cell(cell["value"]) for cell in row["cells"]] for row in rows]
    if not cells:
        return []
    widths = [
        max(len(row[i]) for row in cells if i < len(row)) for i in range(max(len(row) for row in cells))
    ]
    return [
        indent + "| " + " | ".join(value.ljust(widths[i]) for i, value in enumerate(row)) + " |"
        for row in cells
    ]


def _steps(steps: list[dict[str, Any]], indent: str) -> list[str]:
    lines: list[str] = []
    for step in steps:
        lines.append(f"{indent}{step['keyword'].strip()} {step['text'].strip()}")
        if "dataTable" in step:
            lines += _table(step["dataTable"]["rows"], indent + "  ")
        if "docString" in step:
            doc = step["docString"]
            delimiter = doc.get("delimiter") or '"""'
            lines.append(f"{indent}  {delimiter}{doc.get('mediaType') or ''}")
            lines += [f"{indent}  {line}" if line else "" for line in doc.get("content", "").split("\n")]
            lines.append(f"{indent}  {delimiter}")
    return lines


def _description(text: str, indent: str) -> list[str]:
    lines = [line.strip() for line in (text or "").splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return [f"{indent}{line}" if line else "" for line in lines]


def _tag_names(tags: list[dict[str, Any]]) -> list[str]:
    seen: list[str] = []
    for tag in tags:
        if tag["name"] not in seen:
            seen.append(tag["name"])
    return seen


def render_scenario(scenario: dict[str, Any], tags: list[str] | None = None) -> str:
    """Texte canonique d'un scénario de l'arbre Gherkin, sans indentation de tête."""
    names = _tag_names(scenario.get("tags") or []) if tags is None else tags
    lines: list[str] = []
    if names:
        lines.append(" ".join(names))
    lines.append(f"{scenario['keyword'].strip()}: {_SPACE.sub(' ', scenario['name']).strip()}")
    lines += _description(scenario.get("description", ""), "  ")
    lines += _steps(scenario.get("steps") or [], "  ")
    for examples in scenario.get("examples") or []:
        lines.append("")
        example_tags = _tag_names(examples.get("tags") or [])
        if example_tags:
            lines.append("  " + " ".join(example_tags))
        title = _SPACE.sub(" ", examples.get("name") or "").strip()
        lines.append(f"  {examples['keyword'].strip()}:{' ' + title if title else ''}")
        rows = ([examples["tableHeader"]] if examples.get("tableHeader") else []) + (
            examples.get("tableBody") or []
        )
        lines += _table(rows, "    ")
    return "\n".join(lines)


def scenario_problems(scenario: dict[str, Any]) -> list[str]:
    """Ce que la grammaire accepte mais qui ne fait pas un cas de test exploitable."""
    problems = []
    name = scenario["name"].strip()
    steps = scenario.get("steps") or []
    kinds = {step.get("keywordType") for step in steps}
    if not name:
        problems.append("le scénario n'a pas de titre")
    if not steps:
        problems.append("le scénario n'a aucune étape")
    else:
        if "Action" not in kinds:
            problems.append("il manque une étape When (l'action testée)")
        if "Outcome" not in kinds:
            problems.append("il manque une étape Then (le résultat attendu)")
    outline = "outline" in scenario["keyword"].lower() or "template" in scenario["keyword"].lower()
    examples = scenario.get("examples") or []
    if outline and not any(example.get("tableBody") for example in examples):
        problems.append("un Scenario Outline demande un tableau Examples avec au moins une ligne de valeurs")
    if examples and not outline:
        problems.append("un tableau Examples demande le mot-clé Scenario Outline")
    for example in examples:
        header = example.get("tableHeader")
        width = len(header["cells"]) if header else 0
        if any(len(row["cells"]) != width for row in example.get("tableBody") or []):
            problems.append("les lignes du tableau Examples n'ont pas toutes le même nombre de colonnes")
    return problems


def _scenario(node: dict[str, Any]) -> ParsedScenario:
    return ParsedScenario(
        name=_SPACE.sub(" ", node["name"]).strip(),
        keyword=node["keyword"].strip(),
        tags=_tag_names(node.get("tags") or []),
        gherkin=render_scenario(node),
        steps=len(node.get("steps") or []),
        outline=bool(node.get("examples")),
        problems=scenario_problems(node),
    )


def parse_feature(text: str) -> ParsedFeature:
    """Analyse un fichier `.feature` entier. Lève `GherkinError` si la grammaire est violée."""
    cleaned = strip_fences(text)
    try:
        document = Parser().parse(cleaned)
    except (CompositeParserException, ParserError) as exc:
        raise GherkinError(f"Gherkin invalide ({_errors(exc)}).") from exc
    feature = document.get("feature")
    if not feature:
        raise GherkinError("Gherkin invalide : aucun bloc Feature.")
    background = ""
    scenarios: list[ParsedScenario] = []

    def walk(children: list[dict[str, Any]]) -> None:
        nonlocal background
        for child in children:
            if "background" in child and not background:
                background = "\n".join(_steps(child["background"].get("steps") or [], ""))
            elif "scenario" in child:
                scenarios.append(_scenario(child["scenario"]))
            elif "rule" in child:
                walk(child["rule"].get("children") or [])

    walk(feature.get("children") or [])
    return ParsedFeature(
        name=_SPACE.sub(" ", feature["name"]).strip(),
        description="\n".join(_description(feature.get("description", ""), "")),
        tags=_tag_names(feature.get("tags") or []),
        background=background,
        scenarios=scenarios,
    )


def strip_fences(text: str) -> str:
    """Retire le bloc de code Markdown dont un modèle entoure parfois sa réponse."""
    stripped = text.strip()
    match = re.search(r"```(?:gherkin|feature|cucumber)?[ \t]*\n(.*?)```", stripped, re.DOTALL)
    if match and "Feature:" in match.group(1):
        return match.group(1).strip() + "\n"
    stripped = re.sub(r"^```[a-zA-Z]*[ \t]*\n", "", stripped)
    stripped = re.sub(r"\n```\s*$", "", stripped)
    return stripped + "\n"


def parse_scenario(text: str) -> ParsedScenario:
    """Analyse un scénario seul (étiquettes, `Scenario:` ou `Scenario Outline:`, étapes, exemples).

    Sert aux modifications faites à la main. Lève `GherkinError` avec la raison du refus.
    """
    body = text.replace("\r\n", "\n").strip()
    if not body:
        raise GherkinError("Le scénario est vide.")
    if len(body) > MAX_SCENARIO_CHARS:
        raise GherkinError(f"Scénario trop long (plus de {MAX_SCENARIO_CHARS} caractères).")
    if re.search(
        r"^\s*(Feature|Fonctionnalité|Background|Contexte|Rule|Règle)\s*:", body, re.MULTILINE | re.IGNORECASE
    ):
        raise GherkinError("Saisissez un seul scénario, sans bloc Feature, Background ni Rule.")
    try:
        document = Parser().parse("Feature: _\n\n" + body + "\n")
    except (CompositeParserException, ParserError) as exc:
        message = re.sub(r"ligne (\d+)", lambda m: f"ligne {max(1, int(m.group(1)) - 2)}", _errors(exc))
        raise GherkinError(f"Gherkin invalide ({message}).") from exc
    children = [
        child["scenario"] for child in document["feature"].get("children") or [] if "scenario" in child
    ]
    if len(children) != 1:
        raise GherkinError(
            "Saisissez exactement un scénario, qui commence par « Scenario: » ou « Scenario Outline: »."
        )
    parsed = _scenario(children[0])
    if parsed.problems:
        raise GherkinError("Scénario incomplet : " + " ; ".join(parsed.problems) + ".")
    return parsed


def feature_file(name: str, description: str, tags: list[str], background: str, scenarios: list[str]) -> str:
    """Assemble un fichier `.feature` à partir de scénarios en texte canonique."""
    lines: list[str] = []
    if tags:
        lines.append(" ".join(tags))
    lines.append(f"Feature: {_SPACE.sub(' ', name).strip()}")
    lines += [f"  {line}" if line else "" for line in description.splitlines()]
    if background.strip():
        lines += ["", "  Background:"] + [f"    {line}" for line in background.splitlines()]
    for scenario in scenarios:
        lines.append("")
        lines += [f"  {line}" if line else "" for line in scenario.splitlines()]
    return "\n".join(lines) + "\n"
