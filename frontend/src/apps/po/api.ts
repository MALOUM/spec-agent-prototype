import { http } from "../../lib/api";
import { toPayload } from "./backlog";
import type { Backlog, BacklogSummary, Epic, PushResult, RefineScope } from "./types";

const one = (id: string) => `/po/backlogs/${encodeURIComponent(id)}`;

export const poApi = {
  backlogs: () => http.json<BacklogSummary[]>("/po/backlogs"),
  backlog: (id: string) => http.json<Backlog>(one(id)),
  create: (body: { title: string; document_name: string; content: string; language: string }) =>
    http.json<BacklogSummary>("/po/backlogs", { method: "POST", body }),
  save: (id: string, title: string, epics: Epic[], version: number) =>
    http.json<Backlog>(one(id), { method: "PUT", body: { title, epics: toPayload(epics), version } }),
  retry: (id: string) => http.json<BacklogSummary>(`${one(id)}/retry`, { method: "POST" }),
  refine: (id: string, body: { scope: RefineScope; epic_id?: string; story_id?: string; instruction: string }) =>
    http.json<Backlog>(`${one(id)}/refine`, { method: "POST", body }),
  push: (id: string, project_key: string, epic_id = "") =>
    http.json<PushResult>(`${one(id)}/push`, { method: "POST", body: { project_key, epic_id } }),
  remove: (id: string) => http.empty(one(id), { method: "DELETE" }),
  documentUrl: (id: string) => `/api/v1${one(id)}/document`,
};
