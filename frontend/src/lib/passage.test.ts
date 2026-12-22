import { describe, expect, it } from "vitest";

import { locate, passageFromRange, rangeOfPassage } from "./passage";

function section(html: string): HTMLElement {
  const root = document.createElement("div");
  root.innerHTML = html;
  document.body.append(root);
  return root;
}

describe("passage surligné", () => {
  it("retient le texte exact et son contexte, à travers la mise en forme", () => {
    const root = section("<p>Le worker lit <code>plan.json</code> sur S3, puis rédige.</p>");
    const range = document.createRange();
    range.setStart(root.querySelector("p")!.firstChild!, 3);
    range.setEnd(root.querySelector("p")!.lastChild!, 7);
    expect(passageFromRange(root, range)).toEqual({
      quote: "worker lit plan.json sur S3",
      prefix: "Le ",
      suffix: ", puis rédige.",
    });
  });

  it("ignore une sélection vide ou hors de la section", () => {
    const root = section("<p>Texte</p>");
    const other = section("<p>Ailleurs</p>");
    const empty = document.createRange();
    empty.setStart(root.firstChild!.firstChild!, 2);
    expect(passageFromRange(root, empty)).toBeNull();
    const outside = document.createRange();
    outside.selectNodeContents(other);
    expect(passageFromRange(root, outside)).toBeNull();
  });

  it("choisit l'occurrence désignée par le contexte", () => {
    const text = "le cache est lu. Puis le cache est écrit.";
    expect(locate(text, { quote: "le cache", prefix: "Puis ", suffix: " est écrit" })).toEqual({ start: 22, end: 30 });
    expect(locate(text, { quote: "le cache", prefix: "disparu", suffix: "" })).toEqual({ start: 0, end: 8 });
    expect(locate(text, { quote: "absent", prefix: "", suffix: "" })).toBeNull();
  });

  it("retrouve le passage dans le rendu pour le surligner", () => {
    const root = section("<p>Le worker lit <code>plan.json</code> sur S3.</p>");
    const range = rangeOfPassage(root, { quote: "lit plan.json sur", prefix: "worker ", suffix: " S3." });
    expect(range?.toString()).toBe("lit plan.json sur");
  });
});
