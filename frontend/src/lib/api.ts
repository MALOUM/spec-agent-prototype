import type { PassageNote } from "./passage";
// Client de l'API. Le cookie de session est HttpOnly : le navigateur l'envoie tout seul, ce code
// n'y a jamais accès. Le jeton CSRF, lui, ne vit qu'en mémoire (jamais dans le stockage local).

import type {
  Chat,
  JiraProject,
  JiraStatus,
  Prompt,
  PromptSummary,
  Regeneration,
  Run,
  RunDetail,
  RunList,
  Section,
  SectionVersion,
  Session,
  SourceExcerpt,
  SystemStatus,
  Template,
  TemplatePreview,
  TraceSummary,
  Upload,
  User,
} from "./types";

const BASE = "/api/v1";
const SAFE_METHODS = new Set(["GET", "HEAD"]);

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: { field: string; reason: string }[];

  constructor(status: number, code: string, message: string, details: { field: string; reason: string }[] = []) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

let csrfToken = "";
let onUnauthenticated: (() => void) | null = null;

export function setCsrfToken(token: string): void {
  csrfToken = token;
}

/** Appelé quand l'API répond 401 en cours d'utilisation : la session a expiré ou a été fermée. */
export function setUnauthenticatedHandler(handler: (() => void) | null): void {
  onUnauthenticated = handler;
}

async function toError(response: Response): Promise<ApiError> {
  let code = "error";
  let message = `Erreur ${response.status}`;
  let details: { field: string; reason: string }[] = [];
  try {
    const body = (await response.json()) as { error?: { code?: string; message?: string; details?: typeof details } };
    code = body.error?.code ?? code;
    message = body.error?.message ?? message;
    details = body.error?.details ?? [];
  } catch {
    if (response.status === 413) message = "Fichier trop volumineux.";
    if (response.status >= 502) message = "L'API ne répond pas. Réessayez dans un instant.";
  }
  return new ApiError(response.status, code, message, details);
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  params?: Record<string, string | number | boolean | undefined>;
  /** Ne pas déclencher la déconnexion sur 401 (page de connexion, première vérification). */
  quiet?: boolean;
  signal?: AbortSignal;
}

export function buildUrl(path: string, params?: RequestOptions["params"]): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params ?? {})) {
    if (value !== undefined && value !== "") query.set(key, String(value));
  }
  const suffix = query.toString();
  return `${BASE}${path}${suffix ? `?${suffix}` : ""}`;
}

async function send(path: string, options: RequestOptions = {}): Promise<Response> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = { Accept: "application/json" };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (!SAFE_METHODS.has(method) && csrfToken) headers["X-CSRF-Token"] = csrfToken;
  let response: Response;
  try {
    response = await fetch(buildUrl(path, options.params), {
      method,
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      signal: options.signal,
    });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new ApiError(0, "network", "Connexion à l'API impossible. Vérifiez votre réseau.");
  }
  if (!response.ok) {
    const error = await toError(response);
    if (response.status === 401 && !options.quiet) onUnauthenticated?.();
    throw error;
  }
  return response;
}

async function json<T>(path: string, options?: RequestOptions): Promise<T> {
  const response = await send(path, options);
  return (await response.json()) as T;
}

async function empty(path: string, options?: RequestOptions): Promise<void> {
  await send(path, options);
}

/** Appels JSON avec session et jeton CSRF, pour les modules d'API propres à une application. */
export const http = { json, empty };

/** Dépôt d'un fichier brut avec suivi de progression (fetch ne sait pas encore le faire à l'envoi). */
export function uploadFile<T>(
  path: string,
  file: File,
  contentType: string,
  onProgress: (fraction: number) => void,
  signal?: AbortSignal,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", buildUrl(path, { filename: file.name }));
    xhr.setRequestHeader("Content-Type", contentType);
    xhr.setRequestHeader("Accept", "application/json");
    if (csrfToken) xhr.setRequestHeader("X-CSRF-Token", csrfToken);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded / event.total);
    };
    xhr.onerror = () => reject(new ApiError(0, "network", "Envoi interrompu. Vérifiez votre réseau."));
    xhr.onabort = () => reject(new DOMException("Envoi annulé", "AbortError"));
    xhr.onload = () => {
      let body: { error?: { code?: string; message?: string } } = {};
      try {
        body = JSON.parse(xhr.responseText) as typeof body;
      } catch {
        /* réponse non JSON (proxy) */
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(body as T);
        return;
      }
      if (xhr.status === 401) onUnauthenticated?.();
      const fallback = xhr.status === 413 ? "Fichier trop volumineux." : `Erreur ${xhr.status}`;
      reject(new ApiError(xhr.status, body.error?.code ?? "error", body.error?.message ?? fallback));
    };
    signal?.addEventListener("abort", () => xhr.abort());
    xhr.send(file);
  });
}

function uploadZip(file: File, onProgress: (fraction: number) => void, signal?: AbortSignal): Promise<Upload> {
  return uploadFile<Upload>("/uploads/repo-zip", file, "application/zip", onProgress, signal);
}

export const api = {
  // -- session
  me: () => json<Session>("/auth/me", { quiet: true }),
  login: (email: string, password: string) =>
    json<Session>("/auth/login", { method: "POST", body: { email, password }, quiet: true }),
  logout: () => empty("/auth/logout", { method: "POST", quiet: true }),
  changePassword: (current_password: string, new_password: string) =>
    empty("/auth/password", { method: "POST", body: { current_password, new_password } }),

  // -- comptes
  users: () => json<User[]>("/users"),
  createUser: (body: { email: string; display_name: string; password: string; role: string; apps: string[] }) =>
    json<User>("/users", { method: "POST", body }),
  updateUser: (id: string, body: Partial<{ display_name: string; role: string; is_active: boolean; password: string; apps: string[] }>) =>
    json<User>(`/users/${encodeURIComponent(id)}`, { method: "PATCH", body }),

  // -- templates
  templates: () => json<Template[]>("/templates"),
  template: (id: string) => json<Template>(`/templates/${encodeURIComponent(id)}`),
  previewTemplate: (content: string, signal?: AbortSignal) =>
    json<TemplatePreview>("/templates/preview", { method: "POST", body: { content }, signal }),
  createTemplate: (body: { name: string; description: string; content: string }) =>
    json<Template>("/templates", { method: "POST", body }),
  updateTemplate: (id: string, body: { name: string; description: string; content: string }) =>
    json<Template>(`/templates/${encodeURIComponent(id)}`, { method: "PUT", body }),
  deleteTemplate: (id: string) => empty(`/templates/${encodeURIComponent(id)}`, { method: "DELETE" }),

  // -- runs
  runs: (limit: number, offset: number) => json<RunList>("/runs", { params: { limit, offset } }),
  run: (id: string) => json<RunDetail>(`/runs/${encodeURIComponent(id)}`),
  createRun: (body: { repo: string; ref: string; zip_key: string; template_id: string; language: string }) =>
    json<Run>("/runs", { method: "POST", body }),
  cancelRun: (id: string) => json<Run>(`/runs/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  retryRun: (id: string) => json<Run>(`/runs/${encodeURIComponent(id)}/retry`, { method: "POST" }),
  deleteRun: (id: string) => empty(`/runs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  sections: (id: string) => json<Section[]>(`/runs/${encodeURIComponent(id)}/sections`),
  sectionHistory: (id: string, sectionId: string) =>
    json<SectionVersion[]>(`/runs/${encodeURIComponent(id)}/sections/${encodeURIComponent(sectionId)}/history`),
  regenerate: (id: string, sectionId: string, feedback: string) =>
    json<Regeneration>(`/runs/${encodeURIComponent(id)}/sections/${encodeURIComponent(sectionId)}/regenerate`, {
      method: "POST",
      body: { feedback },
    }),
  chat: (id: string) => json<Chat>(`/runs/${encodeURIComponent(id)}/chat`),
  chatSend: (id: string, message: string, notes: PassageNote[] = []) =>
    json<Chat>(`/runs/${encodeURIComponent(id)}/chat`, {
      method: "POST",
      body: {
        message,
        comments: notes.map(({ section_id, quote, comment, prefix, suffix }) => ({ section_id, quote, comment, prefix, suffix })),
      },
    }),
  source: (id: string, path: string, start: number, end: number) =>
    json<SourceExcerpt>(`/runs/${encodeURIComponent(id)}/source`, { params: { path, start, end } }),
  traces: (id: string) => json<TraceSummary>(`/runs/${encodeURIComponent(id)}/traces`),
  specDownloadUrl: (id: string) => buildUrl(`/runs/${encodeURIComponent(id)}/spec`, { download: true }),
  uploadZip,

  // -- prompts
  prompts: () => json<PromptSummary[]>("/prompts"),
  prompt: (name: string, version?: number) => json<Prompt>(`/prompts/${encodeURIComponent(name)}`, { params: { version } }),
  publishPrompt: (name: string, text: string, commit_message: string) =>
    json<Prompt>(`/prompts/${encodeURIComponent(name)}/versions`, { method: "POST", body: { text, commit_message } }),
  restorePrompt: (name: string, version: number) =>
    json<Prompt>(`/prompts/${encodeURIComponent(name)}/versions/${version}/restore`, { method: "POST" }),

  // -- Jira (commun aux applications)
  jiraStatus: () => json<JiraStatus>("/jira/status"),
  jiraProjects: () => json<JiraProject[]>("/jira/projects"),

  // -- système
  systemStatus: () => json<SystemStatus>("/system/status"),
};

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const first = error.details[0];
    return first ? `${error.message} (${first.field} : ${first.reason})` : error.message;
  }
  return error instanceof Error ? error.message : "Erreur inattendue.";
}
