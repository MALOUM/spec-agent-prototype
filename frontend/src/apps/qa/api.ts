// Appels de l'Agent QA (`/api/v1/qa`).

import { buildUrl, http, uploadFile } from "../../lib/api";
import type {
  Campaign,
  CampaignDetail,
  CampaignList,
  Operation,
  PushRecord,
  PushRequest,
  Requirement,
  RequirementTests,
  UploadedDocument,
  XrayStatus,
} from "./types";

const campaign = (id: string, rest = "") => `/qa/campaigns/${encodeURIComponent(id)}${rest}`;
const scenario = (id: string, requirement: string, scenarioId = "") =>
  campaign(id, `/tests/${encodeURIComponent(requirement)}/scenarios${scenarioId ? `/${encodeURIComponent(scenarioId)}` : ""}`);

/** Adresse du fil d'activité d'une campagne, pour `useActivity`. */
export const QA_ACTIVITY_BASE = "/api/v1/qa/campaigns";

export const qaApi = {
  uploadDocument: (file: File, onProgress: (fraction: number) => void, signal?: AbortSignal) =>
    uploadFile<UploadedDocument>("/qa/uploads/document", file, "application/octet-stream", onProgress, signal),
  xray: () => http.json<XrayStatus>("/qa/xray"),

  campaigns: (limit: number, offset: number) => http.json<CampaignList>("/qa/campaigns", { params: { limit, offset } }),
  createCampaign: (body: { name: string; language: string; spec: UploadedDocument; context: UploadedDocument[] }) =>
    http.json<Campaign>("/qa/campaigns", { method: "POST", body }),
  campaign: (id: string) => http.json<CampaignDetail>(campaign(id)),
  cancel: (id: string) => http.json<Campaign>(campaign(id, "/cancel"), { method: "POST" }),
  remove: (id: string) => http.empty(campaign(id), { method: "DELETE" }),

  requirements: (id: string) => http.json<Requirement[]>(campaign(id, "/requirements")),
  refine: (id: string, context: UploadedDocument[]) =>
    http.json<Operation>(campaign(id, "/refine"), { method: "POST", body: { context } }),
  generate: (id: string, requirement_ids: string[], instructions: string) =>
    http.json<Operation>(campaign(id, "/generate"), { method: "POST", body: { requirement_ids, instructions } }),

  tests: (id: string) => http.json<RequirementTests[]>(campaign(id, "/tests")),
  addScenario: (id: string, requirement: string, gherkin: string) =>
    http.json<RequirementTests>(scenario(id, requirement), { method: "POST", body: { gherkin } }),
  updateScenario: (id: string, requirement: string, scenarioId: string, body: { gherkin?: string; included?: boolean }) =>
    http.json<RequirementTests>(scenario(id, requirement, scenarioId), { method: "PATCH", body }),
  deleteScenario: (id: string, requirement: string, scenarioId: string) =>
    http.json<RequirementTests>(scenario(id, requirement, scenarioId), { method: "DELETE" }),

  exportUrl: (id: string) => buildUrl(campaign(id, "/export")),
  push: (id: string, body: PushRequest) => http.json<PushRecord>(campaign(id, "/push"), { method: "POST", body }),
};
