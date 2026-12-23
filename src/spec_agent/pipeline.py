"""Étapes métier du pipeline, indépendantes de Hatchet (testables seules)."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import agent as agent_mod
from . import index as index_mod
from . import prompts as prompts_mod
from . import repopack
from . import review as review_mod
from . import live, runctx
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
    commit = f" (commit {meta['commit_sha'][:8]})" if meta.get("commit_sha") else ""
    live.emit("status", run_id=run_id, scope=live.PREP, message=f"Dépôt {meta['repo']} archivé{commit}", state="done")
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
        # s'appuient ensuite sur sa carte au lieu de réexplorer chacune le dépôt.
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
        # Prompts figés pour tout le run : même préfixe pour toutes les sections, run reproductible.
        "prompts": prompts_mod.store(settings).resolve_all(),
    }
    storage.put_json(f"{prefix}/plan.json", data)
    modes = {
        "full": "le dépôt entier tient dans le contexte",
        "index": "dépôt volumineux, une carte va être dressée",
        "map": "carte compressée du dépôt",
        "tools": "lecture du code à la demande",
    }
    live.emit(
        "status",
        run_id=run_id,
        scope=live.PREP,
        state="done",
        message=(
            f"Plan : {len(data['sections'])} sections, {data['overview']['file_count']} fichiers lus, "
            f"{modes.get(context['mode'], context['mode'])}"
        ),
    )
    return data


def agent_context(settings: Settings, storage: Storage, run_id: str, plan_data: dict) -> tuple[RepoExplorer, dict]:
    """Dépôt local et arguments communs à tous les agents d'un run (rédaction, relecture)."""
    source = plan_data["source"]
    explorer = local_repo(settings, storage, run_id, source["zip_key"])
    context = plan_data.get("context") or {"mode": "tools", "key": ""}
    repo_pack = ""
    index_entries = None
    if context.get("key"):
        pack_path = settings.work_dir / run_id / "repo-pack.md"
        if not pack_path.exists():
            storage.download_file(context["key"], pack_path)
        repo_pack = pack_path.read_text(encoding="utf-8", errors="replace")
    if context["mode"] == "index":
        ipfx = context["index_prefix"]
        index_entries = storage.get_json(f"{ipfx}/catalog.json")
        repo_pack = json.dumps(
            {
                "overview": storage.get_text(f"{ipfx}/overview.md"),
                "catalog": index_mod.render_catalog(index_entries),
                "config": explorer.project_files(),
            }
        )
    return explorer, {
        "repo": source["repo"],
        "commit_sha": source.get("commit_sha", ""),
        "overview": plan_data["overview"],
        "language": plan_data["language"],
        "context_mode": context["mode"],
        "repo_pack": repo_pack,
        "code_only": bool(context.get("code_only")),
        "index_entries": index_entries,
    }


def write_section(settings: Settings, storage: Storage, run_id: str, section_id: str, feedback: str = "") -> dict:
    prefix = run_prefix(run_id)
    plan_data = storage.get_json(f"{prefix}/plan.json")
    section = next((s for s in plan_data["sections"] if s["id"] == section_id), None)
    if section is None:
        known = ", ".join(s["id"] for s in plan_data["sections"])
        raise KeyError(f"Section inconnue : {section_id}. Sections disponibles : {known}")
    explorer, common = agent_context(settings, storage, run_id, plan_data)

    md_key = f"{prefix}/sections/{section_id}.md"
    meta_key = f"{prefix}/sections/{section_id}.json"
    previous_meta = storage.get_json(meta_key) if storage.exists(meta_key) else {}
    previous_md = storage.get_text(md_key) if feedback and storage.exists(md_key) else ""

    # Un run fige ses prompts à l'étape plan. Une régénération demandée par un relecteur prend
    # les prompts courants : c'est le moyen d'essayer une consigne modifiée sur une section.
    pinned = prompts_mod.store(settings).resolve_all() if feedback else plan_data.get("prompts") or {}
    step = "régénération" if feedback else "rédaction"
    with runctx.bind(run_id, step, section_id, common["repo"], pinned):
        draft = agent_mod.write_section(
            settings,
            explorer,
            outline=[s["title"] for s in plan_data["sections"]],
            title=section["title"],
            instructions=section["instructions"],
            feedback=feedback,
            previous_markdown=previous_md,
            **common,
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
        "model": settings.llm_model_label,
        "prompt_versions": {name: item.get("version") for name, item in pinned.items()},
        "usage": draft.usage,
        "tool_calls": draft.tool_calls,
        "continuations": draft.continuations,
        "repaired_citations": repaired,
        "checks": check_section(draft.markdown, explorer),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    storage.put_text(md_key, draft.markdown)
    storage.put_json(meta_key, meta)
    return meta


def patch_section(
    settings: Settings, storage: Storage, run_id: str, section_id: str, old_text: str, new_text: str, note: str = ""
) -> dict:
    """Remplace un passage précis d'une section (correction ponctuelle demandée dans le chat).

    Le passage doit apparaître une seule fois. La version précédente rejoint l'historique.
    """
    prefix = run_prefix(run_id)
    plan_data = storage.get_json(f"{prefix}/plan.json")
    if not any(s["id"] == section_id for s in plan_data["sections"]):
        known = ", ".join(s["id"] for s in plan_data["sections"])
        raise KeyError(f"Section inconnue : {section_id}. Sections disponibles : {known}")
    md_key = f"{prefix}/sections/{section_id}.md"
    meta_key = f"{prefix}/sections/{section_id}.json"
    markdown = storage.get_text(md_key)
    count = markdown.count(old_text) if old_text else 0
    if count == 0:
        raise ValueError("Passage introuvable dans la section : recopie-le à l'identique après l'avoir relu.")
    if count > 1:
        raise ValueError(f"Passage présent {count} fois dans la section : élargis-le pour qu'il soit unique.")
    updated = markdown.replace(old_text, new_text, 1).strip()
    if not updated:
        raise ValueError("La section ne peut pas être vidée.")
    explorer = local_repo(settings, storage, run_id, plan_data["source"]["zip_key"])
    updated, repaired = repair_paths(updated, explorer)

    meta = storage.get_json(meta_key)
    version = int(meta.get("version", 1)) + 1
    storage.put_text(f"{prefix}/sections/history/{section_id}.v{version - 1}.md", markdown)
    meta.update(
        {
            "version": version,
            "feedback": note,
            "repaired_citations": repaired,
            "checks": check_section(updated, explorer),
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )
    storage.put_text(md_key, updated)
    storage.put_json(meta_key, meta)
    return meta


def review_run(settings: Settings, storage: Storage, run_id: str) -> dict:
    """Relit toutes les sections d'un run et corrige les défauts trouvés.

    Une section déjà relue (reprise après un échec) n'est pas refaite.
    """
    plan_data = storage.get_json(f"{run_prefix(run_id)}/plan.json")
    with runctx.bind(run_id, "relecture", repo=plan_data["source"]["repo"], prompts=plan_data.get("prompts")):
        return _review_run(settings, storage, run_id, plan_data)


def _review_run(settings: Settings, storage: Storage, run_id: str, plan_data: dict) -> dict:
    prefix = run_prefix(run_id)
    explorer, common = agent_context(settings, storage, run_id, plan_data)
    sections = []
    for section in plan_data["sections"]:
        sid = section["id"]
        meta = storage.get_json(f"{prefix}/sections/{sid}.json")
        sections.append(
            {
                "id": sid,
                "title": section["title"],
                "markdown": storage.get_text(f"{prefix}/sections/{sid}.md"),
                "meta": meta,
            }
        )
    todo = [s for s in sections if "review" not in s["meta"]]
    if not todo:
        return {"reviewed": 0}

    # 1. Contrôles : citations de chaque section, cohérence de l'ensemble, diagrammes.
    with ThreadPoolExecutor(max_workers=4) as pool:
        coherence = pool.submit(runctx.carry(lambda items: review_mod.find_contradictions(settings, items)), sections)

        def verify(section: dict) -> tuple[list[dict], dict]:
            with runctx.sub_step("relecture", section["id"]):
                live.status(f"Contrôle des citations de « {section['title']} »", state="running", key=f"verify-{section['id']}")
                verdicts, usage = review_mod.verify_citations(settings, explorer, section["markdown"])
                wrong = sum(1 for item in verdicts if item["verdict"] in ("non", "partiel"))
                live.status(
                    f"Citations de « {section['title']} » : {len(verdicts)} contrôlées, {wrong} à reprendre",
                    state="done",
                    key=f"verify-{section['id']}",
                )
                return verdicts, usage

        verified = list(pool.map(runctx.carry(verify), todo))
        contradictions, coherence_usage = coherence.result()
        live.status(f"Cohérence entre sections : {len(contradictions)} contradiction(s) relevée(s)", state="done")
    storage.put_json(f"{prefix}/review.json", {"contradictions": contradictions, "usage": coherence_usage})

    # 2. Correction ciblée, section par section.
    def correct(item: tuple[dict, tuple[list[dict], dict]]) -> dict:
        section, (verdicts, verify_usage) = item
        markdown, ranges_fixed = review_mod.fix_line_ranges(section["markdown"], verdicts)
        diagrams = review_mod.mermaid_errors(markdown)
        issues = review_mod.section_issues(
            verdicts,
            contradictions,
            section["id"],
            section["meta"]["checks"]["invalid_citations"],
            diagrams or [],
            include_imprecise=settings.review_fix_imprecise,
        )
        counts = {v: sum(1 for r in verdicts if r["verdict"] == v) for v in ("oui", "partiel", "non", "inconnu")}
        review = {
            "citations_checked": len(verdicts),
            "verdicts": counts,
            "ranges_fixed": ranges_fixed,
            "issues": len(issues),
            "edits_applied": 0,
            "edits_rejected": 0,
            "unresolved": [],
            "tool_calls": 0,
            "usage": {},
            "verify_usage": verify_usage,
            "mermaid_checked": diagrams is not None,
        }
        if issues:
            with runctx.sub_step("correction", section["id"]):
                key = f"correct-{section['id']}"
                live.status(f"Correction de « {section['title']} » : {len(issues)} point(s)", state="running", key=key)
                result = review_mod.correct_section(
                    settings, explorer, common, section["title"], markdown, issues
                )
                live.status(
                    f"« {section['title']} » corrigée : {result['edits_applied']} modification(s) appliquée(s)",
                    state="done",
                    key=key,
                )
            markdown, _ = repair_paths(review_mod.strip_uncertain_duplicates(result.pop("markdown")), explorer)
            review.update(result)
        return {"section": section, "markdown": markdown, "review": review}

    with ThreadPoolExecutor(max_workers=max(1, settings.worker_slots)) as pool:
        results = list(pool.map(runctx.carry(correct), zip(todo, verified)))

    for result in results:
        section, markdown, meta = result["section"], result["markdown"], result["section"]["meta"]
        sid = section["id"]
        if markdown != section["markdown"]:
            storage.put_text(f"{prefix}/sections/history/{sid}.avant-relecture.md", section["markdown"])
            storage.put_text(f"{prefix}/sections/{sid}.md", markdown)
        meta["checks"] = check_section(markdown, explorer)
        errors = review_mod.mermaid_errors(markdown)
        if errors:
            meta["checks"]["mermaid_issues"] += errors
        meta["review"] = result["review"]
        storage.put_json(f"{prefix}/sections/{sid}.json", meta)
    return {
        "reviewed": len(results),
        "contradictions": len(contradictions),
        "ranges_fixed": sum(r["review"]["ranges_fixed"] for r in results),
        "issues": sum(r["review"]["issues"] for r in results),
        "edits_applied": sum(r["review"]["edits_applied"] for r in results),
    }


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
        f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, modèle `{settings.llm_model_label}`. "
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
    reviewed = [m["review"] for m in metas if "review" in m]
    if reviewed:
        checked = sum(r["citations_checked"] for r in reviewed)
        doubtful = sum(r["verdicts"].get("partiel", 0) + r["verdicts"].get("non", 0) for r in reviewed)
        annex += [
            "",
            f"Relecture automatique : {checked} citations confrontées au code, {doubtful} jugées imprécises "
            f"ou non étayées, {sum(r.get('ranges_fixed', 0) for r in reviewed)} plages de lignes ajustées, "
            f"{sum(r['edits_applied'] for r in reviewed)} passages corrigés. "
            "Les citations n'ont pas été recontrôlées après correction.",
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
    reviews = [m["review"] for m in metas if "review" in m]
    if reviews:
        coherence = storage.get_json(f"{prefix}/review.json") if storage.exists(f"{prefix}/review.json") else {}
        report["review"] = {
            "citations_checked": sum(r["citations_checked"] for r in reviews),
            "verdicts": {
                v: sum(r["verdicts"].get(v, 0) for r in reviews) for v in ("oui", "partiel", "non", "inconnu")
            },
            "contradictions": len(coherence.get("contradictions", [])),
            "ranges_fixed": sum(r.get("ranges_fixed", 0) for r in reviews),
            "issues": sum(r["issues"] for r in reviews),
            "edits_applied": sum(r["edits_applied"] for r in reviews),
            "edits_rejected": sum(r["edits_rejected"] for r in reviews),
            "tool_calls": sum(r["tool_calls"] for r in reviews),
            "model": settings.llm_model_review,
            "verify_input_tokens": sum(r["verify_usage"].get("inputTokens", 0) for r in reviews),
            "verify_output_tokens": sum(r["verify_usage"].get("outputTokens", 0) for r in reviews),
            "coherence_input_tokens": coherence.get("usage", {}).get("inputTokens", 0),
            "coherence_output_tokens": coherence.get("usage", {}).get("outputTokens", 0),
            "input_tokens": sum(int(r["usage"].get("inputTokens", 0)) for r in reviews),
            "cache_read_tokens": sum(int(r["usage"].get("cacheReadInputTokens", 0)) for r in reviews),
            "cache_write_tokens": sum(int(r["usage"].get("cacheWriteInputTokens", 0)) for r in reviews),
            "output_tokens": sum(int(r["usage"].get("outputTokens", 0)) for r in reviews),
        }
    context = plan_data.get("context") or {}
    if context.get("mode") == "index" and storage.exists(f"{context['index_prefix']}/manifest.json"):
        report["index"] = storage.get_json(f"{context['index_prefix']}/manifest.json")
        report["index"]["reused"] = report["index"].get("built_by_run") != run_id
    storage.put_json(f"{prefix}/report.json", report)
    live.emit("status", run_id=run_id, scope="end", message="Spécification assemblée", state="done")
    return report


def fetch_outputs(storage: Storage, run_id: str, out_dir: Path) -> Path:
    prefix = run_prefix(run_id)
    target = out_dir / run_id
    target.mkdir(parents=True, exist_ok=True)
    (target / "spec.md").write_text(storage.get_text(f"{prefix}/spec.md"), encoding="utf-8")
    (target / "report.json").write_text(storage.get_text(f"{prefix}/report.json"), encoding="utf-8")
    return target / "spec.md"


def build_index(settings: Settings, storage: Storage, run_id: str) -> dict:
    """Construit la carte du dépôt si ce contenu n'en a pas déjà une."""
    plan_data = storage.get_json(f"{run_prefix(run_id)}/plan.json")
    context = plan_data["context"]
    if context["mode"] != "index":
        return {"indexed": False, "reused": False}
    ipfx = context["index_prefix"]
    if storage.exists(f"{ipfx}/manifest.json"):
        return {"indexed": False, "reused": True}
    repo = plan_data["source"]["repo"]
    with runctx.bind(run_id, "index", repo=repo, prompts=plan_data.get("prompts")):
        return _build_index(settings, storage, run_id, plan_data, ipfx)


def _build_index(settings: Settings, storage: Storage, run_id: str, plan_data: dict, ipfx: str) -> dict:
    repo = plan_data["source"]["repo"]
    explorer = local_repo(settings, storage, run_id, plan_data["source"]["zip_key"])
    entries = index_mod.scan_repo(explorer)
    live.status(
        f"Carte du dépôt : {len(entries)} fichiers, {sum(len(e['symbols']) for e in entries)} symboles", state="done"
    )
    live.status("Description du rôle de chaque fichier", state="running", key="roles")

    # Rôles déjà écrits pour d'autres versions du dépôt : un fichier inchangé n'est pas redécrit.
    roles_key = index_mod.roles_key(repo)
    known_roles = storage.get_json(roles_key) if storage.exists(roles_key) else {}
    described = index_mod.describe_files(settings, entries, known_roles)
    storage.put_json(roles_key, known_roles)
    live.status(
        f"Rôles : {described['described']} fichiers décrits, {described['reused']} repris d'une version précédente",
        state="done",
        key="roles",
    )

    for entry in entries:
        entry.pop("head", None)
    storage.put_json(f"{ipfx}/catalog.json", entries)
    overview, overview_usage = index_mod.build_overview(settings, repo, entries)
    storage.put_text(f"{ipfx}/overview.md", overview)
    manifest = {
        "index_prefix": ipfx,
        "built_by_run": run_id,
        "files": len(entries),
        "symbols": sum(len(entry["symbols"]) for entry in entries),
        "roles_described": described["described"],
        "roles_reused": described["reused"],
        "model": settings.llm_model_index,
        "calls": described["calls"],
        "input_tokens": described["usage"]["inputTokens"],
        "output_tokens": described["usage"]["outputTokens"],
        "overview_input_tokens": overview_usage["inputTokens"],
        "overview_output_tokens": overview_usage["outputTokens"],
    }
    storage.put_json(f"{ipfx}/manifest.json", manifest)  # écrit en dernier : marque l'index complet
    return {"indexed": True, "reused": False, **manifest}
