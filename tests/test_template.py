from spec_agent.template import parse_template, slugify

TEMPLATE = """# Spec — {{repo}}

<!-- commentaire global -->
Intro conservée.

## Vue d'ensemble
<!-- Objectif du projet. -->

## Architecture
Texte fixe.
<!-- Composants.
     Diagramme Mermaid. -->

```md
## pas une section
```

## Architecture
"""


def test_sections_and_instructions():
    parsed = parse_template(TEMPLATE)
    assert parsed.preamble == "# Spec — {{repo}}\n\n\nIntro conservée."
    assert [s.id for s in parsed.sections] == ["vue-d-ensemble", "architecture", "architecture-2"]
    assert parsed.sections[0].instructions == "Objectif du projet."
    assert "Diagramme Mermaid." in parsed.sections[1].instructions
    assert parsed.sections[1].static_text.startswith("Texte fixe.")
    assert "## pas une section" in parsed.sections[1].static_text


def test_slugify_accents():
    assert slugify("Modèle de données") == "modele-de-donnees"
    assert slugify("???") == "section"
