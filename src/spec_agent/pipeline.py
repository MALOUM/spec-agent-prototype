"""Étapes métier du pipeline, indépendantes de Hatchet (testables seules)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import agent as agent_mod
from . import repopack
from .citations import check_section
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
    storage.put_json(f"{prefix}/report.json", report)
    return report


def fetch_outputs(storage: Storage, run_id: str, out_dir: Path) -> Path:
    prefix = run_prefix(run_id)
    target = out_dir / run_id
    target.mkdir(parents=True, exist_ok=True)
    (target / "spec.md").write_text(storage.get_text(f"{prefix}/spec.md"), encoding="utf-8")
    (target / "report.json").write_text(storage.get_text(f"{prefix}/report.json"), encoding="utf-8")
    return target / "spec.md"
