import os

# Les tests n'envoient aucune trace : le décorateur @observe reste sans effet.
os.environ.setdefault("LANGFUSE_TRACING_ENABLED", "false")
