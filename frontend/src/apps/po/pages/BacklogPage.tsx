import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, FileWarning, Plus, RotateCcw, Save, Send, Sparkles, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import { useToast } from "../../../components/toast";
import { Button, Card, Dialog, EmptyState, ErrorNotice, Input, Notice, PageHeader, Spinner, Stat } from "../../../components/ui";
import { formatNumber, formatRelative } from "../../../lib/format";
import { poApi } from "../api";
import { isDirty, move, newEpic, totals } from "../backlog";
import { EpicCard } from "../components/EpicCard";
import { PushDialog } from "../components/PushDialog";
import { RefineDialog, type RefineTarget } from "../components/RefineDialog";
import { StatusBadge } from "../components/StatusBadge";
import { poPath } from "../paths";
import type { Backlog, Epic } from "../types";

interface Draft {
  /** Version du backlog dont ce brouillon est parti. */
  version: number;
  title: string;
  epics: Epic[];
}

function Generating({ backlog }: { backlog: Backlog }) {
  const { phase, done, total } = backlog.progress;
  const text =
    phase === "stories" && total > 0
      ? `Rédaction des user stories : ${done} epic(s) sur ${total}.`
      : "Lecture du document et découpage en epics…";
  return (
    <Card>
      <div className="flex flex-col items-center gap-3 px-6 py-14 text-center" role="status">
        <Spinner label={text} />
        {phase === "stories" && total > 0 && (
          <div className="h-1.5 w-64 max-w-full overflow-hidden rounded-full bg-raised" aria-hidden>
            <div className="h-full rounded-full bg-accent transition-all" style={{ width: `${Math.round((done / total) * 100)}%` }} />
          </div>
        )}
        <p className="max-w-md text-sm text-muted">
          Comptez une à quelques minutes selon la taille du document. Vous pouvez quitter cette page : le backlog vous attendra.
        </p>
      </div>
    </Card>
  );
}

export function BacklogPage() {
  const { backlogId = "" } = useParams();
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const queryKey = useMemo(() => ["po", "backlog", backlogId], [backlogId]);

  const query = useQuery({
    queryKey,
    queryFn: () => poApi.backlog(backlogId),
    refetchInterval: (state) => {
      const data = state.state.data;
      return data?.status === "generating" || data?.refine?.status === "running" ? 2000 : false;
    },
  });
  const backlog = query.data;
  const setBacklog = useCallback(
    (next: Backlog) => {
      queryClient.setQueryData(queryKey, next);
      void queryClient.invalidateQueries({ queryKey: ["po", "backlogs"] });
    },
    [queryClient, queryKey],
  );

  // Le brouillon repart du serveur à chaque nouvelle version (enregistrement, affinage, envoi).
  const [draft, setDraft] = useState<Draft | null>(null);
  if (backlog && backlog.status === "ready" && draft?.version !== backlog.version) {
    setDraft({ version: backlog.version, title: backlog.title, epics: backlog.epics });
  }

  const [target, setTarget] = useState<RefineTarget | null>(null);
  const [pushing, setPushing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [dismissed, setDismissed] = useState(0);

  const dirty = Boolean(backlog && draft && isDirty(draft.title, draft.epics, backlog));
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const save = useMutation({
    mutationFn: (current: Draft) => poApi.save(backlogId, current.title.trim() || "Backlog", current.epics, current.version),
    onSuccess: setBacklog,
    onError: (error) => toast.error(error),
  });
  const retry = useMutation({
    mutationFn: () => poApi.retry(backlogId),
    onSuccess: () => void query.refetch(),
    onError: (error) => toast.error(error),
  });
  const remove = useMutation({
    mutationFn: () => poApi.remove(backlogId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["po", "backlogs"] });
      void navigate(poPath());
    },
    onError: (error) => toast.error(error),
  });

  /** Enregistre les modifications en attente : l'agent et Jira partent toujours de ce qui est enregistré. */
  async function ensureSaved(): Promise<void> {
    if (draft && dirty) await save.mutateAsync(draft);
  }

  async function refine(request: RefineTarget, instruction: string) {
    await ensureSaved();
    setBacklog(
      await poApi.refine(backlogId, {
        scope: request.scope,
        epic_id: request.epicId,
        story_id: request.storyId,
        instruction,
      }),
    );
  }

  async function openPush() {
    try {
      await ensureSaved();
      setPushing(true);
    } catch {
      /* l'erreur d'enregistrement est déjà affichée */
    }
  }

  if (query.isPending) return <Spinner />;
  if (query.isError || !backlog) return <ErrorNotice error={query.error} retry={() => void query.refetch()} />;

  const back = (
    <Link to={poPath()} className="text-muted hover:text-ink">
      ← Backlogs
    </Link>
  );
  const danger = (
    <Button variant="ghost" icon={<Trash2 className="size-4" aria-hidden />} onClick={() => setDeleting(true)}>
      Supprimer
    </Button>
  );
  const deleteDialog = (
    <Dialog
      open={deleting}
      onClose={() => setDeleting(false)}
      title="Supprimer ce backlog ?"
      description="Le backlog et son document sont supprimés du portail. Les tickets déjà créés dans Jira ne sont pas touchés."
    >
      <div className="flex justify-end gap-2">
        <Button onClick={() => setDeleting(false)}>Annuler</Button>
        <Button variant="danger" loading={remove.isPending} onClick={() => remove.mutate()}>
          Supprimer
        </Button>
      </div>
    </Dialog>
  );

  if (backlog.status !== "ready" || !draft) {
    return (
      <>
        <PageHeader
          title={backlog.title}
          description={backlog.document_name || undefined}
          back={back}
          actions={
            <>
              <StatusBadge status={backlog.status} />
              {danger}
            </>
          }
        />
        {backlog.status === "failed" ? (
          <Card>
            <EmptyState
              icon={<FileWarning className="size-6" aria-hidden />}
              title="L'agent n'a pas pu tirer de backlog de ce document"
              description={backlog.error || "La cause n'a pas été enregistrée."}
              action={
                <Button variant="primary" loading={retry.isPending} icon={<RotateCcw className="size-4" aria-hidden />} onClick={() => retry.mutate()}>
                  Relancer
                </Button>
              }
            />
          </Card>
        ) : (
          <Generating backlog={backlog} />
        )}
        {deleteDialog}
      </>
    );
  }

  const refining = backlog.refine?.status === "running";
  const locked = refining || save.isPending;
  const changed = new Set(backlog.refine?.status === "done" && !dirty ? backlog.refine.changed : []);
  const counts = totals(draft.epics);
  const setEpics = (epics: Epic[]) => setDraft({ ...draft, epics });
  const showOutcome = backlog.refine && backlog.refine.status !== "running" && dismissed !== backlog.version;

  return (
    <>
      <PageHeader
        title={
          <Input
            aria-label="Titre du backlog"
            value={draft.title}
            maxLength={160}
            disabled={locked}
            onChange={(event) => setDraft({ ...draft, title: event.target.value })}
            className="h-11 min-w-0 text-xl font-semibold sm:w-[28rem]"
          />
        }
        description={
          <>
            {backlog.document_name || "Document collé"} · {formatNumber(backlog.document_chars)} caractères · créé{" "}
            {formatRelative(backlog.created_at)}
            {backlog.created_by_name && ` par ${backlog.created_by_name}`}
          </>
        }
        back={back}
        actions={
          <>
            <a href={poApi.documentUrl(backlog.id)} className="inline-flex h-10 items-center gap-2 rounded-lg px-3 text-sm font-medium text-muted hover:bg-raised hover:text-ink">
              <Download className="size-4" aria-hidden />
              Document
            </a>
            {danger}
            <Button
              icon={<Save className="size-4" aria-hidden />}
              disabled={!dirty || refining}
              loading={save.isPending}
              onClick={() => save.mutate(draft)}
            >
              {dirty ? "Enregistrer" : "Enregistré"}
            </Button>
            <Button variant="primary" disabled={locked} icon={<Send className="size-4" aria-hidden />} onClick={() => void openPush()}>
              Envoyer dans Jira
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-3 sm:grid-cols-4">
        <Stat label="Epics" value={formatNumber(counts.epics)} />
        <Stat label="User stories" value={formatNumber(counts.stories)} />
        <Stat
          label="Points"
          value={formatNumber(counts.points)}
          hint={counts.unestimated ? `${counts.unestimated} story(s) non estimée(s)` : "toutes estimées"}
        />
        <Stat
          label="Dans Jira"
          value={`${counts.pushed}/${counts.items}`}
          hint={backlog.jira_project_key ? `projet ${backlog.jira_project_key}` : "pas encore envoyé"}
          tone={counts.pushed > 0 && counts.pushed === counts.items ? "ok" : undefined}
        />
      </div>

      <div className="space-y-4">
        {backlog.document_truncated && (
          <Notice tone="warn" title="Document très long">
            Seul le début du document (400 000 caractères) a été lu par l'agent. Vérifiez que la fin est couverte.
          </Notice>
        )}
        {refining && (
          <Notice tone="info" title="L'agent affine le backlog…">
            « {backlog.refine?.instruction} » Le backlog est verrouillé le temps qu'il termine.
          </Notice>
        )}
        {showOutcome && backlog.refine?.status === "done" && (
          <Notice
            tone="ok"
            title="L'agent a terminé"
            action={
              <Button size="sm" onClick={() => setDismissed(backlog.version)}>
                OK
              </Button>
            }
          >
            Ce qu'il a modifié est encadré ci-dessous. Demande : « {backlog.refine.instruction} »
          </Notice>
        )}
        {showOutcome && backlog.refine?.status === "failed" && (
          <Notice
            tone="bad"
            title="L'agent n'a pas pu affiner le backlog"
            action={
              <Button size="sm" onClick={() => setDismissed(backlog.version)}>
                OK
              </Button>
            }
          >
            {backlog.refine.error} Le backlog n'a pas été modifié.
          </Notice>
        )}

        {draft.epics.length === 0 && (
          <Card>
            <EmptyState title="Backlog vide" description="Ajoutez un epic à la main, ou demandez-en un à l'agent." />
          </Card>
        )}
        {draft.epics.map((epic, index) => (
          <EpicCard
            key={epic.id}
            epic={epic}
            index={index}
            count={draft.epics.length}
            disabled={locked}
            changed={changed}
            onChange={(next) => setEpics(draft.epics.map((item) => (item.id === epic.id ? next : item)))}
            onRemove={() => setEpics(draft.epics.filter((item) => item.id !== epic.id))}
            onMove={(delta) => setEpics(move(draft.epics, index, delta))}
            onRefine={() => setTarget({ scope: "epic", epicId: epic.id, storyId: "", label: epic.title })}
            onRefineStory={(story) => setTarget({ scope: "story", epicId: epic.id, storyId: story.id, label: story.title })}
          />
        ))}

        <div className="flex flex-wrap gap-2">
          <Button disabled={locked || draft.epics.length >= 40} icon={<Plus className="size-4" aria-hidden />} onClick={() => setEpics([...draft.epics, newEpic()])}>
            Ajouter un epic
          </Button>
          <Button
            disabled={locked || draft.epics.length >= 40}
            icon={<Sparkles className="size-4" aria-hidden />}
            onClick={() => setTarget({ scope: "new_epic", epicId: "", storyId: "", label: "" })}
          >
            Demander un epic à l'agent
          </Button>
        </div>
      </div>

      <RefineDialog target={target} onClose={() => setTarget(null)} onSubmit={refine} />
      {pushing && <PushDialog backlog={backlog} open onClose={() => setPushing(false)} onProgress={setBacklog} />}
      {deleteDialog}
    </>
  );
}
