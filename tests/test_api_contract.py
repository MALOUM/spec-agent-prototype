"""Le découpage du template est dupliqué dans l'API (aperçu dans l'interface) : il doit rester identique."""

import sys
from pathlib import Path

import pytest

from spec_agent.template import parse_template as worker_parse

BACKEND_SRC = Path(__file__).resolve().parents[1] / "backend" / "src"

SAMPLES = [
    (Path(__file__).resolve().parents[1] / "templates" / "spec-template.md").read_text(encoding="utf-8"),
    "# T\n\n<!-- c -->\nintro\n## Été à Zürich\n<!-- a -->\n<!-- b -->\ntexte\n## Été à Zürich\n```\n## non\n```\n## !!!\n",
    "pas de section",
    "",
]


@pytest.mark.parametrize("markdown", SAMPLES)
def test_api_and_worker_split_templates_identically(markdown):
    sys.path.insert(0, str(BACKEND_SRC))
    try:
        from spec_api.domain.templates import parse_template as api_parse
    finally:
        sys.path.remove(str(BACKEND_SRC))
    worker, api = worker_parse(markdown), api_parse(markdown)
    assert worker.preamble == api.preamble
    assert [s.to_dict() for s in worker.sections] == [
        {"id": s.id, "index": s.index, "title": s.title, "instructions": s.instructions, "static_text": s.static_text}
        for s in api.sections
    ]


def test_workflow_contract_matches_the_api_adapter():
    """L'API déclenche les workflows par leur nom, sans importer le worker."""
    source = (BACKEND_SRC / "spec_api" / "infrastructure" / "hatchet.py").read_text(encoding="utf-8")
    workflows = (Path(__file__).resolve().parents[1] / "src" / "spec_agent" / "workflows.py").read_text("utf-8")
    for name in ("generate-spec", "regenerate-section", "chat-turn", "po-backlog", "po-refine"):
        assert f'"{name}"' in source and f'name="{name}"' in workflows
    for field in ("run_id", "template_key", "repo", "ref", "source_zip_key", "language", "section_id", "feedback",
                  "turn_id", "message", "author", "backlog_id"):
        assert f'"{field}"' in source and f"    {field}: str" in workflows


def test_qa_workflow_contract_matches_the_api_adapter():
    """Agent QA : mêmes noms de tâches et mêmes champs des deux côtés."""
    source = (BACKEND_SRC / "spec_api" / "infrastructure" / "hatchet.py").read_text(encoding="utf-8")
    workflows = (Path(__file__).resolve().parents[1] / "src" / "spec_agent" / "workflows.py").read_text("utf-8")
    for name in ("qa-extract", "qa-refine", "qa-generate"):
        assert f'"{name}"' in source and f'name="{name}"' in workflows
    for field in ("campaign_id", "operation_id", "documents", "requirement_ids", "instructions"):
        assert f'"{field}"' in source and f"    {field}: " in workflows
