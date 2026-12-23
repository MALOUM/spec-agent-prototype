// Contrat d'une application du portail. Pour en ajouter une : un dossier `apps/<id>/` qui exporte
// un `PortalApp`, puis une ligne dans `apps/registry.ts`. Le catalogue, le menu et les routes suivent.

import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

export interface AppNavItem {
  /** Adresse relative à la base de l'application ; chaîne vide pour son accueil. */
  path: string;
  label: string;
  icon: LucideIcon;
}

export interface AppNavSection {
  /** Intertitre du groupe ; absent pour le premier groupe. */
  title?: string;
  items: AppNavItem[];
}

export interface PortalApp {
  /** Identifiant stable, repris dans l'adresse : `/apps/<id>`. */
  id: string;
  name: string;
  /** Une phrase, affichée sur la carte du catalogue. */
  tagline: string;
  /** Deux ou trois lignes pour la carte du catalogue. */
  description: string;
  category: string;
  icon: LucideIcon;
  /** Points forts listés sur la carte. */
  highlights: string[];
  nav: AppNavSection[];
  /** Routes de l'application, relatives à sa base (`<Route index … />`, `<Route path="…" />`). */
  routes: ReactNode;
}

/** Application annoncée : une carte « Bientôt » dans le catalogue, sans écran ni adresse. */
export type UpcomingApp = Pick<PortalApp, "id" | "name" | "description" | "category" | "icon">;

export function appBase(app: Pick<PortalApp, "id">): string {
  return `/apps/${app.id}`;
}
