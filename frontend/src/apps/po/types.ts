// Agent PO : backlog tiré d'un document, modifié à l'écran puis envoyé dans Jira.

export type BacklogStatus = "generating" | "ready" | "failed";
export type Priority = "high" | "medium" | "low";
export type RefineScope = "story" | "epic" | "new_epic";

export interface JiraLink {
  key: string;
  url: string;
  pushed_at: string;
}

export interface Story {
  id: string;
  title: string;
  as_a: string;
  i_want: string;
  so_that: string;
  acceptance_criteria: string[];
  priority: Priority;
  points: number | null;
  source: string;
  jira: JiraLink | null;
}

export interface Epic {
  id: string;
  title: string;
  description: string;
  scope: string;
  stories: Story[];
  jira: JiraLink | null;
}

export interface BacklogSummary {
  id: string;
  title: string;
  document_name: string;
  document_chars: number;
  language: string;
  status: BacklogStatus;
  error: string;
  created_by_name: string;
  created_at: string;
  updated_at: string;
  epic_count: number;
  story_count: number;
  pushed_count: number;
  jira_project_key: string;
}

export interface Refinement {
  status: "running" | "done" | "failed";
  scope: RefineScope | "";
  epic_id: string;
  story_id: string;
  instruction: string;
  error: string;
  changed: string[];
}

export interface Backlog extends BacklogSummary {
  version: number;
  epics: Epic[];
  refine: Refinement | null;
  progress: { phase: string; done: number; total: number };
  model: string;
  document_truncated: boolean;
}

export interface PushResult {
  backlog: Backlog;
  created: number;
  updated: number;
  unchanged: number;
  errors: { id: string; title: string; message: string }[];
}
