// Générateur de spécifications : première application du portail.

import { Activity, FileText, LayoutDashboard, MessageSquareText, ScrollText } from "lucide-react";
import { lazy } from "react";
import { Route } from "react-router";

import type { PortalApp } from "../types";
import { NewRunPage } from "./pages/NewRunPage";
import { PromptPage } from "./pages/PromptPage";
import { PromptsPage } from "./pages/PromptsPage";
import { RunsPage } from "./pages/RunsPage";
import { SystemPage } from "./pages/SystemPage";
import { TemplateEditorPage } from "./pages/TemplateEditorPage";
import { TemplatesPage } from "./pages/TemplatesPage";

// L'écran d'un run embarque le rendu Markdown et les diagrammes : chargé à la demande.
const RunPage = lazy(() => import("./pages/RunPage").then((module) => ({ default: module.RunPage })));

export const specificationsApp: PortalApp = {
  id: "specifications",
  name: "Générateur de spécifications",
  tagline: "Un dépôt en entrée, sa spécification technique en sortie.",
  description:
    "L'agent lit un dépôt de code et rédige sa spécification technique en suivant votre template, avec les sources citées pour chaque affirmation.",
  category: "Documentation",
  icon: FileText,
  highlights: ["Rédaction suivie en direct", "Sources citées et relues", "Affinage par chat et commentaires"],
  nav: [
    {
      items: [
        { path: "", label: "Spécifications", icon: LayoutDashboard },
        { path: "/templates", label: "Templates", icon: ScrollText },
      ],
    },
    {
      title: "Agent",
      items: [
        { path: "/prompts", label: "Prompts", icon: MessageSquareText },
        { path: "/observabilite", label: "Observabilité", icon: Activity },
      ],
    },
  ],
  routes: (
    <>
      <Route index element={<RunsPage />} />
      <Route path="runs/new" element={<NewRunPage />} />
      <Route path="runs/:runId" element={<RunPage />} />
      <Route path="templates" element={<TemplatesPage />} />
      <Route path="templates/new" element={<TemplateEditorPage />} />
      <Route path="templates/:templateId" element={<TemplateEditorPage />} />
      <Route path="prompts" element={<PromptsPage />} />
      <Route path="prompts/:name" element={<PromptPage />} />
      <Route path="observabilite" element={<SystemPage />} />
    </>
  ),
};
