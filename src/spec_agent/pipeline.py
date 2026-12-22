"""Étapes métier du pipeline, indépendantes de Hatchet (testables seules)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from . import agent as agent_mod
from . import index as index_mod
from . import repopack
from .citations import check_section, repair_paths
from .config import Settings
from .repo import RepoExplorer, download_github_zip, extract_zip
from .storage import Storage, run_prefix
from .template import parse_template


def ingest(settings: Settings, storage: Storage, run_id: str, repo: str, ref: str, source_zip_key: str) -> dict:
    """Place le zip du repo sur S3 (ou réutilise un zip déjà présent)."""
    prefix = run_prefix(run_id)
    if source_zip_key:
        if not storage.exists(source_zip_key):
            raise FileNotFoundError(f"Zip introuvable sur S3 : {source_zip_key}")
        meta = {"repo": repo or source_zip_key, "ref": ref, "commit_sha": "", "zip_key": source_zip_key}
    else:
        local = settings.work_dir / run_id / "repo.zip"
        info = download_github_zip(repo, ref, settings.github_token, local)
        zip_key = f"{prefix}/repo.zip"
        storage.upload_file(zip_key, local)
        meta = {**info, "zip_key": zip_key}
    storage.put_json(f"{prefix}/source.json", meta)
    return meta


def local_repo(settings: Settings, storage: Storage, run_id: str, zip_key: str) -> RepoExplorer:
    """Rapatrie le zip depuis S3 et l'extrait dans le disque local de la tâche."""
    base = settings.work_dir / run_id
    zip_path = base / "repo.zip"
    if not zip_path.exists():
        storage.download_file(zip_key, zip_path)
    return RepoExplorer(extract_zip(zip_path, base / "repo"))


def plan(settings: Settings, storage: Storage, run_id: str, template_key: str, language: str) -> dict:
    prefix = run_prefix(run_id)
    source = storage.get_json(f"{prefix}/source.json")
    explorer = local_repo(settings, storage, run_id, source["zip_key"])
    parsed = parse_template(storage.get_text(template_key))
    if not parsed.sections:
        raise ValueError("Le template ne contient aucune section (titre de niveau 2 « ## »).")
    context = repopack.build_context(explorer.root, settings.work_dir / run_id, settings.repo_pack_max_tokens)
    if context["path"]:
        storage.upload_file(f"{prefix}/repo-pack.md", Path(context.pop("path")))
        context["key"] = f"{prefix}/repo-pack.md"
    else:
        context.pop("path")
        context["key"] = ""
    if context["mode"] != "full" and settings.index_enabled:
        # Dépôt trop gros pour le pack complet : on l'indexe une fois, les sections
        # s'appuient ensuite sur les fiches au lieu de réexplorer chacune le dépôt.
        prefix_index = index_mod.index_prefix(source["repo"], settings.work_dir / run_id / "repo.zip")
        context = {"mode": "index", "tokens": 0, "key": "", "index_prefix": prefix_index}
    data = {
        "run_id": run_id,
        "context": context,
        "language": language or settings.language,
        "preamble": parsed.preamble,
        "sections": [s.to_dict() for s in parsed.sections],
        "overview": explorer.overview(),
        "source": source,
    }
    storage.put_json(f"{prefix}/plan.json", data)
    return data


def write_section(settings: Settings, storage: Storage, run_id: str, section_id: str, feedback: str = "") -> dict:
    prefix = run_prefix(run_id)
    plan_data = storage.get_json(f"{prefix}/plan.json")
    section = next((s for s in plan_data["sections"] if s["id"] == section_id), None)
    if section is None:
        known = ", ".join(s["id"] for s in plan_data["sections"])
        raise KeyError(f"Section inconnue : {section_id}. Sections disponibles : {known}")
    source = plan_data["source"]
    explorer = local_repo(settings, storage, run_id, source["zip_key"])

    context = plan_data.get("context") or {"mode": "tools", "key": ""}
    repo_pack = ""
    if context.get("key"):
        pack_path = settings.work_dir / run_id / "repo-pack.md"
        if not pack_path.exists():
            storage.download_file(context["key"], pack_path)
        repo_pack = pack_path.read_text(encoding="utf-8", errors="replace")

    selection_usage: dict = {}
    selected: list[str] = []
    if context["mode"] == "index":
        ipfx = context["index_prefix"]
        catalog = storage.get_json(f"{ipfx}/catalog.json")
        selected, selection_usage = index_mod.select_paths(
            settings, catalog, section["title"], section["instructions"]
        )
        fiches = [storage.get_json(index_mod.fiche_key(ipfx, path)) for path in selected]
        repo_pack = json.dumps(
            {
                "overview": storage.get_text(f"{ipfx}/overview.md"),
                "catalog": index_mod.render_catalog(catalog, settings.index_catalog),
                "fiches": "\n\n".join(index_mod.render_fiche(f) for f in fiches),
            }
        )

    md_key = f"{prefix}/sections/{section_id}.md"
    meta_key = f"{prefix}/sections/{section_id}.json"
    previous_meta = storage.get_json(meta_key) if storage.exists(meta_key) else {}
    previous_md = storage.get_text(md_key) if feedback and storage.exists(md_key) else ""

    draft = agent_mod.write_section(
        settings,
        explorer,
        repo=source["repo"],
        commit_sha=source.get("commit_sha", ""),
        overview=plan_data["overview"],
        outline=[s["title"] for s in plan_data["sections"]],
        title=section["title"],
        instructions=section["instructions"],
        language=plan_data["language"],
        feedback=feedback,
        previous_markdown=previous_md,
        context_mode=context["mode"],
        repo_pack=repo_pack,
        code_only=bool(context.get("code_only")),
    )
    if not draft.markdown:
        raise RuntimeError(f"Le modèle a renvoyé une section vide pour « {section['title']} »")

    draft.markdown, repaired = repair_paths(draft.markdown, explorer)

    version = int(previous_meta.get("version", 0)) + 1
    if previous_md:
        storage.put_text(f"{prefix}/sections/history/{section_id}.v{version - 1}.md", previous_md)
    meta = {
        "section_id": section_id,
        "title": section["title"],
        "version": version,
        "feedback": feedback,
        "model": settings.llm_model,
        "usage": draft.usage,
        "tool_calls": draft.tool_calls,
        "continuations": draft.continuations,
        "selected_fiches": len(selected),
        "selection_usage": selection_usage,
        "repaired_citations": repaired,
        "checks": check_section(draft.markdown, explorer),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    storage.put_text(md_key, draft.markdown)
    storage.put_json(meta_key, meta)
    return meta


def assemble(settings: Settings, storage: Storage, run_id: str) -> dict:
    prefix = run_prefix(run_id)
    plan_data = storage.get_json(f"{prefix}/plan.json")
    source = plan_data["source"]
    repo_label = source["repo"]
    sha = source.get("commit_sha", "")

    parts: list[str] = []
    preamble = plan_data["preamble"].replace("{{repo}}", repo_label)
    parts.append(preamble or f"# Spécification technique — {repo_label}")
    origin = f"`{repo_label}`" + (f" au commit `{sha[:12]}`" if sha else "")
    parts.append(
        f"> Générée automatiquement à partir de {origin} le "
        f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, modèle `{settings.llm_model}`. "
        "Les références entre crochets renvoient aux fichiers et lignes du dépôt. "
        "Les passages marqués ⚠️ sont à vérifier par un humain."
    )

    rows: list[str] = []
    problems: list[str] = []
    metas: list[dict] = []
    for section in plan_data["sections"]:
        sid = section["id"]
        body = storage.get_text(f"{prefix}/sections/{sid}.md")
        meta = storage.get_json(f"{prefix}/sections/{sid}.json")
        metas.append(meta)
        checks = meta["checks"]
        block = [f"## {section['title']}"]
        if section["static_text"]:
            block.append(section["static_text"])
        block.append(body)
        parts.append("\n\n".join(block))
        rows.append(
            f"| {section['title']} | `{sid}` | v{meta['version']} | {checks['citations']} | "
            f"{len(checks['invalid_citations'])} | {checks['uncertainties']} | {checks['mermaid_blocks']} |"
        )
        problems += [f"- **{section['title']}** : citation invalide `{c}`" for c in checks["invalid_citations"]]
        problems += [f"- **{section['title']}** : Mermaid, {m}" for m in checks["mermaid_issues"]]

    annex = [
        "## Annexe — Vérification automatique",
        "",
        "| Section | Identifiant | Version | Citations | Citations invalides | Incertitudes | Diagrammes |",
        "|---|---|---|---|---|---|---|",
        *rows,
        "",
        "Pour régénérer une section après relecture : "
        f"`docker compose run --rm cli regenerate --run-id {run_id} --section <identifiant> --feedback \"…\"`.",
    ]
    if problems:
        annex += ["", "### Points à corriger", *problems]
    parts.append("\n".join(annex))

    spec = "\n\n".join(parts).strip() + "\n"
    spec_key = f"{prefix}/spec.md"
    storage.put_text(spec_key, spec)
    report = {
        "run_id": run_id,
        "spec_key": spec_key,
        "repo": repo_label,
        "commit_sha": sha,
        "context": plan_data.get("context", {}),
        "sections": metas,
        "totals": {
            "citations": sum(m["checks"]["citations"] for m in metas),
            "invalid_citations": sum(len(m["checks"]["invalid_citations"]) for m in metas),
            "uncertainties": sum(m["checks"]["uncertainties"] for m in metas),
            "mermaid_blocks": sum(m["checks"]["mermaid_blocks"] for m in metas),
            "input_tokens": sum(int(m["usage"].get("inputTokens", 0)) for m in metas),
            "cache_read_tokens": sum(int(m["usage"].get("cacheReadInputTokens", 0)) for m in metas),
            "cache_write_tokens": sum(int(m["usage"].get("cacheWriteInputTokens", 0)) for m in metas),
            "output_tokens": sum(int(m["usage"].get("outputTokens", 0)) for m in metas),
        },
    }
    context = plan_data.get("context") or {}
    if context.get("mode") == "index" and storage.exists(f"{context['index_prefix']}/manifest.json"):
        report["index"] = storage.get_json(f"{context['index_prefix']}/manifest.json")
        report["index"]["reused"] = report["index"].get("built_by_run") != run_id
    report["totals"]["selection_input_tokens"] = sum(
        int(m.get("selection_usage", {}).get("inputTokens", 0)) for m in metas
    )
    storage.put_json(f"{prefix}/report.json", report)
    return report


def fetch_outputs(storage: Storage, run_id: str, out_dir: Path) -> Path:
    prefix = run_prefix(run_id)
    target = out_dir / run_id
    target.mkdir(parents=True, exist_ok=True)
    (target / "spec.md").write_text(storage.get_text(f"{prefix}/spec.md"), encoding="utf-8")
    (target / "report.json").write_text(storage.get_text(f"{prefix}/report.json"), encoding="utf-8")
    return target / "spec.md"


def index_plan(settings: Settings, storage: Storage, run_id: str) -> dict:
    """Dit s'il faut indexer, et renvoie les lots de fichiers restant à traiter."""
    plan_data = storage.get_json(f"{run_prefix(run_id)}/plan.json")
    context = plan_data["context"]
    if context["mode"] != "index":
        return {"needed": False, "todo": [], "index_prefix": ""}
    ipfx = context["index_prefix"]
    if storage.exists(f"{ipfx}/manifest.json"):
        return {"needed": False, "todo": [], "index_prefix": ipfx}
    explorer = local_repo(settings, storage, run_id, plan_data["source"]["zip_key"])
    files = index_mod.candidate_files(explorer)
    storage.put_json(f"{ipfx}/candidates.json", [path for path, _ in files])
    # Reprise après un échec : les fichiers qui ont déjà leur fiche ne sont pas refaits.
    done = set(storage.list_keys(f"{ipfx}/files/"))
    remaining = [(p, size) for p, size in files if index_mod.fiche_key(ipfx, p) not in done]
    return {"needed": True, "todo": index_mod.make_batches(remaining), "index_prefix": ipfx}


def index_batch(settings: Settings, storage: Storage, run_id: str, index_prefix: str, paths: list[str]) -> dict:
    plan_data = storage.get_json(f"{run_prefix(run_id)}/plan.json")
    explorer = local_repo(settings, storage, run_id, plan_data["source"]["zip_key"])
    fiches, usage = index_mod.index_batch(settings, explorer, paths)
    for fiche in fiches:
        storage.put_json(index_mod.fiche_key(index_prefix, fiche["path"]), fiche)
    # La consommation est stockée par lot : elle reste exacte même si l'index est repris plus tard.
    digest = hashlib.sha256("\n".join(paths).encode()).hexdigest()[:16]
    storage.put_json(f"{index_prefix}/usage/{digest}.json", usage)
    return {"files": len(fiches), "missing": len(paths) - len(fiches)}


def index_finalize(settings: Settings, storage: Storage, run_id: str, index_prefix: str) -> dict:
    plan_data = storage.get_json(f"{run_prefix(run_id)}/plan.json")
    candidates = storage.get_json(f"{index_prefix}/candidates.json")
    done = set(storage.list_keys(f"{index_prefix}/files/"))
    indexed = [p for p in candidates if index_mod.fiche_key(index_prefix, p) in done]
    catalog = [index_mod.catalog_entry(storage.get_json(index_mod.fiche_key(index_prefix, p))) for p in indexed]
    index_mod.add_used_by(catalog)
    storage.put_json(f"{index_prefix}/catalog.json", catalog)
    overview, overview_usage = index_mod.build_overview(settings, plan_data["source"]["repo"], catalog)
    storage.put_text(f"{index_prefix}/overview.md", overview)
    usages = [storage.get_json(key) for key in storage.list_keys(f"{index_prefix}/usage/")]
    manifest = {
        "index_prefix": index_prefix,
        "built_by_run": run_id,
        "files": len(indexed),
        "files_without_fiche": [p for p in candidates if p not in set(indexed)],
        "model": settings.llm_model_index,
        "calls": len(usages),
        "input_tokens": sum(u["inputTokens"] for u in usages),
        "output_tokens": sum(u["outputTokens"] for u in usages),
        "overview_input_tokens": overview_usage["inputTokens"],
        "overview_output_tokens": overview_usage["outputTokens"],
    }
    storage.put_json(f"{index_prefix}/manifest.json", manifest)  # écrit en dernier : marque l'index complet
    return manifest
