"""Pack du dépôt avec Repomix : contexte commun à toutes les sections.

- pack complet (fichiers entiers, lignes numérotées) quand il tient dans le budget ;
- sinon carte compressée (signatures et structure, via tree-sitter), au besoin réduite au
  code seul (sans documentation ni fichiers de données) ;
- sinon rien : l'agent n'a que ses outils.

Repomix est toujours lancé avec notre propre fichier de configuration (`-c`), pour
qu'un `repomix.config.*` présent dans le dépôt analysé ne soit jamais chargé.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .tracing import observe

CONFIG_PATH = Path(os.environ.get("REPOMIX_CONFIG", "/app/repomix.config.json"))
NON_CODE_PATTERNS = ",".join(
    f"**/*.{ext}"
    for ext in ("rst", "md", "txt", "svg", "lock", "json", "html", "css", "csv", "xml", "ipynb", "min.js", "map")
)
_TOKENS_RE = re.compile(r"Total Tokens:\s*([\d,.\s]+?)\s*tokens")


def available() -> bool:
    return shutil.which("repomix") is not None and CONFIG_PATH.is_file()


def _run(root: Path, out: Path, extra: list[str]) -> int:
    """Lance Repomix et renvoie le nombre de tokens du pack."""
    out.parent.mkdir(parents=True, exist_ok=True)
    command = ["repomix", str(root), "-c", str(CONFIG_PATH), "-o", str(out), *extra]
    proc = subprocess.run(command, capture_output=True, text=True, timeout=600, cwd=out.parent)
    if proc.returncode != 0 or not out.is_file():
        raise RuntimeError(f"Repomix a échoué : {(proc.stderr or proc.stdout)[-500:]}")
    match = _TOKENS_RE.search(proc.stdout)
    if match:
        return int(re.sub(r"\D", "", match.group(1)))
    return out.stat().st_size // 3  # estimation prudente si le résumé change de format


@observe(name="pack Repomix", capture_input=False, capture_output=False)
def build_context(root: Path, work: Path, max_tokens: int) -> dict:
    """Choisit le meilleur contexte qui tient dans `max_tokens`.

    Renvoie {"mode": "full" | "map" | "tools", "tokens": int, "path": str | None}.
    """
    if max_tokens <= 0 or not available():
        return {"mode": "tools", "tokens": 0, "path": None}
    full = work / "repo-pack-full.md"
    tokens = _run(root, full, ["--output-show-line-numbers"])
    if tokens <= max_tokens:
        return {"mode": "full", "tokens": tokens, "path": str(full)}
    compact = work / "repo-pack-map.md"
    tokens = _run(root, compact, ["--compress"])
    if tokens <= max_tokens:
        return {"mode": "map", "tokens": tokens, "path": str(compact)}
    # La compression ne réduit que le code : la documentation et les données restent entières
    # et dominent souvent. Dernier essai avec le code seul ; le reste se lit avec les outils.
    tokens = _run(root, compact, ["--compress", "--ignore", NON_CODE_PATTERNS])
    if tokens <= max_tokens:
        return {"mode": "map", "tokens": tokens, "path": str(compact), "code_only": True}
    return {"mode": "tools", "tokens": tokens, "path": None}
