import { describe, expect, it } from "vitest";

import { isDirty, move, newEpic, newStory, pushBlockers, storySentence, titleFromFilename, toPayload, totals } from "./backlog";
import type { Epic, Story } from "./types";

/** Un epic « Paiement » déjà dans Jira, avec deux stories ; `epics` ne contient que lui. */
function sample(): { epics: Epic[]; epic: Epic; first: Story; second: Story } {
  const first: Story = { ...newStory(), id: "s1", title: "Payer", as_a: "client", i_want: "payer", so_that: "", points: 5 };
  const second: Story = { ...newStory(), id: "s2", title: "Reçu", jira: { key: "DEMO-3", url: "https://x/browse/DEMO-3", pushed_at: "" } };
  const epic: Epic = { ...newEpic(), id: "e1", title: "Paiement", stories: [first, second], jira: { key: "DEMO-1", url: "", pushed_at: "" } };
  return { epics: [epic], epic, first, second };
}

describe("backlog de l'agent PO", () => {
  it("n'envoie jamais les liens Jira à l'enregistrement et nettoie les critères vides", () => {
    const { epics, first } = sample();
    first.acceptance_criteria = [" un ", "", "  "];
    const payload = toPayload(epics);
    expect(JSON.stringify(payload)).not.toContain("DEMO");
    expect(JSON.stringify(payload)).not.toContain("jira");
    expect(payload[0]?.stories[0]?.acceptance_criteria).toEqual(["un"]);
  });

  it("repère une modification, pas un simple changement de lien Jira", () => {
    const saved = { title: "T", epics: sample().epics };
    const same = sample();
    same.epic.jira = null;
    expect(isDirty("T", same.epics, saved)).toBe(false);
    expect(isDirty("T2", same.epics, saved)).toBe(true);
    same.second.title = "Reçu par e-mail";
    expect(isDirty("T", same.epics, saved)).toBe(true);
  });

  it("déplace un élément sans sortir de la liste", () => {
    expect(move(["a", "b", "c"], 0, 1)).toEqual(["b", "a", "c"]);
    expect(move(["a", "b", "c"], 0, -1)).toEqual(["a", "b", "c"]);
    expect(move(["a", "b", "c"], 2, 1)).toEqual(["a", "b", "c"]);
  });

  it("compte les stories, les points et ce qui est déjà dans Jira", () => {
    expect(totals(sample().epics)).toEqual({ epics: 1, stories: 2, points: 5, unestimated: 1, pushed: 2, items: 3 });
  });

  it("écrit la phrase d'une story avec ce qui est renseigné", () => {
    expect(storySentence(sample().first)).toBe("En tant que client, je veux payer.");
    expect(storySentence(newStory())).toBe("");
  });

  it("bloque l'envoi d'un ticket sans titre", () => {
    expect(pushBlockers(sample().epics)).toEqual([]);
    expect(pushBlockers([])).toHaveLength(1);
    const { epics, epic } = sample();
    epic.stories.push(newStory());
    epics.push(newEpic());
    expect(pushBlockers(epics)).toEqual(["1 story sans titre dans « Paiement ».", "L'epic n° 2 n'a pas de titre."]);
  });

  it("donne aux éléments créés à l'écran un identifiant que le serveur accepte", () => {
    const ids = new Set(Array.from({ length: 50 }, () => newStory().id));
    expect(ids.size).toBe(50);
    for (const id of ids) expect(id).toMatch(/^[0-9a-f]{12}$/);
  });

  it("propose un titre à partir du nom du fichier", () => {
    expect(titleFromFilename("spec-flask_index.md")).toBe("spec flask index");
    expect(titleFromFilename("cahier.des.charges.txt")).toBe("cahier.des.charges");
  });
});
