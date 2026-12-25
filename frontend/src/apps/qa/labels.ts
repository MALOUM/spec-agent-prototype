import type { Tone } from "../../components/ui";

export const TYPE_LABELS: Record<string, string> = {
  fonctionnelle: "Fonctionnelle",
  regle_metier: "Règle métier",
  interface: "Interface",
  donnees: "Données",
  securite: "Sécurité",
  performance: "Performance",
  contrainte: "Contrainte",
};

export const PRIORITY: Record<string, { label: string; tone: Tone }> = {
  haute: { label: "Priorité haute", tone: "bad" },
  moyenne: { label: "Priorité moyenne", tone: "warn" },
  basse: { label: "Priorité basse", tone: "neutral" },
};

export const KIND_LABELS: Record<string, string> = {
  nominal: "Nominal",
  alternatif: "Alternatif",
  equivalence: "Classe d'équivalence",
  limite: "Valeur limite",
  regle: "Règle métier",
  erreur: "Erreur",
  securite: "Sécurité",
  etat: "État",
  donnees: "Données",
};

/** Nombre d'exigences qu'une génération accepte (`MAX_REQUIREMENTS_PER_GENERATION` côté API). */
export const MAX_SELECTION = 5;

export const DOCUMENT_TYPES = [".md", ".markdown", ".txt", ".docx", ".pdf", ".pptx", ".html", ".htm"];
export const DOCUMENT_TYPES_LABEL = "Markdown, texte, Word (.docx), PDF, PowerPoint (.pptx) ou HTML";

/** Comment la spécification a été lue, d'après le résumé de la campagne. */
export function extractionLabel(summary: { extraction_mode?: string; extraction_groups?: number; merged?: number }): string {
  if (summary.extraction_mode === "single_pass") return "lue en un seul passage";
  if (summary.extraction_mode === "in_context" || summary.extraction_mode === "map_reduce") {
    const parts = summary.extraction_groups ? `lue en ${summary.extraction_groups} parties` : "lue par parties";
    // "map_reduce" : document trop long pour être joint en entier à chaque partie.
    const how = summary.extraction_mode === "map_reduce" ? `${parts} (plan seul)` : parts;
    return summary.merged ? `${how}, ${summary.merged} doublon${summary.merged > 1 ? "s" : ""} réuni${summary.merged > 1 ? "s" : ""}` : how;
  }
  return "";
}
export const MAX_DOCUMENT_MB = 25;
export const MAX_CONTEXT_DOCUMENTS = 12;

export function typeLabel(type: string): string {
  return TYPE_LABELS[type] ?? type;
}

export function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}
