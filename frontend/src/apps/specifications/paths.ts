/** Adresse de base de l'application dans le portail. */
export const SPEC_BASE = "/apps/specifications";

/** Adresse d'un écran de l'application : `specPath("/runs/new")`. Sans argument, son accueil. */
export function specPath(path = ""): string {
  return `${SPEC_BASE}${path}`;
}
