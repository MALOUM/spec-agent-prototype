// Agent QA : d'une spécification aux cas de test Gherkin, puis à la campagne dans Jira (Xray).

import { ClipboardCheck, ListChecks } from "lucide-react";
import { Route } from "react-router";

import type { PortalApp } from "../types";
import { CampaignPage } from "./pages/CampaignPage";
import { CampaignsPage } from "./pages/CampaignsPage";
import { NewCampaignPage } from "./pages/NewCampaignPage";

export const qaApp: PortalApp = {
  id: "qa",
  name: "Agent QA",
  tagline: "Une spécification en entrée, sa campagne de tests en sortie.",
  description:
    "Chargez une spécification : l'agent en relève les exigences, écrit les cas de test Gherkin de celles que vous choisissez et pousse la campagne dans Jira (Xray).",
  category: "Qualité",
  icon: ClipboardCheck,
  highlights: ["Exigences extraites et sourcées", "Couverture maximale par exigence", "Campagne envoyée dans Jira (Xray)"],
  nav: [{ items: [{ path: "", label: "Campagnes", icon: ListChecks }] }],
  routes: (
    <>
      <Route index element={<CampaignsPage />} />
      <Route path="campagnes/nouvelle" element={<NewCampaignPage />} />
      <Route path="campagnes/:campaignId" element={<CampaignPage />} />
    </>
  ),
};
