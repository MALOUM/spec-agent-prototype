/** Adresse d'un écran de l'Agent PO : `poPath("/nouveau")`. Sans argument, son accueil. */
export function poPath(path = ""): string {
  return `/apps/po${path}`;
}
