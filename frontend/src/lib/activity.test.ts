import { describe, expect, it } from "vitest";

import { currentAction, EMPTY_ACTIVITY, groupItems, reduceActivity, scopeText, toolLabel } from "./activity";

describe("reduceActivity", () => {
  it("assemble le texte, les outils et l'état d'une section", () => {
    let state = reduceActivity(EMPTY_ACTIVITY, [
      { kind: "scope_start", scope: "archi", title: "Architecture", ts: 10 },
      { kind: "tool_start", scope: "archi", id: "t1", name: "read_file", input: { path: "src/app.py" } },
    ]);
    expect(state.scopes["archi"]?.state).toBe("running");
    expect(currentAction(state.scopes["archi"]!)).toBe("Lit src/app.py");

    state = reduceActivity(state, [
      { kind: "tool_end", scope: "archi", id: "t1", ok: true, summary: "42 lignes" },
      { kind: "text", scope: "archi", text: "## Archi" },
      { kind: "text", scope: "archi", text: "tecture\n" },
      { kind: "scope_end", scope: "archi", ok: true, ts: 12 },
    ]);
    const scope = state.scopes["archi"]!;
    expect(scope.state).toBe("done");
    expect(scope.title).toBe("Architecture");
    expect(scopeText(scope)).toBe("## Architecture\n");
    expect(scope.items).toHaveLength(2);
    expect(scope.items[0]).toMatchObject({ type: "tool", state: "done", summary: "42 lignes" });
    expect(state.order).toEqual(["archi"]);
    expect(state.events).toBe(6);
  });

  it("ne modifie pas l'état précédent", () => {
    const first = reduceActivity(EMPTY_ACTIVITY, [{ kind: "text", scope: "a", text: "un" }]);
    const second = reduceActivity(first, [{ kind: "text", scope: "a", text: " deux" }]);
    expect(scopeText(first.scopes["a"]!)).toBe("un");
    expect(scopeText(second.scopes["a"]!)).toBe("un deux");
  });

  it("met à jour une ligne d'état par sa clé", () => {
    const state = reduceActivity(EMPTY_ACTIVITY, [
      { kind: "status", scope: "review", message: "Contrôle des citations…", state: "running", key: "verify-a" },
      { kind: "status", scope: "review", message: "12 citations confirmées", state: "done", key: "verify-a" },
      { kind: "status", scope: "review", message: "Cohérence vérifiée" },
    ]);
    const scope = state.scopes["review"]!;
    expect(scope.items).toHaveLength(2);
    expect(scope.items[0]).toMatchObject({ message: "12 citations confirmées", state: "done" });
    expect(scope.state).toBe("done");
    expect(scope.title).toBe("Relecture automatique");
  });

  it("garde un fil implicite en cours tant qu'une ligne l'est", () => {
    const state = reduceActivity(EMPTY_ACTIVITY, [
      { kind: "status", scope: "prep", message: "Rôles des fichiers…", state: "running", key: "roles" },
    ]);
    expect(state.scopes["prep"]?.state).toBe("running");
  });

  it("repart d'un fil vide à la régénération et signale un échec", () => {
    const state = reduceActivity(EMPTY_ACTIVITY, [
      { kind: "scope_start", scope: "a", title: "A" },
      { kind: "text", scope: "a", text: "ancien" },
      { kind: "scope_end", scope: "a", ok: true },
      { kind: "scope_start", scope: "a", title: "A", regeneration: true },
      { kind: "tool_start", scope: "a", id: "x", name: "list_dir", input: {} },
      { kind: "scope_end", scope: "a", ok: false, message: "Modèle indisponible" },
    ]);
    const scope = state.scopes["a"]!;
    expect(scope.regeneration).toBe(true);
    expect(scope.state).toBe("error");
    expect(scopeText(scope)).toBe("");
    expect(scope.items.at(-1)).toMatchObject({ type: "status", state: "error", message: "Modèle indisponible" });
    expect(scope.items[0]).toMatchObject({ type: "tool", state: "done" });
  });

  it("efface les fils en échec quand le run est relancé, et garde les sections rédigées", () => {
    let state = reduceActivity(EMPTY_ACTIVITY, [
      { kind: "scope_start", scope: "vue", title: "Vue d'ensemble" },
      { kind: "scope_end", scope: "vue", ok: true },
      { kind: "scope_start", scope: "archi", title: "Architecture" },
      { kind: "scope_end", scope: "archi", ok: false, message: "Le modèle n'a pas répondu." },
      { kind: "scope_start", scope: "donnees", title: "Données" },
    ]);
    expect(state.scopes["archi"]?.state).toBe("error");
    state = reduceActivity(state, [{ kind: "reset", scope: "prep" }]);
    expect(state.order).toEqual(["vue"]);
    expect(state.scopes["archi"]).toBeUndefined();
    state = reduceActivity(state, [{ kind: "scope_start", scope: "archi", title: "Architecture" }]);
    expect(state.scopes["archi"]?.state).toBe("running");
    expect(state.order).toEqual(["vue", "archi"]);
  });

  it("ignore les événements invalides", () => {
    const state = reduceActivity(EMPTY_ACTIVITY, [
      { kind: "text", scope: "" },
      { kind: "inconnu", scope: "a" },
      { kind: "tool_end", scope: "a", id: "absent" },
    ]);
    expect(state.scopes["a"]?.items).toEqual([]);
  });
});

describe("toolLabel", () => {
  it("décrit chaque outil en clair", () => {
    expect(toolLabel("list_dir", { path: "." })).toBe("Parcourt la racine du dépôt");
    expect(toolLabel("read_file", { path: "a.py", start_line: 10, end_line: 40 })).toBe("Lit a.py (lignes 10 à 40)");
    expect(toolLabel("read_files", { requests: [{ path: "a.py" }, { path: "b.py" }] })).toBe("Lit 2 fichiers : a.py, b.py");
    expect(toolLabel("search_code", { pattern: "def main", glob: "*.py" })).toBe("Cherche « def main » dans *.py");
    expect(toolLabel("read_sections", { section_ids: [] })).toBe("Relit toute la spécification");
    expect(toolLabel("read_sections", { section_ids: ["archi"] })).toBe("Relit la section archi");
    expect(toolLabel("search_spec", { pattern: "port" })).toBe("Cherche « port » dans la spécification");
    expect(toolLabel("edit_section", { section_id: "archi" })).toBe("Corrige un passage de archi");
    expect(toolLabel("rewrite_section", { section_id: "archi" })).toBe("Fait réécrire archi par l'agent rédacteur");
    expect(toolLabel("autre", {})).toBe("autre");
  });
});

describe("groupItems", () => {
  it("regroupe les appels d'outils consécutifs", () => {
    const state = reduceActivity(EMPTY_ACTIVITY, [
      { kind: "tool_start", scope: "a", id: "1", name: "list_dir", input: {} },
      { kind: "tool_start", scope: "a", id: "2", name: "read_file", input: { path: "x" } },
      { kind: "text", scope: "a", text: "Bonjour" },
      { kind: "tool_start", scope: "a", id: "3", name: "find_files", input: { glob: "*.md" } },
    ]);
    const groups = groupItems(state.scopes["a"]!.items);
    expect(groups.map((group) => group.type)).toEqual(["tools", "text", "tools"]);
    expect(groups[0]).toMatchObject({ tools: [{ id: "1" }, { id: "2" }] });
  });
});
