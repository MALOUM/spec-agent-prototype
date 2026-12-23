// Agent PO : d'une spécification à un backlog d'epics et de user stories, envoyé dans Jira.

import { ListTree, Plus } from "lucide-react";
import { Route } from "react-router";

import type { PortalApp } from "../types";
import { BacklogPage } from "./pages/BacklogPage";
import { BacklogsPage } from "./pages/BacklogsPage";
import { NewBacklogPage } from "./pages/NewBacklogPage";

export const poApp: PortalApp = {
  id: "po",
  name: "Agent PO",
  tagline: "Une spécification en entrée, un backlog prêt pour Jira en sortie.",
  description:
    "Chargez une spécification : l'agent propose les epics et les user stories, vous les ajustez, puis il les envoie dans Jira.",
  category: "Produit",
  icon: ListTree,
  highlights: ["Epics et user stories avec critères d'acceptation", "Modification à la main ou par l'agent", "Envoi dans Jira sans doublon"],
  nav: [
    {
      items: [
        { path: "", label: "Backlogs", icon: ListTree },
        { path: "/nouveau", label: "Nouveau backlog", icon: Plus },
      ],
    },
  ],
  routes: (
    <>
      <Route index element={<BacklogsPage />} />
      <Route path="nouveau" element={<NewBacklogPage />} />
      <Route path="backlogs/:backlogId" element={<BacklogPage />} />
    </>
  ),
};
