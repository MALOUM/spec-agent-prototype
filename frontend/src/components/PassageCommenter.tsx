import { MessageSquarePlus, Send, X } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { type Passage, type PassageNote, passageFromRange, rangeOfPassage } from "../lib/passage";
import { Button } from "./ui";

const MAX_COMMENT_CHARS = 4000;
const POPOVER_WIDTH = 352;

interface Draft {
  passage: Passage;
  /** Position de la sélection dans la fenêtre, pour placer le bouton puis la bulle. */
  top: number;
  bottom: number;
  center: number;
}

/** Surligne des passages sans toucher au DOM rendu par React (CSS Custom Highlight API). */
function useHighlight(name: string, root: React.RefObject<HTMLElement | null>, passages: Passage[], version: unknown) {
  useLayoutEffect(() => {
    const element = root.current;
    if (!element || typeof CSS === "undefined" || !("highlights" in CSS) || typeof Highlight === "undefined") return;
    const highlight = CSS.highlights.get(name) ?? new Highlight();
    CSS.highlights.set(name, highlight);
    const ranges = passages.flatMap((passage) => rangeOfPassage(element, passage) ?? []);
    ranges.forEach((range) => highlight.add(range));
    return () => ranges.forEach((range) => highlight.delete(range));
  }, [name, root, passages, version]);
}

/**
 * Entoure le texte d'une section : sélectionner un passage propose de le commenter, et le
 * commentaire part à l'agent du chat (tout de suite, ou regroupé avec d'autres).
 */
export function PassageCommenter({
  sectionId,
  sectionTitle,
  version,
  notes,
  canSend,
  onSend,
  onKeep,
  children,
}: {
  sectionId: string;
  sectionTitle: string;
  /** Change quand le texte de la section change : les surlignages sont alors recalculés. */
  version: unknown;
  /** Commentaires gardés pour un envoi groupé. */
  notes: PassageNote[];
  /** Faux tant que l'agent répond : on ne peut alors que garder le commentaire. */
  canSend: boolean;
  onSend: (note: PassageNote) => void;
  onKeep: (note: PassageNote) => void;
  children: ReactNode;
}) {
  const root = useRef<HTMLDivElement>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [open, setOpen] = useState(false);
  const [comment, setComment] = useState("");
  const [drafts, setDrafts] = useState<Passage[]>([]);

  useHighlight("passage-note", root, notes, version);
  useHighlight("passage-draft", root, drafts, version);

  const close = useCallback(() => {
    setDraft(null);
    setOpen(false);
    setComment("");
    setDrafts([]);
  }, []);

  const readSelection = useCallback(() => {
    if (open) return;
    const selection = window.getSelection();
    const element = root.current;
    if (!selection || selection.isCollapsed || selection.rangeCount === 0 || !element) {
      setDraft(null);
      return;
    }
    const range = selection.getRangeAt(0);
    const passage = passageFromRange(element, range);
    if (!passage) {
      setDraft(null);
      return;
    }
    const box = range.getBoundingClientRect();
    setDraft({ passage, top: box.top, bottom: box.bottom, center: box.left + box.width / 2 });
  }, [open]);

  // Le bouton suit la sélection : il disparaît quand elle est vidée ou que la page défile.
  useEffect(() => {
    if (!draft || open) return;
    const onChange = () => {
      if (window.getSelection()?.isCollapsed) setDraft(null);
    };
    const onScroll = () => setDraft(null);
    document.addEventListener("selectionchange", onChange);
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      document.removeEventListener("selectionchange", onChange);
      window.removeEventListener("scroll", onScroll);
    };
  }, [draft, open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, close]);

  const note = (): PassageNote | null => {
    const text = comment.trim();
    if (!draft || !text) return null;
    return {
      ...draft.passage,
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      section_id: sectionId,
      section_title: sectionTitle,
      comment: text,
    };
  };
  const submit = (now: boolean) => {
    const value = note();
    if (!value) return;
    (now ? onSend : onKeep)(value);
    close();
  };

  const left = draft ? Math.max(8, Math.min(draft.center - POPOVER_WIDTH / 2, window.innerWidth - POPOVER_WIDTH - 8)) : 0;
  const below = draft ? draft.bottom + 260 < window.innerHeight || draft.top < 280 : true;

  return (
    <div ref={root} onMouseUp={readSelection} onKeyUp={readSelection} onTouchEnd={() => setTimeout(readSelection, 0)}>
      {children}
      {draft && !open && (
        <button
          type="button"
          // Le clic ne doit pas vider la sélection avant qu'on l'ait lue.
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => {
            setDrafts([draft.passage]);
            setOpen(true);
          }}
          style={{ top: Math.max(8, draft.top - 42), left: Math.max(8, draft.center - 62) }}
          className="fixed z-30 inline-flex items-center gap-1.5 rounded-full bg-ink px-3 py-1.5 text-xs font-medium text-canvas shadow-pop hover:opacity-90"
        >
          <MessageSquarePlus className="size-3.5" aria-hidden />
          Commenter
        </button>
      )}
      {draft && open && (
        <div
          role="dialog"
          aria-label="Commenter le passage"
          style={{
            left,
            width: Math.min(POPOVER_WIDTH, window.innerWidth - 16),
            ...(below ? { top: Math.min(draft.bottom + 8, window.innerHeight - 270) } : { bottom: window.innerHeight - draft.top + 8 }),
          }}
          className="fixed z-30 rounded-2xl border border-line bg-surface p-3 shadow-pop"
          onMouseUp={(event) => event.stopPropagation()}
          onKeyUp={(event) => event.stopPropagation()}
        >
          <div className="flex items-start gap-2">
            <p className="line-clamp-3 min-w-0 flex-1 border-l-2 border-warn pl-2 text-xs text-muted">{draft.passage.quote}</p>
            <button
              type="button"
              onClick={close}
              aria-label="Annuler le commentaire"
              className="grid size-6 shrink-0 place-items-center rounded-md text-muted hover:bg-raised hover:text-ink"
            >
              <X className="size-3.5" aria-hidden />
            </button>
          </div>
          <label htmlFor={`comment-${sectionId}`} className="sr-only">
            Commentaire pour l'agent
          </label>
          <textarea
            id={`comment-${sectionId}`}
            autoFocus
            rows={3}
            value={comment}
            onChange={(event) => setComment(event.target.value.slice(0, MAX_COMMENT_CHARS))}
            onKeyDown={(event) => {
              if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) submit(canSend);
            }}
            placeholder="Que doit changer l'agent sur ce passage ?"
            className="mt-2 w-full resize-none rounded-xl border border-line bg-canvas px-3 py-2 text-sm outline-none placeholder:text-faint focus:border-accent"
          />
          <div className="mt-2 flex items-center justify-end gap-2">
            <Button size="sm" variant="ghost" disabled={!comment.trim()} onClick={() => submit(false)}>
              Garder pour plus tard
            </Button>
            <Button
              size="sm"
              variant="primary"
              disabled={!comment.trim() || !canSend}
              title={canSend ? undefined : "L'agent répond déjà : gardez le commentaire pour l'envoyer ensuite."}
              onClick={() => submit(true)}
              icon={<Send className="size-3.5" aria-hidden />}
            >
              Envoyer à l'agent
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
