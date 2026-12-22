"""Point d'entrée du worker Hatchet."""

from __future__ import annotations

from .config import ensure_hatchet_token, load_settings


def main() -> None:
    ensure_hatchet_token()
    settings = load_settings()

    from .storage import Storage
    from .workflows import WORKFLOWS, hatchet

    Storage(settings).ensure_bucket()
    # Prompts gérés dans Langfuse : ceux qui manquent y sont créés, les autres ne sont pas touchés.
    from . import prompts

    for name, state in prompts.store(settings).sync_defaults().items():
        print(f"prompt {name} : {state}", flush=True)
    # +2 : la tâche parente `write_sections` occupe un slot pendant que les sections tournent,
    # et un tour de chat ou une régénération doit pouvoir démarrer pendant un run.
    worker = hatchet.worker("spec-agent-worker", slots=settings.worker_slots + 2, workflows=WORKFLOWS)
    worker.start()


if __name__ == "__main__":
    main()
