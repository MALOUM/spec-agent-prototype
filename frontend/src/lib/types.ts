// Formes renvoyées par l'API (`backend/src/spec_api/presentation/schemas.py`).

export type Role = "admin" | "member";

export interface User {
  id: string;
  email: string;
  display_name: string;
  role: Role;
  is_active: boolean;
  created_at: string;
  /** Applications du portail ouvertes à ce compte ; toutes pour un administrateur. */
  apps: string[];
}

export interface Session {
  user: User;
  csrf_token: string;
  expires_at: string;
}

export interface TemplateSection {
  id: string;
  title: string;
  instructions: string;
  static_text: string;
}

export interface Template {
  id: string;
  name: string;
  description: string;
  content: string;
  is_default: boolean;
  created_by: string | null;
  created_at: string;
  updated_at: string;
  sections: TemplateSection[];
}

export interface TemplatePreview {
  preamble: string;
  sections: TemplateSection[];
}

export type RunStatus = "queued" | "running" | "completed" | "failed" | "cancelled";
export type StepState = "pending" | "running" | "done" | "failed" | "cancelled";

export interface RunTotals {
  citations?: number;
  invalid_citations?: number;
  uncertainties?: number;
  mermaid_blocks?: number;
  input_tokens?: number;
  cache_read_tokens?: number;
  cache_write_tokens?: number;
  output_tokens?: number;
}

export interface ReviewSummary {
  citations_checked: number;
  verdicts: Record<string, number>;
  contradictions: number;
  ranges_fixed: number;
  issues: number;
  edits_applied: number;
  edits_rejected: number;
  model?: string;
}

export interface IndexSummary {
  files: number;
  symbols?: number;
  reused?: boolean;
  roles_described?: number;
  roles_reused?: number;
  model?: string;
}

export interface RunSummary {
  totals: RunTotals;
  sections: number;
  context_mode: string;
  review?: ReviewSummary | null;
  index?: IndexSummary | null;
}

export interface Run {
  id: string;
  repo: string;
  ref: string;
  source_kind: "github" | "zip";
  template_id: string | null;
  template_name: string;
  language: string;
  status: RunStatus;
  error: string;
  created_by: string | null;
  created_by_name: string;
  created_at: string;
  finished_at: string | null;
  commit_sha: string;
  summary: RunSummary | null;
}

export interface RunList {
  items: Run[];
  total: number;
}

export interface Step {
  name: string;
  label: string;
  state: StepState;
  error: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface Regeneration {
  id: string;
  section_id: string;
  feedback: string;
  status: RunStatus;
  error: string;
  created_by_name: string;
  created_at: string;
  finished_at: string | null;
}

export interface ChatAction {
  name: string;
  input: Record<string, unknown>;
  ok: boolean;
}

export interface ChatChange {
  id: string;
  title: string;
  version: number;
  /** "edit" : passage remplacé ; "rewrite" : section réécrite par l'agent rédacteur. */
  how: string;
}

export interface ChatMessage {
  id: string;
  turn_id: string;
  role: "user" | "assistant";
  text: string;
  author: string;
  at: string;
  status: string;
  error: string;
  actions: ChatAction[];
  changed_sections: ChatChange[];
  /** Passages surlignés de la spec, avec le commentaire du relecteur. */
  comments: { section_id: string; quote: string; comment: string }[];
}

export interface Chat {
  messages: ChatMessage[];
  /** Tour auquel l'agent répond encore ; vide sinon. */
  pending_turn: string;
}

export interface RunDetail {
  run: Run;
  steps: Step[];
  sections: { id: string; title: string; written: boolean }[];
  context_mode: string;
  file_count: number;
  regenerations: Regeneration[];
}

export interface SectionChecks {
  citations?: number;
  invalid_citations?: string[];
  uncertainties?: number;
  mermaid_blocks?: number;
  mermaid_issues?: string[];
}

export interface SectionReview {
  citations_checked: number;
  verdicts: Record<string, number>;
  ranges_fixed: number;
  issues: number;
  edits_applied: number;
  edits_rejected: number;
  unresolved: string[];
}

export interface Section {
  id: string;
  title: string;
  instructions: string;
  static_text: string;
  markdown: string;
  version: number;
  feedback: string;
  model: string;
  generated_at: string;
  tool_calls: number;
  checks: SectionChecks;
  review: SectionReview | null;
  usage: Record<string, number>;
}

export interface SectionVersion {
  label: string;
  version: number | null;
  markdown: string;
}

export interface SourceExcerpt {
  path: string;
  first_line: number;
  last_line: number;
  total_lines: number;
  lines: string[];
  truncated: boolean;
}

export interface Upload {
  key: string;
  filename: string;
  size: number;
  files: number;
}

export interface TraceSummary {
  enabled: boolean;
  traces: number;
  total_cost_usd: number;
  url: string;
  trace_url: string;
}

export interface PromptSummary {
  name: string;
  description: string;
  variables: string[];
  latest_version: number;
  labels: string[];
  updated_at: string | null;
  url: string;
}

export interface Prompt {
  name: string;
  version: number;
  text: string;
  labels: string[];
  description: string;
  variables: string[];
  commit_message: string;
  versions: number[];
  url: string;
}

export interface ServiceHealth {
  name: string;
  label: string;
  ok: boolean;
  detail: string;
  latency_ms: number;
  url: string;
}

export interface SystemStatus {
  services: ServiceHealth[];
  models: string[];
  prompts_enabled: boolean;
  max_upload_mb: number;
}

/** Connexion Jira du portail, commune aux applications qui y envoient leur travail. */
export interface JiraStatus {
  configured: boolean;
  connected: boolean;
  base_url: string;
  account: string;
  default_project: string;
  error: string;
}

export interface JiraProject {
  key: string;
  name: string;
}
