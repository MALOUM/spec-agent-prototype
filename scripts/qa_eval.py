"""Agent QA : mesure l'extraction des exigences contre un jeu de référence.

Un jeu de référence est un dossier de cas. Chaque cas a sa spécification et la liste des
exigences qu'un relecteur y a relevées (voir `eval/qa/README.md`) :

    eval/qa/<cas>/spec.md          (ou .docx, .pdf, .txt, .html, .pptx)
    eval/qa/<cas>/attendu.json     {"exigences": [{"enonce": "…", "extrait": "…"}]}

Deux usages :

    # rejoue chaque cas sur une pile démarrée, puis compare
    python scripts/qa_eval.py run eval/qa http://localhost:8080 admin@example.com '<mot de passe>'
    # compare des exigences déjà extraites (réponse de GET /qa/campaigns/<id>/requirements)
    python scripts/qa_eval.py score eval/qa/exemple/attendu.json exigences.json

Deux mesures par cas : le **rappel** (part des exigences attendues que l'agent a relevées) et la
**précision** (part des exigences relevées qui figurent dans la référence). Une exigence relevée
correspond à une exigence attendue si leurs extraits cités se recouvrent, ou si leurs énoncés
partagent la moitié de leurs mots. La comparaison se fait sur les mots : elle sert à comparer
deux réglages sur les mêmes documents, pas à juger une exigence. Les listes « manquées » et « en
plus » sont à relire : une exigence « en plus » peut être juste et absente de la référence.

Le mode `score` ne dépend de rien ; le mode `run` de httpx.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from pathlib import Path

SPEC_EXTENSIONS = (".md", ".markdown", ".txt", ".docx", ".pdf", ".pptx", ".html", ".htm")
# Deux énoncés désignent la même exigence s'ils partagent cette part de leurs mots (indice de Jaccard).
STATEMENT_MATCH = 0.5
# Deux extraits portent sur le même passage si cette part des mots du plus court est dans l'autre.
QUOTE_MATCH = 0.6
_STOPWORDS = frozenset(
    """a au aux avec ce ces dans de des du elle en et il ils la le les leur lui mais ne nos notre nous on ou
    par pas pour qu que qui sa se ses son sur un une vos votre vous c d j l à m n s t y est sont être the of
    and to in is are for on with as by an be or that this it from at not""".split()
)


def words(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(char for char in plain if not unicodedata.combining(char))
    return [word for word in re.findall(r"[a-z0-9_]+", plain) if word not in _STOPWORDS]


def _statement_score(a: str, b: str) -> float:
    first, second = set(words(a)), set(words(b))
    union = len(first | second)
    return len(first & second) / union if union else 0.0


def _quote_score(a: str, b: str) -> float:
    first, second = set(words(a)), set(words(b))
    shorter = min(len(first), len(second))
    # Un extrait de deux ou trois mots se retrouve partout : il ne prouve rien.
    return len(first & second) / shorter if shorter >= 4 else 0.0


def _quotes(found: dict) -> list[str]:
    sources = found.get("sources") or ([found["source"]] if isinstance(found.get("source"), dict) else [])
    return [str(source.get("quote") or "") for source in sources if isinstance(source, dict)]


def match(expected: dict, found: dict) -> float:
    """Note de correspondance entre une exigence attendue et une exigence relevée (0 : aucune)."""
    by_quote = max((_quote_score(str(expected.get("extrait") or ""), quote) for quote in _quotes(found)), default=0.0)
    by_statement = _statement_score(str(expected.get("enonce") or ""), str(found.get("statement") or ""))
    return max(by_quote if by_quote >= QUOTE_MATCH else 0.0, by_statement if by_statement >= STATEMENT_MATCH else 0.0)


def score(expected: list[dict], found: list[dict]) -> dict:
    """Compare les exigences relevées à la référence. Chaque exigence ne sert qu'à une correspondance :
    les meilleures d'abord."""
    pairs = sorted(
        ((note, e, f) for e, wanted in enumerate(expected) for f, got in enumerate(found) if (note := match(wanted, got)) > 0),
        key=lambda pair: (-pair[0], pair[1], pair[2]),
    )
    by_expected: dict[int, int] = {}
    used: set[int] = set()
    for _, e, f in pairs:
        if e not in by_expected and f not in used:
            by_expected[e] = f
            used.add(f)
    matched = len(by_expected)
    recall = matched / len(expected) if expected else 1.0
    precision = matched / len(found) if found else (1.0 if not expected else 0.0)
    return {
        "expected": len(expected),
        "found": len(found),
        "matched": matched,
        "recall": round(recall, 3),
        "precision": round(precision, 3),
        "f1": round(2 * recall * precision / (recall + precision), 3) if recall + precision else 0.0,
        "missed": [expected[e].get("enonce", "") for e in range(len(expected)) if e not in by_expected],
        "extra": [
            {"id": got.get("id", ""), "statement": got.get("statement", "")} for f, got in enumerate(found) if f not in used
        ],
    }


def load_expected(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("exigences") if isinstance(data, dict) else data
    if not isinstance(items, list) or not all(isinstance(item, dict) and str(item.get("enonce") or "").strip() for item in items):
        sys.exit(f"{path} : attendu {{\"exigences\": [{{\"enonce\": \"…\", \"extrait\": \"…\"}}]}}")
    return items


def cases(folder: Path) -> list[tuple[str, Path, Path]]:
    """(nom, spécification, référence) de chaque cas du dossier."""
    found = []
    for directory in sorted(p for p in folder.iterdir() if p.is_dir()):
        reference = directory / "attendu.json"
        specs = sorted(p for p in directory.iterdir() if p.is_file() and p.stem == "spec" and p.suffix.lower() in SPEC_EXTENSIONS)
        if reference.is_file() and specs:
            found.append((directory.name, specs[0], reference))
    return found


def report(name: str, result: dict, details: str = "") -> None:
    print(
        f"{name} : rappel {result['recall']:.0%} ({result['matched']}/{result['expected']}), "
        f"précision {result['precision']:.0%} ({result['matched']}/{result['found']})" + (f" · {details}" if details else "")
    )
    for statement in result["missed"]:
        print(f"  manquée : {statement}")
    for item in result["extra"]:
        print(f"  en plus : {item['id']} {item['statement']}".rstrip())


def run(folder: Path, base: str, email: str, password: str, keep: bool) -> dict[str, dict]:
    """Extrait les exigences de chaque cas par l'API d'une pile démarrée, puis les compare à la référence."""
    import httpx

    selected = cases(folder)
    if not selected:
        sys.exit(f"{folder} : aucun cas (un dossier par cas, avec spec.<ext> et attendu.json)")
    results: dict[str, dict] = {}
    with httpx.Client(base_url=base.rstrip("/"), timeout=120, headers={"Origin": base.rstrip("/")}) as http:

        def call(method: str, path: str, expected: int = 200, **kwargs):
            response = http.request(method, f"/api/v1{path}", **kwargs)
            if response.status_code != expected:
                sys.exit(f"ÉCHEC {method} {path} : {response.status_code} {response.text[:400]}")
            return response

        session = call("POST", "/auth/login", json={"email": email, "password": password}).json()
        http.headers["X-CSRF-Token"] = session["csrf_token"]
        for name, spec, reference in selected:
            upload = call("PUT", "/qa/uploads/document", 201, params={"filename": spec.name}, content=spec.read_bytes()).json()
            campaign = call("POST", "/qa/campaigns", 201, json={"name": f"Évaluation {name}", "spec": upload, "context": []}).json()
            deadline = time.monotonic() + 3600
            while True:
                detail = call("GET", f"/qa/campaigns/{campaign['id']}").json()
                if detail["status"] not in ("queued", "running"):
                    break
                if time.monotonic() > deadline:
                    sys.exit(f"ÉCHEC : {name}, extraction pas terminée en une heure")
                time.sleep(3)
            if detail["status"] != "completed":
                sys.exit(f"ÉCHEC : {name}, extraction {detail['status']} : {detail.get('error')}")
            requirements = call("GET", f"/qa/campaigns/{campaign['id']}/requirements").json()
            result = score(load_expected(reference), requirements)
            summary = detail.get("summary") or {}
            result["summary"] = {key: summary.get(key) for key in ("extraction_mode", "extraction_groups", "recovered", "merged", "passages")}
            results[name] = result
            report(name, result, " ".join(f"{key}={value}" for key, value in result["summary"].items() if value not in (None, "")))
            if not keep:
                call("DELETE", f"/qa/campaigns/{campaign['id']}", 204)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mesure l'extraction des exigences de l'Agent QA contre un jeu de référence.")
    commands = parser.add_subparsers(dest="command", required=True)
    replay = commands.add_parser("run", help="rejoue chaque cas sur une pile démarrée")
    replay.add_argument("folder", type=Path)
    replay.add_argument("base")
    replay.add_argument("email")
    replay.add_argument("password")
    replay.add_argument("--keep", action="store_true", help="garde les campagnes créées, pour les relire à l'écran")
    compare = commands.add_parser("score", help="compare des exigences déjà extraites à une référence")
    compare.add_argument("expected", type=Path)
    compare.add_argument("requirements", type=Path)
    for command in (replay, compare):
        command.add_argument("--min-recall", type=float, default=0.0, help="échoue sous ce rappel (0 à 1)")
        command.add_argument("--out", type=Path, help="écrit le détail en JSON dans ce fichier")
    args = parser.parse_args(argv)
    if args.command == "run":
        results = run(args.folder, args.base, args.email, args.password, args.keep)
    else:
        found = json.loads(args.requirements.read_text(encoding="utf-8"))
        result = score(load_expected(args.expected), found.get("requirements") if isinstance(found, dict) else found)
        results = {args.expected.parent.name or "cas": result}
        report(next(iter(results)), result)
    if args.out:
        args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    worst = min(result["recall"] for result in results.values())
    if worst < args.min_recall:
        print(f"ÉCHEC : rappel {worst:.0%} sous le minimum demandé ({args.min_recall:.0%})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
