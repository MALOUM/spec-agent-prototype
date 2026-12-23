import { Sparkles } from "lucide-react";
import { type FormEvent, useState } from "react";

import { Button, Dialog, ErrorNotice, Field, Textarea } from "../../../components/ui";
import type { RefineScope } from "../types";

export interface RefineTarget {
  scope: RefineScope;
  epicId: string;
  storyId: string;
  /** Titre de l'epic ou de la story visée ; vide pour un nouvel epic. */
  label: string;
}

const TEXTS: Record<RefineScope, { title: string; hint: string; placeholder: string }> = {
  story: {
    title: "Affiner la story",
    hint: "L'agent relit le document et modifie cette story. Il peut la découper en plusieurs.",
    placeholder: "Par exemple : découpe en deux stories, une pour la carte et une pour le virement.",
  },
  epic: {
    title: "Affiner l'epic",
    hint: "L'agent reprend l'epic et toutes ses stories avec votre demande.",
    placeholder: "Par exemple : ajoute les cas d'erreur et une story pour l'administrateur.",
  },
  new_epic: {
    title: "Demander un epic à l'agent",
    hint: "L'agent rédige un nouvel epic et ses stories à partir du document.",
    placeholder: "Par exemple : un epic sur la sécurité des comptes (connexion, mot de passe oublié).",
  },
};

export function RefineDialog({
  target,
  onClose,
  onSubmit,
}: {
  target: RefineTarget | null;
  onClose: () => void;
  onSubmit: (target: RefineTarget, instruction: string) => Promise<void>;
}) {
  const [instruction, setInstruction] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const texts = TEXTS[target?.scope ?? "story"];

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!target || !instruction.trim()) return;
    setPending(true);
    setError(null);
    try {
      await onSubmit(target, instruction.trim());
      setInstruction("");
      onClose();
    } catch (cause) {
      setError(cause);
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog
      open={target !== null}
      onClose={onClose}
      title={texts.title}
      description={target?.label ? `« ${target.label} »` : undefined}
    >
      <form onSubmit={(event) => void submit(event)} className="space-y-4">
        <Field label="Votre demande" hint={texts.hint}>
          {(props) => (
            <Textarea
              {...props}
              rows={4}
              value={instruction}
              maxLength={2000}
              onChange={(event) => setInstruction(event.target.value)}
              placeholder={texts.placeholder}
              autoFocus
              required
            />
          )}
        </Field>
        {error !== null && <ErrorNotice error={error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Annuler</Button>
          <Button type="submit" variant="primary" loading={pending} disabled={!instruction.trim()} icon={<Sparkles className="size-4" aria-hidden />}>
            Lancer l'agent
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
