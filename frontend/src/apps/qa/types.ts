// Formes renvoyées par l'API de l'Agent QA (`backend/src/spec_api/presentation/qa_schemas.py`
// et les fichiers écrits par le worker, `src/spec_agent/qa.py`).

import type { RunStatus } from "../../lib/types";

export interface UploadedDocument {
  key: string;
  filename: string;
  size: number;
}

export type DocumentRole = "spec" | "context";

export interface QaDocument {
  id: string;
  filename: string;
  role: DocumentRole;
  size: number;
  added_at: string;
}

export interface CampaignSummary {
  requirements?: number;
  refined?: number;
  not_testable?: number;
  by_type?: Record<string, number>;
  model?: string;
  search_mode?: string;
  /** Passages des documents enregistrés en base (pgvector). */
  passages?: number;
  /** Passages qui portent une phrase les situant dans leur document. */
  situated?: number;
  /** "single_pass" : lue en un appel ; "in_context" : par parties, document entier joint ; "map_reduce" : par parties, plan seul. */
  extraction_mode?: string;
  extraction_groups?: number;
  /** Exigences manquées par la première lecture et retrouvées par une lecture suivante. */
  recovered?: number;
  /** Exigences relevées deux fois et réunies par la consolidation. */
  merged?: number;
  extraction_fallback?: string;
  /** Lecteur de chaque document : "model" (PDF transcrit par le modèle), "docling" ou "simple". */
  readers?: Record<string, string>;
  /** Découpage en passages de chaque document : "docling" ou "simple". */
  chunkers?: Record<string, string>;
  /** Documents dont des pages ont été lues par reconnaissance de caractères. */
  ocr_documents?: string[];
}

export interface XrayIssue {
  id: string;
  key: string;
  url: string;
  summary?: string;
}

export interface PushRecord {
  id: string;
  at: string;
  by_name: string;
  project_key: string;
  scenarios: number;
  features: number;
  tests: XrayIssue[];
  plan: XrayIssue | null;
  plan_reused: boolean;
  execution: XrayIssue | null;
  warnings: string[];
}

export interface Campaign {
  id: string;
  name: string;
  language: string;
  status: RunStatus;
  error: string;
  created_by: string | null;
  created_by_name: string;
  created_at: string;
  finished_at: string | null;
  documents: QaDocument[];
  summary: CampaignSummary | null;
  pushes: PushRecord[];
}

export interface CampaignList {
  items: Campaign[];
  total: number;
}

export interface Operation {
  id: string;
  kind: "refine" | "generate";
  requirement_ids: string[];
  instructions: string;
  status: RunStatus;
  error: string;
  created_by_name: string;
  created_at: string;
  finished_at: string | null;
}

export interface CampaignDetail extends Campaign {
  operations: Operation[];
  tested_requirements: number;
  scenarios: number;
}

export interface RequirementSource {
  doc_id: string;
  filename: string;
  section_id: string;
  section_title: string;
  quote: string;
  quote_found: boolean;
}

export interface Refinement {
  note: string;
  at: string;
  original: { statement: string; criteria: string[] };
  sources: { doc_id: string; filename: string; section_title: string; path: string; excerpt: string }[];
}

export interface Coverage {
  total: number;
  covered: number;
  missing: string[];
}

export interface Requirement {
  id: string;
  title: string;
  statement: string;
  type: string;
  priority: "haute" | "moyenne" | "basse";
  criteria: string[];
  testable: boolean;
  note: string;
  refined: boolean;
  source: RequirementSource;
  /** Toutes les sources d'une exigence relevée à plusieurs endroits de la spécification. */
  sources?: RequirementSource[];
  merged_from?: number;
  refinement?: Refinement;
  tests: { scenarios: number; coverage: Coverage | null; generated_at: string | null } | null;
}

export interface CoveragePoint {
  id: string;
  type: string;
  description: string;
  passages: string[];
}

export interface Passage {
  ref: string;
  doc_id: string;
  filename: string;
  role: DocumentRole;
  section_id: string;
  section_title: string;
  path: string;
  text: string;
}

export interface Scenario {
  id: string;
  name: string;
  kind: string;
  outline: boolean;
  tags: string[];
  coverage: string[];
  sources: string[];
  gherkin: string;
  problems: string[];
  hypothesis: boolean;
  included: boolean;
  edited: boolean;
  manual?: boolean;
}

export interface RequirementTests {
  requirement_id: string;
  requirement_title: string;
  feature: { name: string; background: string };
  coverage_points: CoveragePoint[];
  hypotheses: string[];
  passages: Passage[];
  retrieval: { mode: string; queries: string[]; candidates: number; kept: number; reranked: boolean };
  scenarios: Scenario[];
  coverage: Coverage;
  corrections: number;
  instructions: string;
  model: string;
  generated_at: string;
}

export interface XrayStatus {
  configured: boolean;
  jira_url: string;
  default_project: string;
}

export interface PushRequest {
  project_key: string;
  plan_summary: string;
  requirement_ids?: string[];
  reuse_plan: boolean;
  create_execution: boolean;
}
