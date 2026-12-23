// Manipulations du backlog à l'écran : sans effet de bord, donc testables sans navigateur.

import type { Epic, Priority, Story } from "./types";

export const POINTS = [1, 2, 3, 5, 8, 13, 21] as const;
export const PRIORITY_LABELS: Record<Priority, string> = { high: "Haute", medium: "Moyenne", low: "Basse" };
export const MAX_DOCUMENT_CHARS = 1_000_000;

/** Identifiant d'un élément créé à l'écran ; le serveur le garde s'il est libre. */
export function newId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(6));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function newStory(): Story {
  return {
    id: newId(),
    title: "",
    as_a: "",
    i_want: "",
    so_that: "",
    acceptance_criteria: [],
    priority: "medium",
    points: null,
    source: "",
    jira: null,
  };
}

export function newEpic(): Epic {
  return { id: newId(), title: "", description: "", scope: "", stories: [], jira: null };
}

/** Ce que l'API attend à l'enregistrement : le backlog sans les liens Jira, que seul l'envoi écrit. */
export type StoryPayload = Omit<Story, "jira">;
export type EpicPayload = Omit<Epic, "jira" | "stories"> & { stories: StoryPayload[] };

export function toPayload(epics: Epic[]): EpicPayload[] {
  return epics.map((epic) => ({
    id: epic.id,
    title: epic.title,
    description: epic.description,
    scope: epic.scope,
    stories: epic.stories.map((story) => ({
      id: story.id,
      title: story.title,
      as_a: story.as_a,
      i_want: story.i_want,
      so_that: story.so_that,
      acceptance_criteria: story.acceptance_criteria.map((text) => text.trim()).filter(Boolean),
      priority: story.priority,
      points: story.points,
      source: story.source,
    })),
  }));
}

/** Vrai si l'écran contient des modifications qui ne sont pas enregistrées. */
export function isDirty(title: string, epics: Epic[], saved: { title: string; epics: Epic[] }): boolean {
  return title !== saved.title || JSON.stringify(toPayload(epics)) !== JSON.stringify(toPayload(saved.epics));
}

export function move<T>(items: T[], index: number, delta: -1 | 1): T[] {
  const target = index + delta;
  if (target < 0 || target >= items.length) return items;
  const copy = [...items];
  copy.splice(target, 0, ...copy.splice(index, 1));
  return copy;
}

export function storySentence(story: Pick<Story, "as_a" | "i_want" | "so_that">): string {
  const parts = [
    story.as_a && `En tant que ${story.as_a}`,
    story.i_want && `je veux ${story.i_want}`,
    story.so_that && `afin de ${story.so_that}`,
  ].filter(Boolean);
  return parts.length ? `${parts.join(", ")}.` : "";
}

export interface Totals {
  epics: number;
  stories: number;
  points: number;
  unestimated: number;
  pushed: number;
  items: number;
}

export function totals(epics: Epic[]): Totals {
  const stories = epics.flatMap((epic) => epic.stories);
  return {
    epics: epics.length,
    stories: stories.length,
    points: stories.reduce((sum, story) => sum + (story.points ?? 0), 0),
    unestimated: stories.filter((story) => story.points === null).length,
    pushed: [...epics, ...stories].filter((item) => item.jira).length,
    items: epics.length + stories.length,
  };
}

/** Ce qui empêche d'envoyer le backlog dans Jira : un ticket sans titre serait refusé. */
export function pushBlockers(epics: Epic[]): string[] {
  const blockers: string[] = [];
  if (epics.length === 0) blockers.push("Le backlog ne contient aucun epic.");
  epics.forEach((epic, index) => {
    if (!epic.title.trim()) blockers.push(`L'epic n° ${index + 1} n'a pas de titre.`);
    const untitled = epic.stories.filter((story) => !story.title.trim()).length;
    if (untitled) blockers.push(`${untitled} story sans titre dans « ${epic.title.trim() || `epic n° ${index + 1}`} ».`);
  });
  return blockers;
}

/** Titre proposé pour le backlog à partir du nom du fichier chargé. */
export function titleFromFilename(filename: string): string {
  return filename
    .replace(/\.[A-Za-z0-9]{1,8}$/, "")
    .replace(/[_-]+/g, " ")
    .trim()
    .slice(0, 160);
}
