import {
  ChevronRight,
  CircleCheck,
  CircleDashed,
  CircleX,
  FileSearch,
  FileText,
  FolderTree,
  LoaderCircle,
  PenLine,
  Radio,
  Search,
  Shapes,
} from "lucide-react";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";

import {
  type ActivityItem,
  type ActivityScope,
  type ActivityState,
  CHAT_PREFIX,
  currentAction,
  END,
  groupItems,
  type ItemState,
  PREP,
  REVIEW,
  toolLabel,
} from "../lib/activity";
import type { Citation } from "../lib/citations";
import { cn } from "../lib/cn";
import { Markdown } from "./Markdown";
import { Card, CardHeader } from "./ui";

type Tool = Extract<ActivityItem, { type: "tool" }>;

function StateIcon({ state, className }: { state: ItemState | "waiting"; className?: string }) {
  const size = cn("size-4 shrink-0", className);
  if (state === "running") return <LoaderCircle className={cn(size, "animate-spin text-info")} aria-hidden />;
  if (state === "done") return <CircleCheck className={cn(size, "text-ok")} aria-hidden />;
  if (state === "error") return <CircleX className={cn(size, "text-bad")} aria-hidden />;
  return <CircleDashed className={cn(size, "text-faint")} aria-hidden />;
}

function ToolIcon({ name }: { name: string }) {
  const className = "size-3.5 shrink-0 text-faint";
  if (name === "list_dir") return <FolderTree className={className} aria-hidden />;
  if (name === "search_code" || name === "find_files") return <Search className={className} aria-hidden />;
  if (name === "file_symbols") return <Shapes className={className} aria-hidden />;
  if (name === "edit_section" || name === "rewrite_section") return <PenLine className={className} aria-hidden />;
  if (name === "search_spec") return <Search className={className} aria-hidden />;
  if (name === "read_file" || name === "read_files") return <FileText className={className} aria-hidden />;
  return <FileSearch className={className} aria-hidden />;
}

/** Appels d'outils consécutifs, repliés en une ligne comme les étapes de travail d'un assistant. */
export function ToolGroup({ tools }: { tools: Tool[] }) {
  const [open, setOpen] = useState(false);
  const last = tools[tools.length - 1];
  if (!last) return null;
  const running = tools.some((tool) => tool.state === "running");
  const failed = tools.filter((tool) => tool.state === "error").length;
  const summary = running
    ? toolLabel(last.name, last.input)
    : tools.length === 1
      ? toolLabel(last.name, last.input)
      : `${tools.length} actions`;

  return (
    <div className="my-3 rounded-xl border border-line bg-raised/40 text-sm">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-2 px-3 py-2 text-left text-muted hover:text-ink"
      >
        <ChevronRight className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-90")} aria-hidden />
        <span className={cn("min-w-0 flex-1 truncate", running && "text-shimmer")}>{summary}</span>
        {failed > 0 && <span className="shrink-0 text-xs text-bad">{failed} en erreur</span>}
        <StateIcon state={running ? "running" : "done"} className="size-3.5" />
      </button>
      {open && (
        <ul className="space-y-1.5 border-t border-line px-3 py-2.5">
          {tools.map((tool, index) => (
            <li key={`${tool.id}-${index}`} className="flex items-start gap-2">
              <span className="mt-0.5">
                <ToolIcon name={tool.name} />
              </span>
              <span className="min-w-0 flex-1 break-words text-ink">{toolLabel(tool.name, tool.input)}</span>
              <span className={cn("shrink-0 text-xs", tool.state === "error" ? "text-bad" : "text-faint")}>
                {tool.state === "running" ? "en cours" : tool.summary}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Le fil d'un sujet : texte qui s'écrit, actions repliées, étapes intermédiaires. */
export function ScopeStream({
  scope,
  compact,
  onCitation,
}: {
  scope: ActivityScope;
  compact?: boolean;
  onCitation?: (citation: Citation) => void;
}) {
  const groups = useMemo(() => groupItems(scope.items), [scope.items]);
  const running = scope.state === "running";
  const lastText = groups.findLastIndex((group) => group.type === "text");

  if (groups.length === 0) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted">
        <StateIcon state={running ? "running" : "done"} />
        {running ? "L'agent démarre…" : "Rien à afficher."}
      </p>
    );
  }
  return (
    <div className={cn(compact && "text-[0.95em]")}>
      {groups.map((group, index) => {
        if (group.type === "tools") return <ToolGroup key={group.key} tools={group.tools} />;
        if (group.type === "status") {
          return (
            <p key={group.key} className="my-2 flex items-start gap-2 text-sm">
              <StateIcon state={group.item.state} className="mt-0.5" />
              <span className={cn("min-w-0 break-words", group.item.state === "error" ? "text-bad" : "text-muted")}>
                {group.item.message}
              </span>
            </p>
          );
        }
        return (
          <Markdown key={group.key} markdown={group.text} streaming={running && index === lastText} onCitation={onCitation} />
        );
      })}
    </div>
  );
}

interface Entry {
  id: string;
  title: string;
  scope: ActivityScope | null;
}

function entryState(entry: Entry): ItemState | "waiting" {
  return entry.scope ? entry.scope.state : "waiting";
}

/**
 * Panneau « en direct » de l'écran de suivi. Les sections sont rédigées en parallèle : la liste
 * de gauche montre ce que fait chacune en une ligne, le volet de droite déroule celle qui est
 * choisie. Tant que l'utilisateur n'a rien choisi, le volet suit la section la plus récente.
 */
export function LiveActivity({
  activity,
  sections,
  active,
  finishedTitle = "Déroulé du run",
  finishedDescription = "Ce que l'agent a écrit et consulté pendant ce run.",
}: {
  activity: ActivityState;
  sections: { id: string; title: string }[];
  active: boolean;
  /** Titre et phrase affichés une fois le travail terminé (autres applications du portail). */
  finishedTitle?: string;
  finishedDescription?: string;
}) {
  const [picked, setPicked] = useState<string | null>(null);
  const pane = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  const entries = useMemo<Entry[]>(() => {
    const scope = (id: string) => activity.scopes[id] ?? null;
    const list: Entry[] = [];
    if (scope(PREP)) list.push({ id: PREP, title: "Préparation", scope: scope(PREP) });
    const known = new Set(sections.map((section) => section.id));
    for (const section of sections) list.push({ id: section.id, title: section.title, scope: scope(section.id) });
    // Fils de sections absentes du plan connu (plan pas encore chargé).
    for (const id of activity.order) {
      const extra = scope(id);
      if (extra && ![PREP, REVIEW, END].includes(id) && !known.has(id) && !id.startsWith(CHAT_PREFIX)) list.push({ id, title: extra.title, scope: extra });
    }
    if (scope(REVIEW)) list.push({ id: REVIEW, title: "Relecture automatique", scope: scope(REVIEW) });
    if (scope(END)) list.push({ id: END, title: "Assemblage", scope: scope(END) });
    return list;
  }, [activity, sections]);

  // Suivi automatique : le dernier fil en cours, sinon le dernier qui a parlé.
  const automatic = useMemo(() => {
    const started = entries.filter((entry) => entry.scope);
    const running = started.filter((entry) => entry.scope?.state === "running");
    // Run terminé : on ouvre sur la première section plutôt que sur la dernière ligne d'assemblage.
    const fallback = active ? started[started.length - 1] : (started.find((entry) => entry.scope?.explicit) ?? started[0]);
    return (running[running.length - 1] ?? fallback)?.id ?? null;
  }, [entries, active]);
  const selectedId = picked ?? automatic;
  const selected = entries.find((entry) => entry.id === selectedId) ?? null;
  const itemCount = selected?.scope?.items.length ?? 0;
  const textLength = selected?.scope?.items.reduce((sum, item) => sum + (item.type === "text" ? item.text.length : 0), 0) ?? 0;

  // Le volet reste calé en bas pendant l'écriture, sauf si l'utilisateur est remonté lire.
  useEffect(() => {
    const element = pane.current;
    if (element && stick.current) element.scrollTop = element.scrollHeight;
  }, [selectedId, itemCount, textLength]);

  if (entries.every((entry) => !entry.scope) && !active) return null;

  const runningCount = entries.filter((entry) => entry.scope?.state === "running").length;
  let description: ReactNode = finishedDescription;
  if (active) {
    description =
      runningCount > 1
        ? `${runningCount} fils avancent en parallèle. Choisissez celui que vous voulez regarder.`
        : "Le texte s'affiche pendant que l'agent l'écrit, avec les fichiers qu'il consulte.";
  }

  return (
    <Card className="overflow-hidden">
      <CardHeader
        icon={<Radio className={cn("size-5", active && "text-accent")} aria-hidden />}
        title={active ? "En direct" : finishedTitle}
        description={description}
        action={
          picked && active ? (
            <button type="button" onClick={() => setPicked(null)} className="text-sm font-medium text-accent hover:underline">
              Reprendre le suivi automatique
            </button>
          ) : undefined
        }
      />
      <div className="grid grid-cols-[minmax(0,1fr)] lg:grid-cols-[280px_minmax(0,1fr)]">
        <nav aria-label="Fils d'activité" className="min-w-0 border-b border-line lg:border-r lg:border-b-0">
          <ul className="flex gap-1 overflow-x-auto p-2 lg:max-h-[34rem] lg:flex-col lg:overflow-x-visible lg:overflow-y-auto">
            {entries.map((entry) => {
              const state = entryState(entry);
              const current = entry.id === selectedId;
              return (
                <li key={entry.id} className="shrink-0 lg:shrink">
                  <button
                    type="button"
                    disabled={!entry.scope}
                    aria-current={current ? "true" : undefined}
                    onClick={() => {
                      stick.current = true;
                      setPicked(entry.id);
                    }}
                    className={cn(
                      "flex w-56 items-start gap-2.5 rounded-lg px-2.5 py-2 text-left transition-colors lg:w-full",
                      current ? "bg-accent-soft" : entry.scope ? "hover:bg-raised" : "opacity-60",
                    )}
                  >
                    <StateIcon state={state} className="mt-0.5" />
                    <span className="min-w-0 flex-1">
                      <span className={cn("block truncate text-sm font-medium", current && "text-accent")}>{entry.title}</span>
                      <span
                        className={cn(
                          "block truncate text-xs",
                          state === "running" ? "text-shimmer" : state === "error" ? "text-bad" : "text-faint",
                        )}
                      >
                        {entry.scope ? currentAction(entry.scope) || "Terminé" : "En attente"}
                      </span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </nav>
        <div
          ref={pane}
          role="log"
          aria-live="off"
          aria-label={selected ? `Activité : ${selected.title}` : "Activité"}
          onScroll={(event) => {
            const element = event.currentTarget;
            stick.current = element.scrollHeight - element.scrollTop - element.clientHeight < 48;
          }}
          className="max-h-[34rem] min-h-48 min-w-0 overflow-y-auto px-5 py-4 sm:px-7"
        >
          {selected?.scope ? (
            <>
              <p className="mb-3 flex items-center gap-2 text-xs font-medium tracking-wide text-faint uppercase">
                {selected.title}
                {selected.scope.regeneration && <span className="rounded bg-accent-soft px-1.5 py-0.5 text-accent normal-case">régénération</span>}
              </p>
              <ScopeStream scope={selected.scope} />
            </>
          ) : (
            <p className="flex items-center gap-2 text-sm text-muted">
              <LoaderCircle className="size-4 animate-spin text-info" aria-hidden />
              En attente des premières actions de l'agent…
            </p>
          )}
        </div>
      </div>
    </Card>
  );
}
