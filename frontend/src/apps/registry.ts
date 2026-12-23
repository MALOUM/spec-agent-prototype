import { ClipboardCheck, ListTree } from "lucide-react";

import { specificationsApp } from "./specifications";
import { appBase, type PortalApp, type UpcomingApp } from "./types";

/** Les applications du portail, dans l'ordre du catalogue. */
export const APPS: PortalApp[] = [specificationsApp];

/** Les applications ouvertes à un compte, dans l'ordre du catalogue. */
export function appsFor(user: { apps: string[] }): PortalApp[] {
  return APPS.filter((app) => user.apps.includes(app.id));
}

/**
 * Applications annoncées, pas encore construites. Quand l'une d'elles est prête, sa ligne quitte
 * cette liste et son `PortalApp` rejoint `APPS`.
 */
export const UPCOMING_APPS: UpcomingApp[] = [
  {
    id: "qa",
    name: "Agent QA",
    description:
      "Chargez une spécification : l'agent écrit les scénarios de test en Gherkin et pousse la campagne de tests dans Jira (Xray).",
    category: "Qualité",
    icon: ClipboardCheck,
  },
  {
    id: "po",
    name: "Agent PO",
    description: "Chargez une spécification : l'agent propose les epics et les user stories, vous les ajustez, puis il les envoie dans Jira.",
    category: "Produit",
    icon: ListTree,
  },
];

/** L'application à laquelle appartient une adresse, s'il y en a une. */
export function appForPath(pathname: string): PortalApp | undefined {
  return APPS.find((app) => pathname === appBase(app) || pathname.startsWith(`${appBase(app)}/`));
}
