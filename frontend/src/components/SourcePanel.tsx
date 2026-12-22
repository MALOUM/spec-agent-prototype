import { useQuery } from "@tanstack/react-query";
import { FileCode, X } from "lucide-react";
import { useEffect, useRef } from "react";

import { api } from "../lib/api";
import type { Citation } from "../lib/citations";
import { cn } from "../lib/cn";
import { ErrorNotice, Spinner } from "./ui";

const CONTEXT_LINES = 12;

/** Panneau latéral : le passage du dépôt qu'une citation désigne, lignes citées surlignées. */
export function SourcePanel({ runId, citation, onClose }: { runId: string; citation: Citation; onClose: () => void }) {
  const start = Math.max(1, citation.first - CONTEXT_LINES);
  const end = citation.last + CONTEXT_LINES;
  const query = useQuery({
    queryKey: ["source", runId, citation.path, start, end],
    queryFn: () => api.source(runId, citation.path, start, end),
    staleTime: Infinity,
    retry: false,
  });
  const firstCited = useRef<HTMLTableRowElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    closeButton.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    firstCited.current?.scrollIntoView({ block: "center" });
  }, [query.data]);

  const excerpt = query.data;
  return (
    <>
      <div className="fixed inset-0 z-40 animate-fade bg-slate-950/40 backdrop-blur-[2px]" onClick={onClose} aria-hidden />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={`Source : ${citation.label}`}
        className="fixed inset-y-0 right-0 z-50 flex w-full max-w-3xl animate-slide flex-col border-l border-line bg-surface shadow-pop"
      >
        <header className="flex items-center justify-between gap-4 border-b border-line px-5 py-3.5">
          <div className="flex min-w-0 items-center gap-2.5">
            <FileCode className="size-4 shrink-0 text-faint" aria-hidden />
            <div className="min-w-0">
              <p className="truncate font-mono text-sm font-medium">{citation.path}</p>
              <p className="text-xs text-muted">
                Lignes {citation.first}
                {citation.last > citation.first ? ` à ${citation.last}` : ""}
                {excerpt ? ` sur ${excerpt.total_lines}` : ""}
              </p>
            </div>
          </div>
          <button
            ref={closeButton}
            type="button"
            onClick={onClose}
            aria-label="Fermer le panneau"
            className="grid size-8 shrink-0 place-items-center rounded-lg text-faint hover:bg-raised hover:text-ink"
          >
            <X className="size-4" aria-hidden />
          </button>
        </header>

        <div className="min-h-0 flex-1 overflow-auto">
          {query.isPending && <Spinner label="Lecture du dépôt…" />}
          {query.isError && (
            <div className="p-5">
              <ErrorNotice error={query.error} />
            </div>
          )}
          {excerpt && (
            <table className="w-full border-collapse font-mono text-[12.5px] leading-[1.65]">
              <tbody>
                {excerpt.lines.map((line, index) => {
                  const number = excerpt.first_line + index;
                  const cited = number >= citation.first && number <= citation.last;
                  return (
                    <tr
                      key={number}
                      ref={number === citation.first ? firstCited : undefined}
                      className={cn(cited && "bg-accent-soft")}
                    >
                      <td
                        className={cn(
                          "w-px border-r px-3 text-right align-top whitespace-nowrap select-none tabular-nums",
                          cited ? "border-accent text-accent" : "border-line text-faint",
                        )}
                      >
                        {number}
                      </td>
                      <td className="px-4 break-all whitespace-pre-wrap">{line || " "}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {excerpt && excerpt.lines.length === 0 && (
            <p className="p-5 text-sm text-muted">Ces lignes n'existent pas dans le fichier ({excerpt.total_lines} lignes).</p>
          )}
        </div>
        <footer className="border-t border-line px-5 py-2.5 text-xs text-faint">
          Extrait lu dans l'archive du dépôt analysé, à la version du run. Le code n'est jamais exécuté.
        </footer>
      </aside>
    </>
  );
}
