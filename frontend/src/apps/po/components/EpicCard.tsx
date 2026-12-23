import { ArrowDown, ArrowUp, Plus, Sparkles, Trash2 } from "lucide-react";

import { Badge, Button, Card, Field, Input, Textarea } from "../../../components/ui";
import { cn } from "../../../lib/cn";
import { plural } from "../../../lib/format";
import { move, newStory } from "../backlog";
import type { Epic, Story } from "../types";
import { JiraBadge, StoryCard } from "./StoryCard";

interface Props {
  epic: Epic;
  index: number;
  count: number;
  disabled: boolean;
  changed: Set<string>;
  onChange: (epic: Epic) => void;
  onRemove: () => void;
  onMove: (delta: -1 | 1) => void;
  onRefine: () => void;
  onRefineStory: (story: Story) => void;
}

export function EpicCard({ epic, index, count, disabled, changed, onChange, onRemove, onMove, onRefine, onRefineStory }: Props) {
  const points = epic.stories.reduce((sum, story) => sum + (story.points ?? 0), 0);
  const setStories = (stories: Story[]) => onChange({ ...epic, stories });
  const highlighted = changed.has(epic.id);

  return (
    <Card className={cn(highlighted && "border-accent/60 ring-2 ring-accent/20")}>
      <fieldset disabled={disabled} className="space-y-4 border-b border-line p-5">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="accent">Epic {index + 1}</Badge>
          <JiraBadge link={epic.jira} />
          {highlighted && <Badge tone="accent">Modifié par l'agent</Badge>}
          <span className="text-sm text-muted">
            {plural(epic.stories.length, "story", "stories")}
            {points > 0 && ` · ${points} points`}
          </span>
          <div className="ml-auto flex items-center gap-1">
            <Button size="sm" icon={<Sparkles className="size-4" aria-hidden />} onClick={onRefine}>
              Affiner avec l'agent
            </Button>
            <Button size="sm" variant="ghost" aria-label="Monter l'epic" disabled={index === 0} icon={<ArrowUp className="size-4" aria-hidden />} onClick={() => onMove(-1)} />
            <Button size="sm" variant="ghost" aria-label="Descendre l'epic" disabled={index === count - 1} icon={<ArrowDown className="size-4" aria-hidden />} onClick={() => onMove(1)} />
            <Button size="sm" variant="ghost" className="text-bad" aria-label="Supprimer l'epic" icon={<Trash2 className="size-4" aria-hidden />} onClick={onRemove} />
          </div>
        </div>
        <Field label="Titre de l'epic">
          {(props) => (
            <Input
              {...props}
              value={epic.title}
              maxLength={200}
              onChange={(event) => onChange({ ...epic, title: event.target.value })}
              className="text-[15px] font-semibold"
            />
          )}
        </Field>
        <Field label="Description">
          {(props) => (
            <Textarea
              {...props}
              rows={3}
              value={epic.description}
              maxLength={4000}
              onChange={(event) => onChange({ ...epic, description: event.target.value })}
            />
          )}
        </Field>
      </fieldset>

      <div className="space-y-2 p-4">
        {epic.stories.length === 0 && <p className="px-1 text-sm text-muted">Aucune story dans cet epic.</p>}
        <ul className="space-y-2">
          {epic.stories.map((story, position) => (
            <StoryCard
              key={story.id}
              story={story}
              index={position}
              count={epic.stories.length}
              disabled={disabled}
              highlighted={changed.has(story.id)}
              onChange={(next) => setStories(epic.stories.map((item) => (item.id === story.id ? next : item)))}
              onRemove={() => setStories(epic.stories.filter((item) => item.id !== story.id))}
              onMove={(delta) => setStories(move(epic.stories, position, delta))}
              onRefine={() => onRefineStory(story)}
            />
          ))}
        </ul>
        <Button
          variant="ghost"
          size="sm"
          disabled={disabled || epic.stories.length >= 60}
          icon={<Plus className="size-4" aria-hidden />}
          onClick={() => setStories([...epic.stories, newStory()])}
        >
          Ajouter une story
        </Button>
      </div>
    </Card>
  );
}
