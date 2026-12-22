import { describe, expect, it } from "vitest";

import { citationToHref, hrefToCitation, splitCitations } from "./citations";

describe("splitCitations", () => {
  it("repère une citation avec plage de lignes", () => {
    const parts = splitCitations("Voir [src/app.py:L10-L42] pour le détail.");
    expect(parts.map((part) => part.text)).toEqual(["Voir ", "[src/app.py:L10-L42]", " pour le détail."]);
    expect(parts[1]?.citation).toEqual({ path: "src/app.py", first: 10, last: 42, label: "src/app.py:L10-L42" });
  });

  it("couvre l'ensemble de plusieurs plages", () => {
    const [part] = splitCitations("[a/b.ts:L5-L8, L20]");
    expect(part?.citation).toMatchObject({ path: "a/b.ts", first: 5, last: 20 });
  });

  it("ignore un lien Markdown et une plage inversée", () => {
    expect(splitCitations("[doc:L1](https://exemple.test)").some((part) => part.citation)).toBe(false);
    expect(splitCitations("[a.py:L9-L2]").some((part) => part.citation)).toBe(false);
  });

  it("laisse intact un texte sans citation", () => {
    expect(splitCitations("rien à signaler [note]")).toEqual([{ text: "rien à signaler [note]" }]);
  });
});

describe("liens cite:", () => {
  it("fait l'aller-retour, y compris avec des caractères spéciaux", () => {
    const citation = { path: "src/mon dossier/é#.py", first: 3, last: 7, label: "x" };
    expect(hrefToCitation(citationToHref(citation))).toMatchObject({ path: citation.path, first: 3, last: 7 });
  });

  it("refuse tout autre schéma", () => {
    expect(hrefToCitation("https://exemple.test")).toBeNull();
    expect(hrefToCitation("javascript:alert(1)")).toBeNull();
    expect(hrefToCitation("cite:a.py")).toBeNull();
    expect(hrefToCitation(undefined)).toBeNull();
  });
});
