import { ArrowDown, ArrowUp, ChevronDown, ChevronRight, Plus, Sparkles, Trash2, X } from "lucide-react";
import { useState } from "react";

import { Badge, Button, ExternalLink, Field, Input, Select } from "../../../components/ui";
import { cn } from "../../../lib/cn";
import { POINTS, PRIORITY_LABELS, storySentence } from "../backlog";
import type { Priority, Story } from "../types";

const PRIORITY_TONES = { high: "bad", medium: "warn", low: "neutral" } as const;

export function JiraBadge({ link }: { link: Story["jira"] }) {
  if (!link) return null;
  return link.url ? (
    <ExternalLink href={link.url} className="text-xs font-medium">
      {link.key}
    </ExternalLink>
  ) : (
    <Badge tone="info">{link.key}</Badge>
  );
}

interface Props {
  story: Story;
  index: number;
  count: number;
  disabled: boolean;
  highlighted: boolean;
  onChange: (story: Story) => void;
  onRemove: () => void;
  onMove: (delta: -1 | 1) => void;
  onRefine: () => void;
}

export function StoryCard({ story, index, count, disabled, highlighted, onChange, onRemove, onMove, onRefine }: Props) {
  // Une story créée à l'instant s'ouvre directement, prête à être remplie.
  const [open, setOpen] = useState(!story.title && !story.i_want);
  const set = <K extends keyof Story>(key: K, value: Story[K]) => onChange({ ...story, [key]: value });
  const criteria = story.acceptance_criteria;
  const label = story.title.trim() || "Story sans titre";

  return (
    <li
      className={cn(
        "rounded-xl border bg-surface transition-shadow",
        highlighted ? "border-accent/60 ring-2 ring-accent/20" : "border-line",
      )}
    >
      <div className="flex items-start gap-2 px-3 py-2.5">
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          aria-expanded={open}
          aria-label={open ? `Replier la story ${label}` : `Modifier la story ${label}`}
          className="mt-0.5 grid size-6 shrink-0 place-items-center rounded-md text-faint hover:bg-raised hover:text-ink"
        >
          {open ? <ChevronDown className="size-4" aria-hidden /> : <ChevronRight className="size-4" aria-hidden />}
        </button>
        <button type="button" onClick={() => setOpen((value) => !value)} className="min-w-0 flex-1 text-left" tabIndex={-1}>
          <p className={cn("font-medium", !story.title.trim() && "text-faint")}>{label}</p>
          {!open && <p className="mt-0.5 line-clamp-2 text-sm text-muted">{storySentence(story)}</p>}
        </button>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
          <JiraBadge link={story.jira} />
          {highlighted && <Badge tone="accent">Modifiée par l'agent</Badge>}
          <Badge tone={PRIORITY_TONES[story.priority]}>{PRIORITY_LABELS[story.priority]}</Badge>
          <Badge title="Estimation en points">{story.points === null ? "–" : `${story.points} pts`}</Badge>
          {criteria.length > 0 && <Badge title="Critères d'acceptation">{criteria.length} crit.</Badge>}
        </div>
      </div>

      {open && (
        <fieldset disabled={disabled} className="space-y-4 border-t border-line px-4 py-4">
          <Field label="Titre">
            {(props) => <Input {...props} value={story.title} maxLength={200} onChange={(event) => set("title", event.target.value)} />}
          </Field>
          <div className="grid gap-4 md:grid-cols-3">
            <Field label="En tant que">
              {(props) => <Input {...props} value={story.as_a} maxLength={200} onChange={(event) => set("as_a", event.target.value)} />}
            </Field>
            <Field label="Je veux">
              {(props) => <Input {...props} value={story.i_want} maxLength={600} onChange={(event) => set("i_want", event.target.value)} />}
            </Field>
            <Field label="Afin de">
              {(props) => <Input {...props} value={story.so_that} maxLength={600} onChange={(event) => set("so_that", event.target.value)} />}
            </Field>
          </div>

          <div>
            <p className="mb-1.5 text-sm font-medium">Critères d'acceptation</p>
            <ul className="space-y-2">
              {criteria.map((text, position) => (
                <li key={position} className="flex items-center gap-2">
                  <Input
                    aria-label={`Critère ${position + 1}`}
                    value={text}
                    maxLength={600}
                    onChange={(event) =>
                      set("acceptance_criteria", criteria.map((item, at) => (at === position ? event.target.value : item)))
                    }
                  />
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={`Supprimer le critère ${position + 1}`}
                    icon={<X className="size-4" aria-hidden />}
                    onClick={() => set("acceptance_criteria", criteria.filter((_, at) => at !== position))}
                  />
                </li>
              ))}
            </ul>
            {criteria.length < 20 && (
              <Button
                variant="ghost"
                size="sm"
                className="mt-2"
                icon={<Plus className="size-4" aria-hidden />}
                onClick={() => set("acceptance_criteria", [...criteria, ""])}
              >
                Ajouter un critère
              </Button>
            )}
          </div>

          <div className="grid gap-4 sm:grid-cols-3">
            <Field label="Priorité">
              {(props) => (
                <Select {...props} value={story.priority} onChange={(event) => set("priority", event.target.value as Priority)}>
                  {Object.entries(PRIORITY_LABELS).map(([value, text]) => (
                    <option key={value} value={value}>
                      {text}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Estimation (points)">
              {(props) => (
                <Select
                  {...props}
                  value={story.points ?? ""}
                  onChange={(event) => set("points", event.target.value ? Number(event.target.value) : null)}
                >
                  <option value="">Non estimée</option>
                  {POINTS.map((value) => (
                    <option key={value} value={value}>
                      {value}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Source dans le document">
              {(props) => <Input {...props} value={story.source} maxLength={200} onChange={(event) => set("source", event.target.value)} />}
            </Field>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" icon={<Sparkles className="size-4" aria-hidden />} onClick={onRefine}>
              Affiner avec l'agent
            </Button>
            <Button size="sm" variant="ghost" aria-label="Monter la story" disabled={index === 0} icon={<ArrowUp className="size-4" aria-hidden />} onClick={() => onMove(-1)} />
            <Button size="sm" variant="ghost" aria-label="Descendre la story" disabled={index === count - 1} icon={<ArrowDown className="size-4" aria-hidden />} onClick={() => onMove(1)} />
            <Button size="sm" variant="ghost" className="ml-auto text-bad" icon={<Trash2 className="size-4" aria-hidden />} onClick={onRemove}>
              Supprimer
            </Button>
          </div>
        </fieldset>
      )}
    </li>
  );
}
