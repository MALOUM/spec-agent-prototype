// Fil d'activité en direct d'un run : événements publiés par le worker (`spec_agent/live.py`)
// et réduits ici en un état affichable. Fonctions pures, sans dépendance au navigateur.

export interface ActivityEvent {
  kind: "scope_start" | "scope_end" | "text" | "tool_start" | "tool_end" | "status" | "reset" | string;
  scope: string;
  ts?: number;
  step?: string;
  section?: string;
  // scope_start
  title?: string;
  regeneration?: boolean;
  // scope_end, tool_end
  ok?: boolean;
  // text
  text?: string;
  // tool_start, tool_end
  id?: string;
  name?: string;
  input?: Record<string, unknown>;
  summary?: string;
  ms?: number;
  // status
  message?: string;
  state?: "running" | "done";
  key?: string;
}

export type ItemState = "running" | "done" | "error";

export type ActivityItem =
  | { type: "text"; text: string }
  | { type: "tool"; id: string; name: string; input: Record<string, unknown>; state: ItemState; summary: string }
  | { type: "status"; key: string; message: string; state: ItemState };

export interface ActivityScope {
  id: string;
  title: string;
  /** Fil explicitement ouvert par l'agent (une section) : son état vient de scope_start / scope_end. */
  explicit: boolean;
  state: ItemState;
  regeneration: boolean;
  items: ActivityItem[];
  startedAt: number | null;
  endedAt: number | null;
}

export interface ActivityState {
  scopes: Record<string, ActivityScope>;
  /** Ordre d'apparition des fils. */
  order: string[];
  events: number;
}

export const EMPTY_ACTIVITY: ActivityState = { scopes: {}, order: [], events: 0 };

export const PREP = "prep";
export const REVIEW = "review";
export const END = "end";
/** Fils des tours de chat (`chat:<tour>`) : affichés dans le panneau de chat, pas dans le suivi. */
export const CHAT_PREFIX = "chat:";
export const chatScope = (turnId: string): string => `${CHAT_PREFIX}${turnId}`;

const FIXED_TITLES: Record<string, string> = {
  [PREP]: "Préparation",
  [REVIEW]: "Relecture automatique",
  [END]: "Assemblage",
};

function newScope(id: string): ActivityScope {
  return {
    id,
    title: FIXED_TITLES[id] ?? id,
    explicit: false,
    state: "running",
    regeneration: false,
    items: [],
    startedAt: null,
    endedAt: null,
  };
}

/** Applique un lot d'événements. Ne modifie pas l'état reçu. */
export function reduceActivity(state: ActivityState, events: ActivityEvent[]): ActivityState {
  if (events.length === 0) return state;
  const scopes = { ...state.scopes };
  const order = [...state.order];
  const touched = new Set<string>();

  const open = (id: string): ActivityScope => {
    let scope = scopes[id];
    if (!scope) {
      scope = newScope(id);
      order.push(id);
    } else if (!touched.has(id)) {
      scope = { ...scope, items: [...scope.items] };
    }
    scopes[id] = scope;
    touched.add(id);
    return scope;
  };

  for (const event of events) {
    if (!event || typeof event.scope !== "string" || !event.scope) continue;
    if (event.kind === "reset") {
      // Run relancé : les fils en échec ou interrompus de la tentative précédente disparaissent,
      // ceux des sections déjà rédigées (et les tours de chat) restent.
      for (const id of [...order]) {
        if (scopes[id]?.state === "done" || id.startsWith(CHAT_PREFIX)) continue;
        delete scopes[id];
        order.splice(order.indexOf(id), 1);
        touched.delete(id);
      }
      continue;
    }
    const scope = open(event.scope);
    const at = typeof event.ts === "number" ? event.ts * 1000 : null;
    scope.startedAt ??= at;

    switch (event.kind) {
      case "scope_start":
        // Nouvelle tentative ou régénération : on repart d'un fil vide.
        scope.items = [];
        scope.explicit = true;
        scope.state = "running";
        scope.title = event.title || scope.title;
        scope.regeneration = Boolean(event.regeneration);
        scope.startedAt = at;
        scope.endedAt = null;
        break;
      case "scope_end":
        scope.state = event.ok === false ? "error" : "done";
        scope.endedAt = at;
        scope.items = scope.items.map((item) =>
          item.type !== "text" && item.state === "running" ? { ...item, state: "done" as const } : item,
        );
        if (event.ok === false && event.message) {
          scope.items.push({ type: "status", key: "", message: event.message, state: "error" });
        }
        break;
      case "text": {
        if (!event.text) break;
        const last = scope.items[scope.items.length - 1];
        if (last?.type === "text") scope.items[scope.items.length - 1] = { type: "text", text: last.text + event.text };
        else scope.items.push({ type: "text", text: event.text });
        break;
      }
      case "tool_start":
        scope.items.push({
          type: "tool",
          id: event.id ?? "",
          name: event.name ?? "outil",
          input: event.input ?? {},
          state: "running",
          summary: "",
        });
        break;
      case "tool_end": {
        const index = scope.items.findLastIndex((item) => item.type === "tool" && item.id === event.id);
        const found = scope.items[index];
        if (found?.type === "tool") {
          scope.items[index] = { ...found, state: event.ok === false ? "error" : "done", summary: event.summary ?? "" };
        }
        break;
      }
      case "status": {
        if (!event.message) break;
        const item: ActivityItem = {
          type: "status",
          key: event.key ?? "",
          message: event.message,
          state: event.state === "running" ? "running" : "done",
        };
        const index = item.key
          ? scope.items.findIndex((existing) => existing.type === "status" && existing.key === item.key)
          : -1;
        if (index >= 0) scope.items[index] = item;
        else scope.items.push(item);
        break;
      }
      default:
        break;
    }
    if (!scope.explicit) {
      // Préparation, relecture : en cours tant qu'une de leurs lignes l'est.
      scope.state = scope.items.some((item) => item.type !== "text" && item.state === "running") ? "running" : "done";
      scope.endedAt = at;
    }
  }
  return { scopes, order, events: state.events + events.length };
}

/** Phrase courte décrivant un appel d'outil, à la manière d'un journal d'actions. */
export function toolLabel(name: string, input: Record<string, unknown>): string {
  const text = (key: string): string => (typeof input[key] === "string" ? (input[key] as string) : "");
  const count = (key: string): number => (typeof input[key] === "number" ? (input[key] as number) : 0);
  switch (name) {
    case "list_dir":
      return `Parcourt ${text("path") && text("path") !== "." ? text("path") : "la racine du dépôt"}`;
    case "read_file": {
      const start = count("start_line");
      const end = count("end_line");
      const lines = end > 0 ? ` (lignes ${start || 1} à ${end})` : start > 1 ? ` (à partir de la ligne ${start})` : "";
      return `Lit ${text("path") || "un fichier"}${lines}`;
    }
    case "read_files": {
      const requests = Array.isArray(input["requests"]) ? (input["requests"] as unknown[]) : [];
      const paths = requests
        .map((request) => (request && typeof request === "object" ? (request as Record<string, unknown>)["path"] : null))
        .filter((path): path is string => typeof path === "string");
      if (paths.length === 1) return `Lit ${paths[0]}`;
      return `Lit ${requests.length} fichiers${paths.length ? ` : ${paths.slice(0, 3).join(", ")}${paths.length > 3 ? "…" : ""}` : ""}`;
    }
    case "find_files":
      return `Cherche les fichiers ${text("glob")}`;
    case "read_sections": {
      const ids = Array.isArray(input["section_ids"]) ? (input["section_ids"] as unknown[]).map(String) : [];
      return ids.length ? `Relit ${ids.length > 1 ? "les sections" : "la section"} ${ids.slice(0, 3).join(", ")}${ids.length > 3 ? "…" : ""}` : "Relit toute la spécification";
    }
    case "search_spec":
      return `Cherche « ${text("pattern")} » dans la spécification`;
    case "edit_section":
      return `Corrige un passage de ${text("section_id")}`;
    case "rewrite_section":
      return `Fait réécrire ${text("section_id")} par l'agent rédacteur`;
    case "search_code":
      return `Cherche « ${text("pattern")} »${text("glob") ? ` dans ${text("glob")}` : ""}`;
    case "file_symbols":
      return `Consulte les symboles de ${text("path")}`;
    default:
      return name;
  }
}

/** Ce que le fil est en train de faire, en une ligne (pour la liste des fils). */
export function currentAction(scope: ActivityScope): string {
  const last = scope.items[scope.items.length - 1];
  if (!last) return scope.state === "running" ? "Démarre…" : "";
  if (scope.state === "error") return "Échec";
  if (last.type === "tool") return toolLabel(last.name, last.input);
  if (last.type === "status") return last.message;
  return scope.state === "running" ? "Rédige…" : `${countWords(scopeText(scope))} mots`;
}

export function scopeText(scope: ActivityScope): string {
  return scope.items.map((item) => (item.type === "text" ? item.text : "")).join("");
}

function countWords(text: string): number {
  return text.split(/\s+/).filter(Boolean).length;
}

export type ItemGroup =
  | { type: "text"; text: string; key: string }
  | { type: "status"; item: Extract<ActivityItem, { type: "status" }>; key: string }
  | { type: "tools"; tools: Extract<ActivityItem, { type: "tool" }>[]; key: string };

/** Regroupe les appels d'outils consécutifs : ils s'affichent repliés en un seul bloc. */
export function groupItems(items: ActivityItem[]): ItemGroup[] {
  const groups: ItemGroup[] = [];
  items.forEach((item, index) => {
    const last = groups[groups.length - 1];
    if (item.type === "tool") {
      if (last?.type === "tools") last.tools.push(item);
      else groups.push({ type: "tools", tools: [item], key: `tools-${index}` });
    } else if (item.type === "text") {
      groups.push({ type: "text", text: item.text, key: `text-${index}` });
    } else {
      groups.push({ type: "status", item, key: `status-${index}` });
    }
  });
  return groups;
}
