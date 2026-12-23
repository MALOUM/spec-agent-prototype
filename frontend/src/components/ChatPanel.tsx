import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowUp, Bot, CircleX, MessagesSquare, PenLine, Sparkles, X } from "lucide-react";
import { type FormEvent, type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";

import { type ActivityState, chatScope } from "../lib/activity";
import { api } from "../lib/api";
import type { Citation } from "../lib/citations";
import { cn } from "../lib/cn";
import type { PassageNote } from "../lib/passage";
import type { Chat, ChatMessage } from "../lib/types";
import { ScopeStream, ToolGroup } from "./LiveActivity";
import { Markdown } from "./Markdown";
import { useToast } from "./toast";

const MAX_CHARS = 4000;

function Changes({ message, onOpenSection }: { message: ChatMessage; onOpenSection: (id: string) => void }) {
  if (message.changed_sections.length === 0) return null;
  return (
    <ul className="mt-3 flex flex-wrap gap-2" aria-label="Sections modifiées">
      {message.changed_sections.map((change) => (
        <li key={change.id}>
          <button
            type="button"
            onClick={() => onOpenSection(change.id)}
            className="inline-flex items-center gap-1.5 rounded-full border border-line bg-accent-soft px-2.5 py-1 text-xs font-medium text-accent hover:border-accent"
            title="Afficher la section"
          >
            <PenLine className="size-3.5" aria-hidden />
            {change.title} · v{change.version}
            <span className="font-normal text-muted">{change.how === "rewrite" ? "réécrite" : "corrigée"}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function AgentMessage({
  message,
  onCitation,
  onOpenSection,
}: {
  message: ChatMessage;
  onCitation: (citation: Citation) => void;
  onOpenSection: (id: string) => void;
}) {
  const tools = useMemo(
    () =>
      message.actions.map((action, index) => ({
        type: "tool" as const,
        id: `${message.id}-${index}`,
        name: action.name,
        input: action.input,
        state: action.ok ? ("done" as const) : ("error" as const),
        summary: action.ok ? "" : "en erreur",
      })),
    [message],
  );
  return (
    <div>
      {tools.length > 0 && <ToolGroup tools={tools} />}
      {message.text && <Markdown markdown={message.text} onCitation={onCitation} />}
      {message.status === "failed" && (
        <p className="flex items-start gap-2 rounded-lg bg-bad-soft px-3 py-2 text-sm text-bad">
          <CircleX className="mt-0.5 size-4 shrink-0" aria-hidden />
          <span className="min-w-0 break-words">L'agent n'a pas pu répondre. {message.error}</span>
        </p>
      )}
      <Changes message={message} onOpenSection={onOpenSection} />
    </div>
  );
}

/**
 * Chat d'affinage, ancré à droite de la spécification. L'agent orchestrateur cherche dans le
 * dépôt, répond avec ses références et modifie les sections ; le tour en cours s'écrit en direct.
 */
export function ChatPanel({
  runId,
  chat,
  activity,
  sections,
  notes,
  onRemoveNote,
  onNotesSent,
  onClose,
  onCitation,
  onOpenSection,
}: {
  runId: string;
  chat: Chat | undefined;
  activity: ActivityState;
  sections: { id: string; title: string }[];
  /** Commentaires posés sur des passages de la spec, en attente d'envoi. */
  notes: PassageNote[];
  onRemoveNote: (id: string) => void;
  onNotesSent: () => void;
  onClose: () => void;
  onCitation: (citation: Citation) => void;
  onOpenSection: (id: string) => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState("");
  const list = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  const pendingTurn = chat?.pending_turn ?? "";
  const messages = chat?.messages ?? [];
  const liveScope = pendingTurn ? activity.scopes[chatScope(pendingTurn)] : undefined;

  const send = useMutation({
    mutationFn: (message: string) => api.chatSend(runId, message, notes),
    onSuccess: (data) => {
      setDraft("");
      onNotesSent();
      queryClient.setQueryData(["chat", runId], data);
    },
    onError: (error) => toast.error(error),
  });
  const busy = Boolean(pendingTurn) || send.isPending;

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    const message = draft.trim();
    if ((!message && notes.length === 0) || busy) return;
    send.mutate(message);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  };

  // La conversation reste calée en bas pendant que la réponse s'écrit.
  const liveItems = liveScope?.items.length ?? 0;
  const liveText = liveScope?.items.reduce((sum, item) => sum + (item.type === "text" ? item.text.length : 0), 0) ?? 0;
  useEffect(() => {
    const element = list.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [messages.length, pendingTurn, liveItems, liveText]);

  useEffect(() => {
    input.current?.focus();
  }, []);

  const empty = !draft.trim() && notes.length === 0;
  const firstSection = sections[0]?.title;
  const suggestions = [
    "Où sont gérés les erreurs et les cas limites dans ce dépôt ?",
    firstSection ? `Détaille la section « ${firstSection} » avec un exemple tiré du code.` : "",
    "Vérifie que les sections ne se contredisent pas et corrige si besoin.",
  ].filter(Boolean);

  return (
    <aside
      aria-label="Chat avec l'agent"
      className="fixed inset-y-0 right-0 z-40 flex w-full animate-slide flex-col border-l border-line bg-surface shadow-pop sm:w-[26rem]"
    >
      <header className="flex items-center gap-3 border-b border-line px-4 py-3">
        <span className="grid size-9 place-items-center rounded-xl bg-accent-soft text-accent">
          <Bot className="size-5" aria-hidden />
        </span>
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-semibold">Affiner avec l'agent</h2>
          <p className="truncate text-xs text-muted">Il lit le code et modifie la spec.</p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Fermer le chat"
          className="grid size-8 place-items-center rounded-lg text-muted hover:bg-raised hover:text-ink"
        >
          <X className="size-4" aria-hidden />
        </button>
      </header>

      <div ref={list} role="log" aria-live="polite" aria-label="Conversation" className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-4">
        {messages.length === 0 && (
          <div className="pt-6 text-center">
            <Sparkles className="mx-auto size-6 text-accent" aria-hidden />
            <p className="mt-3 text-sm font-medium">Posez une question ou demandez une modification</p>
            <p className="mx-auto mt-1 max-w-xs text-sm text-muted">
              L'agent explore le dépôt avec ses outils de recherche et de lecture, puis fait évoluer la spécification.
            </p>
            <ul className="mt-5 space-y-2 text-left">
              {suggestions.map((suggestion) => (
                <li key={suggestion}>
                  <button
                    type="button"
                    onClick={() => {
                      setDraft(suggestion);
                      input.current?.focus();
                    }}
                    className="w-full rounded-xl border border-line px-3 py-2 text-left text-sm text-muted hover:border-accent hover:text-ink"
                  >
                    {suggestion}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
        {messages.map((message) =>
          message.role === "user" ? (
            <div key={message.id} className="flex justify-end">
              <div className="max-w-[85%] space-y-2 rounded-2xl rounded-br-md bg-accent-soft px-3.5 py-2 text-sm break-words">
                {message.comments.map((note, index) => (
                  <button
                    key={index}
                    type="button"
                    onClick={() => onOpenSection(note.section_id)}
                    title="Afficher la section"
                    className="block w-full text-left"
                  >
                    <span className="line-clamp-3 border-l-2 border-warn pl-2 text-xs text-muted">{note.quote}</span>
                    <span className="mt-1 block whitespace-pre-wrap">{note.comment}</span>
                  </button>
                ))}
                {message.text && <p className="whitespace-pre-wrap">{message.text}</p>}
              </div>
            </div>
          ) : (
            <AgentMessage key={message.id} message={message} onCitation={onCitation} onOpenSection={onOpenSection} />
          ),
        )}
        {pendingTurn &&
          (liveScope ? (
            <ScopeStream scope={liveScope} onCitation={onCitation} />
          ) : (
            <p className="text-sm text-shimmer">L'agent prend connaissance de la demande…</p>
          ))}
      </div>

      <form onSubmit={submit} className="border-t border-line p-3">
        {notes.length > 0 && (
          <ul aria-label="Commentaires à envoyer" className="mb-2 max-h-48 space-y-1.5 overflow-y-auto">
            {notes.map((note) => (
              <li key={note.id} className="flex items-start gap-2 rounded-xl border border-line bg-canvas px-2.5 py-2 text-xs">
                <button
                  type="button"
                  onClick={() => onOpenSection(note.section_id)}
                  title={`Afficher « ${note.section_title} »`}
                  className="min-w-0 flex-1 text-left"
                >
                  <span className="line-clamp-2 border-l-2 border-warn pl-2 text-muted">{note.quote}</span>
                  <span className="mt-1 line-clamp-3 block text-ink">{note.comment}</span>
                </button>
                <button
                  type="button"
                  onClick={() => onRemoveNote(note.id)}
                  aria-label="Retirer ce commentaire"
                  className="grid size-5 shrink-0 place-items-center rounded-md text-muted hover:bg-raised hover:text-ink"
                >
                  <X className="size-3.5" aria-hidden />
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="flex items-end gap-2 rounded-2xl border border-line bg-canvas px-3 py-2 focus-within:border-accent">
          <label htmlFor="chat-message" className="sr-only">
            Message à l'agent
          </label>
          <textarea
            id="chat-message"
            ref={input}
            value={draft}
            onChange={(event) => setDraft(event.target.value.slice(0, MAX_CHARS))}
            onKeyDown={onKeyDown}
            rows={Math.min(6, Math.max(1, draft.split("\n").length))}
            placeholder={
              busy ? "L'agent répond…" : notes.length > 0 ? "Ajouter un mot (facultatif)…" : "Question ou modification à apporter…"
            }
            className="max-h-40 min-h-6 flex-1 resize-none bg-transparent text-sm leading-6 outline-none placeholder:text-faint"
          />
          <button
            type="submit"
            disabled={busy || empty}
            aria-label="Envoyer"
            className={cn(
              "grid size-8 shrink-0 place-items-center rounded-full transition-colors",
              busy || empty ? "bg-raised text-faint" : "bg-accent text-on-accent hover:bg-accent-strong",
            )}
          >
            <ArrowUp className="size-4" aria-hidden />
          </button>
        </div>
        <p className="mt-1.5 px-1 text-xs text-faint">
          Entrée pour envoyer. Surlignez un passage de la spec pour le commenter.
        </p>
      </form>
    </aside>
  );
}

export function ChatButton({ onClick, busy }: { onClick: () => void; busy: boolean }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="fixed right-5 bottom-5 z-30 inline-flex items-center gap-2 rounded-full bg-accent px-4 py-3 text-sm font-medium text-on-accent shadow-pop hover:bg-accent-strong"
    >
      <MessagesSquare className="size-4" aria-hidden />
      {busy ? "L'agent répond…" : "Affiner avec l'agent"}
    </button>
  );
}
