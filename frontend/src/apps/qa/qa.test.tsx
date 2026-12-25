import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ToastProvider } from "../../components/toast";
import { Gherkin } from "./components/Gherkin";
import { RequirementsPanel } from "./components/RequirementsPanel";
import { DOCUMENT_TYPES, extractionLabel, MAX_SELECTION } from "./labels";
import type { Requirement } from "./types";

afterEach(cleanup);

function requirement(index: number, extra: Partial<Requirement> = {}): Requirement {
  const id = `EX-00${index}`;
  return {
    id,
    title: `Exigence ${index}`,
    statement: `Le système fait la chose ${index}.`,
    type: index % 2 ? "fonctionnelle" : "securite",
    priority: "haute",
    criteria: [`Critère ${index}`],
    testable: true,
    note: "",
    refined: false,
    source: { doc_id: "d1", filename: "spec.md", section_id: "s1", section_title: "Virements", quote: `citation ${index}`, quote_found: true },
    tests: null,
    ...extra,
  };
}

function renderPanel(requirements: Requirement[], busy = false) {
  const onStarted = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ToastProvider>
        <RequirementsPanel campaignId="c1" requirements={requirements} busy={busy} onShowTests={vi.fn()} onStarted={onStarted} />
      </ToastProvider>
    </QueryClientProvider>,
  );
  return { onStarted };
}

describe("exigences de l'Agent QA", () => {
  it("ne propose la génération qu'une fois une exigence cochée", async () => {
    renderPanel([requirement(1), requirement(2)]);
    expect(screen.queryByRole("button", { name: "Générer les cas de test" })).toBeNull();
    await userEvent.click(screen.getByRole("checkbox", { name: "Sélectionner EX-001" }));
    expect(screen.getByRole("button", { name: "Générer les cas de test" })).toBeEnabled();
    expect(screen.getByText("1 exigence sélectionnée")).toBeInTheDocument();
  });

  it("limite la sélection", async () => {
    renderPanel(Array.from({ length: MAX_SELECTION + 1 }, (_, index) => requirement(index + 1)));
    for (const box of screen.getAllByRole("checkbox")) await userEvent.click(box);
    expect(screen.getAllByRole("checkbox").filter((box) => (box as HTMLInputElement).checked)).toHaveLength(MAX_SELECTION);
  });

  it("ne laisse pas cocher une exigence non testable et bloque la génération pendant un travail de l'agent", async () => {
    renderPanel([requirement(1), requirement(2, { testable: false })], true);
    expect(screen.getByRole("checkbox", { name: "Sélectionner EX-002" })).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: "Sélectionner EX-001" }));
    expect(screen.getByRole("button", { name: "Générer les cas de test" })).toBeDisabled();
  });

  it("filtre par texte et montre la source et la version d'origine d'une exigence affinée", async () => {
    renderPanel([
      requirement(1),
      requirement(2, {
        title: "Plafond de virement",
        refined: true,
        refinement: {
          note: "Plafond précisé par les règles métier.",
          at: "2026-12-23T12:00:00Z",
          original: { statement: "Énoncé d'origine.", criteria: [] },
          sources: [{ doc_id: "d2", filename: "regles.md", section_title: "Plafonds", path: "Plafonds", excerpt: "10 000 euros par jour" }],
        },
      }),
    ]);
    await userEvent.type(screen.getByRole("searchbox"), "plafond");
    expect(screen.queryByText("Exigence 1")).toBeNull();
    await userEvent.click(screen.getByText("Plafond de virement"));
    expect(screen.getByText("Plafond précisé par les règles métier.")).toBeInTheDocument();
    expect(screen.getByText("Énoncé d'origine.")).toBeInTheDocument();
    expect(screen.getByText(/citation 2/)).toBeInTheDocument();
  });
});

describe("lecture de la spécification", () => {
  it("montre toutes les sources d'une exigence relevée à plusieurs endroits", async () => {
    const second = { doc_id: "d1", filename: "spec.md", section_id: "s9", section_title: "Rappel des plafonds", quote: "plafond rappelé", quote_found: true };
    const first = requirement(1).source;
    renderPanel([requirement(1, { sources: [first, second], merged_from: 2 }), requirement(2)]);
    await userEvent.click(screen.getByText("Exigence 1"));
    expect(screen.getByText(/citation 1/)).toBeInTheDocument();
    expect(screen.getByText(/plafond rappelé/)).toBeInTheDocument();
    expect(screen.getByText(/Rappel des plafonds/)).toBeInTheDocument();
    expect(screen.getByText(/énoncée à 2 endroits/)).toBeInTheDocument();
  });

  it("n'annonce pas plusieurs endroits pour une exigence à une seule source", async () => {
    renderPanel([requirement(1)]);
    await userEvent.click(screen.getByText("Exigence 1"));
    expect(screen.getByText(/citation 1/)).toBeInTheDocument();
    expect(screen.queryByText(/énoncée à/)).toBeNull();
  });

  it("dit comment la spécification a été lue", () => {
    expect(extractionLabel({ extraction_mode: "single_pass" })).toBe("lue en un seul passage");
    expect(extractionLabel({ extraction_mode: "in_context", extraction_groups: 12, merged: 3 })).toBe("lue en 12 parties, 3 doublons réunis");
    expect(extractionLabel({ extraction_mode: "in_context", extraction_groups: 4, merged: 1 })).toBe("lue en 4 parties, 1 doublon réuni");
    expect(extractionLabel({ extraction_mode: "in_context" })).toBe("lue par parties");
    expect(extractionLabel({ extraction_mode: "map_reduce", extraction_groups: 60 })).toBe("lue en 60 parties (plan seul)");
    expect(extractionLabel({ extraction_mode: "single_pass", recovered: 1 })).toBe("lue en un seul passage, 1 exigence retrouvée à la relecture");
    expect(extractionLabel({ extraction_mode: "in_context", extraction_groups: 8, recovered: 5, merged: 2 })).toBe(
      "lue en 8 parties, 5 exigences retrouvées à la relecture, 2 doublons réunis",
    );
    expect(extractionLabel({ recovered: 3 })).toBe("");
    expect(extractionLabel({})).toBe("");
  });

  it("accepte les présentations et les pages web au dépôt", () => {
    expect(DOCUMENT_TYPES).toEqual(expect.arrayContaining([".pdf", ".docx", ".pptx", ".html"]));
  });
});

describe("affichage Gherkin", () => {
  it("garde le texte tel quel", () => {
    const text = "@limite\nScenario: Plafond\n  Given un solde\n  When je vire 10 001 euros\n  Then le virement est refusé";
    const { container } = render(<Gherkin text={text} />);
    expect(container.querySelector("pre")?.textContent).toBe(text.replaceAll("\n", ""));
    expect(screen.getByText("Scenario:")).toHaveClass("text-accent");
  });
});
