/** Adresse de base de l'Agent QA dans le portail. */
export const QA_BASE = "/apps/qa";

/** Adresse d'un écran de l'application : `qaPath("/campagnes/nouvelle")`. Sans argument, son accueil. */
export function qaPath(path = ""): string {
  return `${QA_BASE}${path}`;
}
