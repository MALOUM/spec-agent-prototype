"""CLI : lance une génération, régénère une section, récupère les résultats."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import ensure_hatchet_token, load_settings
from .pipeline import fetch_outputs
from .storage import Storage, run_prefix

DEFAULT_TEMPLATE = Path("/app/templates/spec-template.md")


def _new_run_id() -> str:
    return f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def _print_report(report: dict, spec_path: Path) -> None:
    totals = report["totals"]
    print(f"\nSpec générée : {spec_path}")
    commit = f"@{report['commit_sha'][:12]}" if report["commit_sha"] else ""
    print(f"Run : {report['run_id']}  |  repo : {report['repo']}{commit}")
    print(
        f"Sections : {len(report['sections'])}  |  citations : {totals['citations']} "
        f"(invalides : {totals['invalid_citations']})  |  incertitudes : {totals['uncertainties']}  "
        f"|  diagrammes Mermaid : {totals['mermaid_blocks']}"
    )
    print(
        f"Tokens : {totals['input_tokens']} en entrée (dont {totals.get('cache_read_tokens', 0)} lus "
        f"depuis le cache, {totals.get('cache_write_tokens', 0)} écrits), {totals['output_tokens']} en sortie"
    )
    context = report.get("context") or {}
    if context:
        labels = {
            "full": "pack complet du dépôt",
            "map": "carte compressée du dépôt",
            "tools": "outils seuls",
            "index": "carte du dépôt (tree-sitter)",
        }
        print(f"Contexte : {labels.get(context.get('mode'), context.get('mode'))} ({context.get('tokens', 0)} tokens)")
    index = report.get("index")
    if index:
        state = "réutilisé" if index.get("reused") else "construit pendant ce run"
        print(
            f"Index : {index['files']} fichiers, {index.get('symbols', 0)} symboles, {state}, "
            f"rôles par {index['model']} ({index.get('roles_reused', 0)} repris d'une version précédente), "
            f"{index['input_tokens'] + index['overview_input_tokens']} tokens en entrée, "
            f"{index['output_tokens'] + index['overview_output_tokens']} en sortie"
        )
    review = report.get("review")
    if review:
        verdicts = review["verdicts"]
        print(
            f"Relecture : {review['citations_checked']} citations confrontées au code "
            f"({verdicts['oui']} exactes, {verdicts['partiel']} imprécises, {verdicts['non']} non étayées), "
            f"{review['contradictions']} contradictions relevées, {review.get('ranges_fixed', 0)} plages de lignes "
            f"ajustées, {review['edits_applied']} passages corrigés"
        )
        print(
            f"  coût de la relecture : {review['verify_input_tokens'] + review['coherence_input_tokens']} tokens "
            f"en entrée pour les contrôles, {review['input_tokens']} en entrée "
            f"(dont {review['cache_read_tokens']} lus depuis le cache) et {review['output_tokens']} en sortie "
            "pour les corrections"
        )
    for meta in report["sections"]:
        print(f"  - {meta['section_id']} (v{meta['version']}) : {meta['title']}")


def cmd_generate(args: argparse.Namespace) -> int:
    settings = load_settings()
    storage = Storage(settings)
    storage.ensure_bucket()
    if not args.repo and not args.zip_key:
        print("Indiquez --repo owner/name ou --zip-key <clé S3 d'un zip>.", file=sys.stderr)
        return 2
    template_path = Path(args.template) if args.template else DEFAULT_TEMPLATE
    if not template_path.is_file():
        print(f"Template introuvable : {template_path}", file=sys.stderr)
        return 2

    run_id = _new_run_id()
    template_key = f"{run_prefix(run_id)}/template.md"
    storage.put_text(template_key, template_path.read_text(encoding="utf-8"))

    from .workflows import GenerateSpecInput, generate_spec

    payload = GenerateSpecInput(
        run_id=run_id,
        template_key=template_key,
        repo=args.repo or "",
        ref=args.ref or "",
        source_zip_key=args.zip_key or "",
        language=args.language or "",
    )
    print(f"Run {run_id} lancé. Suivi : http://localhost:8888 (admin@example.com / Admin123!!)")
    if args.no_wait:
        generate_spec.run(payload, wait_for_result=False)
        print(f"Récupération plus tard : docker compose run --rm cli fetch --run-id {run_id}")
        return 0
    generate_spec.run(payload)
    return cmd_fetch(argparse.Namespace(run_id=run_id, out=args.out))


def cmd_regenerate(args: argparse.Namespace) -> int:
    from .workflows import SectionInput, regenerate_section

    regenerate_section.run(
        SectionInput(run_id=args.run_id, section_id=args.section, feedback=args.feedback)
    )
    return cmd_fetch(argparse.Namespace(run_id=args.run_id, out=args.out))


def cmd_fetch(args: argparse.Namespace) -> int:
    storage = Storage(load_settings())
    spec_path = fetch_outputs(storage, args.run_id, Path(args.out))
    report = json.loads((spec_path.parent / "report.json").read_text(encoding="utf-8"))
    _print_report(report, spec_path)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="spec-agent", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="Génère une spec à partir d'un repo et d'un template")
    gen.add_argument("--repo", help="Repo GitHub, owner/name ou URL")
    gen.add_argument("--ref", help="Branche, tag ou commit (défaut : branche par défaut)")
    gen.add_argument("--zip-key", help="Clé S3 d'un zip du repo déjà déposé (remplace --repo)")
    gen.add_argument("--template", help="Chemin du template Markdown (défaut : template fourni)")
    gen.add_argument("--language", help="Langue de rédaction (défaut : SPEC_LANGUAGE)")
    gen.add_argument("--out", default="/out", help="Dossier de sortie")
    gen.add_argument("--no-wait", action="store_true", help="Ne pas attendre la fin du run")
    gen.set_defaults(func=cmd_generate)

    regen = sub.add_parser("regenerate", help="Régénère une section avec le retour du relecteur")
    regen.add_argument("--run-id", required=True)
    regen.add_argument("--section", required=True, help="Identifiant de section (voir l'annexe de la spec)")
    regen.add_argument("--feedback", required=True, help="Retour du relecteur")
    regen.add_argument("--out", default="/out")
    regen.set_defaults(func=cmd_regenerate)

    fetch = sub.add_parser("fetch", help="Récupère la spec et le rapport d'un run")
    fetch.add_argument("--run-id", required=True)
    fetch.add_argument("--out", default="/out")
    fetch.set_defaults(func=cmd_fetch)

    args = parser.parse_args()
    if args.command in ("generate", "regenerate"):
        ensure_hatchet_token()
    try:
        sys.exit(args.func(args))
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:  # message court ; le détail est dans l'interface Hatchet
        lines = [l.strip() for l in str(exc).splitlines() if l.strip() and not l.strip().startswith(("|", "+", "File ", "^"))]
        message = lines[-1] if lines else type(exc).__name__
        print(f"\nÉchec : {message.split('Error: ', 1)[-1]}", file=sys.stderr)
        print("Détail du run dans l'interface Hatchet (http://localhost:8888) ou `docker compose logs worker`.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
