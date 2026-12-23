import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { diffLines } from "diff";
import {
  Activity,
  ArrowLeft,
  Ban,
  BookOpenText,
  ChartNoAxesColumn,
  Download,
  History,
  RefreshCw,
  RotateCw,
  Trash2,
  TriangleAlert,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";

import { specPath } from "../paths";
import { ChatButton, ChatPanel } from "../../../components/ChatPanel";
import { LiveActivity, ScopeStream } from "../../../components/LiveActivity";
import { Markdown } from "../../../components/Markdown";
import { PassageCommenter } from "../../../components/PassageCommenter";
import { SourcePanel } from "../../../components/SourcePanel";
import { isActive, RunStatusBadge, STEP_LABELS, StepIcon } from "../../../components/status";
import { useToast } from "../../../components/toast";
import {
  Badge,
  Button,
  buttonClass,
  Card,
  CardHeader,
  Dialog,
  EmptyState,
  ErrorNotice,
  ExternalLink,
  Field,
  Notice,
  PageHeader,
  Spinner,
  Stat,
  Tabs,
  Textarea,
} from "../../../components/ui";
import { useActivity } from "../../../hooks/useActivity";
import type { PassageNote } from "../../../lib/passage";
import type { ActivityState } from "../../../lib/activity";
import { api, ApiError } from "../../../lib/api";
import type { Citation } from "../../../lib/citations";
import { cn } from "../../../lib/cn";
import { formatCompact, formatCost, formatDateTime, formatDuration, formatNumber, formatRelative, plural } from "../../../lib/format";
import type { Regeneration, RunDetail, Section } from "../../../lib/types";

type Tab = "suivi" | "spec" | "rapport";

const CONTEXT_MODES: Record<string, string> = {
  full: "Dépôt complet dans le contexte, avec cache de prompt",
  index: "Carte du dépôt, puis lecture du code à la demande",
  tools: "Lecture du code à la demande",
};

// -- suivi ------------------------------------------------------------------------

function Progress({ detail, activity, live }: { detail: RunDetail; activity: ActivityState; live: boolean }) {
  const { run, steps, sections } = detail;
  const written = sections.filter((section) => section.written).length;
  return (
    <div className="space-y-5">
      <LiveActivity activity={activity} sections={sections} active={live} />
      <div className="grid gap-5 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <Card>
        <CardHeader title="Étapes" description="L'orchestrateur enchaîne six étapes ; l'écran se met à jour seul." />
        <ol className="p-5">
          {steps.map((step, index) => (
            <li key={step.name} className="relative flex gap-4 pb-6 last:pb-0">
              {index < steps.length - 1 && <span className="absolute top-6 bottom-0 left-[9px] w-px bg-line" aria-hidden />}
              <div className="relative z-10 bg-surface">
                <StepIcon state={step.state} />
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                  <p className={cn("font-medium", step.state === "pending" && "text-muted")}>{step.label}</p>
                  <p className="text-xs text-faint">
                    {STEP_LABELS[step.state]}
                    {step.started_at && ` · ${formatDuration(step.started_at, step.finished_at)}`}
                  </p>
                </div>
                {step.name === "write_sections" && sections.length > 0 && step.state !== "pending" && (
                  <div className="mt-2">
                    <div
                      role="progressbar"
                      aria-label="Sections rédigées"
                      aria-valuemin={0}
                      aria-valuemax={sections.length}
                      aria-valuenow={written}
                      className="h-1.5 overflow-hidden rounded-full bg-line"
                    >
                      <div
                        className="h-full rounded-full bg-accent transition-[width] duration-500"
                        style={{ width: `${(written / sections.length) * 100}%` }}
                      />
                    </div>
                    <p className="mt-1.5 text-xs text-muted">
                      {written} section{written > 1 ? "s" : ""} sur {sections.length}
                    </p>
                  </div>
                )}
                {step.error && <p className="mt-1 text-sm break-words text-bad">{step.error}</p>}
              </div>
            </li>
          ))}
        </ol>
      </Card>

      <div className="space-y-5">
        <Card>
          <CardHeader title="Paramètres" />
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2.5 p-5 text-sm">
            <dt className="text-muted">Dépôt</dt>
            <dd className="truncate font-medium">{run.repo}</dd>
            <dt className="text-muted">Origine</dt>
            <dd>{run.source_kind === "zip" ? "Archive zip" : "GitHub"}</dd>
            {run.ref && (
              <>
                <dt className="text-muted">Référence</dt>
                <dd className="truncate font-mono text-[13px]">{run.ref}</dd>
              </>
            )}
            {run.commit_sha && (
              <>
                <dt className="text-muted">Commit</dt>
                <dd className="font-mono text-[13px]">{run.commit_sha.slice(0, 12)}</dd>
              </>
            )}
            <dt className="text-muted">Template</dt>
            <dd className="truncate">{run.template_name}</dd>
            <dt className="text-muted">Langue</dt>
            <dd className="capitalize">{run.language}</dd>
            {detail.file_count > 0 && (
              <>
                <dt className="text-muted">Fichiers lus</dt>
                <dd>{formatNumber(detail.file_count)}</dd>
              </>
            )}
            {detail.context_mode && (
              <>
                <dt className="text-muted">Lecture</dt>
                <dd>{CONTEXT_MODES[detail.context_mode] ?? detail.context_mode}</dd>
              </>
            )}
            <dt className="text-muted">Lancé</dt>
            <dd>
              {formatDateTime(run.created_at)}
              {run.created_by_name && ` par ${run.created_by_name}`}
            </dd>
            <dt className="text-muted">Durée</dt>
            <dd>{formatDuration(run.created_at, run.finished_at)}</dd>
          </dl>
        </Card>

        {sections.length > 0 && (
          <Card>
            <CardHeader title="Sections" description={`${written} rédigée${written > 1 ? "s" : ""} sur ${sections.length}`} />
            <ul className="space-y-2 p-5 text-sm">
              {sections.map((section) => (
                <li key={section.id} className="flex items-center gap-2.5">
                  <StepIcon state={section.written ? "done" : isActive(run.status) ? "running" : "pending"} />
                  <span className={cn("truncate", !section.written && "text-muted")}>{section.title}</span>
                </li>
              ))}
            </ul>
          </Card>
        )}
      </div>
      </div>
    </div>
  );
}

// -- spécification ----------------------------------------------------------------

function SectionStats({ section }: { section: Section }) {
  const checks = section.checks;
  const invalid = checks.invalid_citations?.length ?? 0;
  const mermaidIssues = checks.mermaid_issues?.length ?? 0;
  const unresolved = section.review?.unresolved.length ?? 0;
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {section.version > 1 && <Badge tone="accent">Version {section.version}</Badge>}
      <Badge title="Citations du code">{plural(checks.citations ?? 0, "citation")}</Badge>
      {invalid > 0 && (
        <Badge tone="bad" title={checks.invalid_citations?.join("\n")}>
          {plural(invalid, "citation invalide", "citations invalides")}
        </Badge>
      )}
      {(checks.uncertainties ?? 0) > 0 && <Badge tone="warn">{plural(checks.uncertainties ?? 0, "incertitude")}</Badge>}
      {mermaidIssues > 0 && (
        <Badge tone="bad" title={checks.mermaid_issues?.join("\n")}>
          {plural(mermaidIssues, "diagramme invalide", "diagrammes invalides")}
        </Badge>
      )}
      {section.review && section.review.edits_applied > 0 && (
        <Badge tone="info" title="Corrections appliquées par la relecture automatique">
          {plural(section.review.edits_applied, "correction")}
        </Badge>
      )}
      {unresolved > 0 && (
        <Badge tone="warn" title={section.review?.unresolved.join("\n")}>
          {plural(unresolved, "point non résolu", "points non résolus")}
        </Badge>
      )}
    </div>
  );
}

function RegenerateDialog({
  runId,
  section,
  onClose,
}: {
  runId: string;
  section: Section;
  onClose: () => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [feedback, setFeedback] = useState("");
  const mutation = useMutation({
    mutationFn: () => api.regenerate(runId, section.id, feedback.trim()),
    onSuccess: () => {
      toast.success(`Régénération de « ${section.title} » lancée.`);
      void queryClient.invalidateQueries({ queryKey: ["run", runId] });
      onClose();
    },
  });
  return (
    <Dialog
      open
      onClose={onClose}
      title={`Régénérer « ${section.title} »`}
      description="Dites ce qui doit changer. L'agent relit le code et réécrit cette section seulement ; la version actuelle reste dans l'historique."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Annuler
          </Button>
          <Button
            variant="primary"
            loading={mutation.isPending}
            disabled={feedback.trim().length === 0}
            onClick={() => mutation.mutate()}
            icon={<RefreshCw className="size-4" aria-hidden />}
          >
            Régénérer
          </Button>
        </>
      }
    >
      <Field label="Votre retour" hint={`${feedback.length} / 4000 caractères`}>
        {(props) => (
          <Textarea
            {...props}
            rows={6}
            maxLength={4000}
            value={feedback}
            onChange={(event) => setFeedback(event.target.value)}
            placeholder="Par exemple : détaille le mécanisme de reprise sur erreur et ajoute un diagramme de séquence."
            autoFocus
          />
        )}
      </Field>
      {mutation.isError && (
        <div className="mt-4">
          <ErrorNotice error={mutation.error} />
        </div>
      )}
    </Dialog>
  );
}

function HistoryDialog({ runId, section, onClose }: { runId: string; section: Section; onClose: () => void }) {
  const query = useQuery({
    queryKey: ["history", runId, section.id, section.version],
    queryFn: () => api.sectionHistory(runId, section.id),
  });
  const [picked, setPicked] = useState(0);
  const versions = query.data ?? [];
  const version = versions[Math.min(picked, Math.max(0, versions.length - 1))];
  const parts = useMemo(
    () => (version ? diffLines(version.markdown, section.markdown) : []),
    [version, section.markdown],
  );
  const added = parts.filter((part) => part.added).reduce((sum, part) => sum + (part.count ?? 0), 0);
  const removed = parts.filter((part) => part.removed).reduce((sum, part) => sum + (part.count ?? 0), 0);

  return (
    <Dialog
      open
      wide
      onClose={onClose}
      title={`Historique de « ${section.title} »`}
      description="Comparaison d'une version précédente avec la version actuelle."
    >
      {query.isPending ? (
        <Spinner />
      ) : query.isError ? (
        <ErrorNotice error={query.error} retry={() => void query.refetch()} />
      ) : versions.length === 0 || !version ? (
        <EmptyState title="Aucune version précédente" description="Cette section n'a été ni corrigée ni régénérée." />
      ) : (
        <>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            {versions.map((item, index) => (
              <button
                key={item.label}
                type="button"
                aria-pressed={index === picked}
                onClick={() => setPicked(index)}
                className={cn(
                  "rounded-full border px-3 py-1 text-[13px] font-medium transition-colors",
                  index === picked ? "border-accent bg-accent-soft text-accent" : "border-line text-muted hover:bg-raised",
                )}
              >
                {item.label}
              </button>
            ))}
            <span className="ml-auto text-xs text-muted">
              <span className="text-ok">+{added}</span> <span className="text-bad">−{removed}</span> lignes par rapport à
              l'actuelle
            </span>
          </div>
          <pre className="max-h-[60vh] overflow-auto rounded-xl border border-line bg-canvas p-3 font-mono text-[12.5px] leading-relaxed">
            {parts.map((part, index) => (
              <span
                key={index}
                className={cn(
                  "block whitespace-pre-wrap",
                  part.added && "bg-ok-soft text-ok",
                  part.removed && "bg-bad-soft text-bad line-through decoration-bad/40",
                )}
              >
                {part.value}
              </span>
            ))}
          </pre>
        </>
      )}
    </Dialog>
  );
}

function SpecView({
  detail,
  regenerating,
  activity,
  live,
  notes,
  canSendNote,
  onSendNote,
  onKeepNote,
}: {
  detail: RunDetail;
  regenerating: Map<string, Regeneration>;
  activity: ActivityState;
  /** Une régénération ou un tour de chat est en cours : une section peut être en train d'être réécrite. */
  live: boolean;
  /** Commentaires posés sur des passages, gardés pour un envoi groupé. */
  notes: PassageNote[];
  canSendNote: boolean;
  onSendNote: (note: PassageNote) => void;
  onKeepNote: (note: PassageNote) => void;
}) {
  const runId = detail.run.id;
  const editable = detail.run.status === "completed";
  const query = useQuery({ queryKey: ["sections", runId], queryFn: () => api.sections(runId) });
  const [citation, setCitation] = useState<Citation | null>(null);
  const [toRegenerate, setToRegenerate] = useState<Section | null>(null);
  const [history, setHistory] = useState<Section | null>(null);
  const closeSource = useCallback(() => setCitation(null), []);

  if (query.isPending) return <Spinner />;
  if (query.isError) return <ErrorNotice error={query.error} retry={() => void query.refetch()} />;
  const sections = query.data;
  if (sections.length === 0) {
    return (
      <Card>
        <EmptyState
          icon={<BookOpenText className="size-6" aria-hidden />}
          title="Rien à lire pour l'instant"
          description="Les sections apparaissent ici dès que la rédaction est terminée."
        />
      </Card>
    );
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[220px_minmax(0,1fr)]">
      <nav aria-label="Sections" className="hidden lg:block">
        <ol className="sticky top-6 space-y-0.5 text-sm">
          {sections.map((section, index) => (
            <li key={section.id}>
              <a
                href={`#section-${section.id}`}
                className="flex gap-2 rounded-lg px-2.5 py-1.5 text-muted transition-colors hover:bg-raised hover:text-ink"
              >
                <span className="text-faint tabular-nums">{index + 1}</span>
                <span className="truncate">{section.title}</span>
              </a>
            </li>
          ))}
        </ol>
      </nav>

      <div className="min-w-0 space-y-5">
        {sections.map((section) => {
          const pending = regenerating.get(section.id);
          const scope = activity.scopes[section.id];
          const liveScope = (pending || live) && scope?.regeneration && scope.state === "running" ? scope : null;
          return (
            <Card key={section.id} className="scroll-mt-6 overflow-hidden">
              <div id={`section-${section.id}`} className="scroll-mt-6" />
              <header className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-5 py-4 sm:px-7">
                <div className="min-w-0">
                  <h2 className="text-lg font-semibold tracking-tight">{section.title}</h2>
                  <div className="mt-2">
                    <SectionStats section={section} />
                  </div>
                </div>
                <div className="flex shrink-0 gap-2">
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setHistory(section)}
                    icon={<History className="size-4" aria-hidden />}
                  >
                    Historique
                  </Button>
                  {editable && (
                    <Button
                      size="sm"
                      loading={Boolean(pending)}
                      onClick={() => setToRegenerate(section)}
                      icon={<RefreshCw className="size-4" aria-hidden />}
                    >
                      {pending ? "Régénération…" : "Régénérer"}
                    </Button>
                  )}
                </div>
              </header>
              <div className={cn("px-5 py-5 transition-opacity sm:px-7", pending && !liveScope && "opacity-50")}>
                {liveScope ? (
                  // Réécriture en cours : le nouveau texte s'affiche pendant que l'agent l'écrit.
                  <ScopeStream scope={liveScope} compact />
                ) : section.markdown.trim() ? (
                  editable ? (
                    <PassageCommenter
                      sectionId={section.id}
                      sectionTitle={section.title}
                      version={section.markdown}
                      notes={notes.filter((note) => note.section_id === section.id)}
                      canSend={canSendNote}
                      onSend={onSendNote}
                      onKeep={onKeepNote}
                    >
                      <Markdown markdown={section.markdown} onCitation={setCitation} />
                    </PassageCommenter>
                  ) : (
                    <Markdown markdown={section.markdown} onCitation={setCitation} />
                  )
                ) : (
                  <p className="text-sm text-muted">Section vide.</p>
                )}
              </div>
              {section.feedback && (
                <footer className="border-t border-line bg-raised/50 px-5 py-3 text-sm text-muted sm:px-7">
                  <span className="font-medium text-ink">Dernier retour pris en compte :</span> {section.feedback}
                </footer>
              )}
            </Card>
          );
        })}
      </div>

      {citation && <SourcePanel runId={runId} citation={citation} onClose={closeSource} />}
      {toRegenerate && <RegenerateDialog runId={runId} section={toRegenerate} onClose={() => setToRegenerate(null)} />}
      {history && <HistoryDialog runId={runId} section={history} onClose={() => setHistory(null)} />}
    </div>
  );
}

// -- rapport ----------------------------------------------------------------------

function Report({ detail }: { detail: RunDetail }) {
  const { run, regenerations } = detail;
  const traces = useQuery({
    queryKey: ["traces", run.id, run.status, regenerations.length],
    queryFn: () => api.traces(run.id),
    staleTime: 15_000,
  });
  const summary = run.summary;
  const totals = summary?.totals;
  const review = summary?.review;
  const index = summary?.index;
  const input = (totals?.input_tokens ?? 0) + (totals?.cache_read_tokens ?? 0) + (totals?.cache_write_tokens ?? 0);

  return (
    <div className="space-y-5">
      {totals ? (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Stat label="Citations" value={formatNumber(totals.citations)} hint="références au code" />
          <Stat
            label="Citations invalides"
            value={formatNumber(totals.invalid_citations)}
            tone={totals.invalid_citations ? "bad" : undefined}
            hint="fichier ou lignes introuvables"
          />
          <Stat
            label="Incertitudes"
            value={formatNumber(totals.uncertainties)}
            tone={totals.uncertainties ? "warn" : undefined}
            hint="signalées par l'agent"
          />
          <Stat label="Diagrammes" value={formatNumber(totals.mermaid_blocks)} hint="blocs Mermaid" />
        </div>
      ) : (
        <Notice tone="info">Le rapport chiffré est disponible une fois le run terminé.</Notice>
      )}

      <div className="grid gap-5 lg:grid-cols-2">
        <Card>
          <CardHeader
            icon={<Activity className="size-5" aria-hidden />}
            title="Traces et coût"
            description="Étapes, agents, outils et appels au modèle du run sont tracés dans Langfuse."
          />
          <div className="p-5">
            {traces.isPending ? (
              <Spinner />
            ) : traces.isError ? (
              <ErrorNotice error={traces.error} retry={() => void traces.refetch()} />
            ) : !traces.data.enabled ? (
              <p className="text-sm text-muted">Langfuse n'est pas configuré sur cette installation.</p>
            ) : (
              <>
                <dl className="grid grid-cols-2 gap-4">
                  <div>
                    <dt className="text-xs font-medium tracking-wide text-faint uppercase">Traces</dt>
                    <dd className="mt-1 text-2xl font-semibold tabular-nums">{formatNumber(traces.data.traces)}</dd>
                  </div>
                  <div>
                    <dt className="text-xs font-medium tracking-wide text-faint uppercase">Coût mesuré</dt>
                    <dd className="mt-1 text-2xl font-semibold tabular-nums">{formatCost(traces.data.total_cost_usd)}</dd>
                  </div>
                </dl>
                <p className="mt-4 flex flex-wrap gap-x-5 gap-y-1 text-sm">
                  {traces.data.trace_url && (
                    <ExternalLink href={traces.data.trace_url}>Ouvrir la trace du run</ExternalLink>
                  )}
                  {traces.data.url && <ExternalLink href={traces.data.url}>Ouvrir la session dans Langfuse</ExternalLink>}
                </p>
              </>
            )}
            {totals && (
              <dl className="mt-5 grid grid-cols-2 gap-x-4 gap-y-2 border-t border-line pt-4 text-sm sm:grid-cols-4">
                <div>
                  <dt className="text-muted">Entrée</dt>
                  <dd className="font-medium tabular-nums">{formatCompact(input)}</dd>
                </div>
                <div>
                  <dt className="text-muted">Lus du cache</dt>
                  <dd className="font-medium tabular-nums">{formatCompact(totals.cache_read_tokens)}</dd>
                </div>
                <div>
                  <dt className="text-muted">Écrits au cache</dt>
                  <dd className="font-medium tabular-nums">{formatCompact(totals.cache_write_tokens)}</dd>
                </div>
                <div>
                  <dt className="text-muted">Sortie</dt>
                  <dd className="font-medium tabular-nums">{formatCompact(totals.output_tokens)}</dd>
                </div>
              </dl>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader title="Relecture automatique" description="Citations confrontées au code, contradictions entre sections." />
          <div className="p-5 text-sm">
            {review ? (
              <dl className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-2">
                <dt className="text-muted">Citations contrôlées</dt>
                <dd className="text-right font-medium tabular-nums">{formatNumber(review.citations_checked)}</dd>
                {Object.entries(review.verdicts).map(([verdict, count]) => (
                  <div key={verdict} className="col-span-2 grid grid-cols-subgrid">
                    <dt className="pl-4 text-muted">dont « {verdict} »</dt>
                    <dd className="text-right tabular-nums">{formatNumber(count)}</dd>
                  </div>
                ))}
                <dt className="text-muted">Plages de lignes recalées</dt>
                <dd className="text-right font-medium tabular-nums">{formatNumber(review.ranges_fixed)}</dd>
                <dt className="text-muted">Contradictions entre sections</dt>
                <dd className="text-right font-medium tabular-nums">{formatNumber(review.contradictions)}</dd>
                <dt className="text-muted">Corrections appliquées</dt>
                <dd className="text-right font-medium tabular-nums">{formatNumber(review.edits_applied)}</dd>
                <dt className="text-muted">Corrections refusées</dt>
                <dd className="text-right font-medium tabular-nums">{formatNumber(review.edits_rejected)}</dd>
              </dl>
            ) : (
              <p className="text-muted">
                {run.status === "completed" ? "La relecture était désactivée pour ce run." : "Pas encore de relecture."}
              </p>
            )}
            {index && (
              <p className="mt-4 border-t border-line pt-4 text-muted">
                Carte du dépôt : {formatNumber(index.files)} fichiers
                {index.symbols !== undefined && `, ${formatNumber(index.symbols)} symboles`}
                {index.roles_reused ? `, ${formatNumber(index.roles_reused)} rôles réutilisés` : ""}.
              </p>
            )}
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader title="Régénérations" description="Demandes de réécriture d'une section après relecture humaine." />
        {regenerations.length === 0 ? (
          <p className="p-5 text-sm text-muted">Aucune régénération demandée.</p>
        ) : (
          <ul className="divide-y divide-line">
            {regenerations.map((item) => (
              <li key={item.id} className="flex flex-wrap items-start justify-between gap-3 px-5 py-3.5">
                <div className="min-w-0">
                  <p className="font-medium">
                    {detail.sections.find((section) => section.id === item.section_id)?.title ?? item.section_id}
                  </p>
                  <p className="mt-0.5 text-sm break-words text-muted">{item.feedback}</p>
                  {item.error && <p className="mt-0.5 text-sm break-words text-bad">{item.error}</p>}
                </div>
                <div className="flex shrink-0 items-center gap-3 text-xs text-faint">
                  <span title={formatDateTime(item.created_at)}>
                    {item.created_by_name ? `${item.created_by_name} · ` : ""}
                    {formatRelative(item.created_at)}
                  </span>
                  <RunStatusBadge status={item.status} />
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

// -- page -------------------------------------------------------------------------

export function RunPage() {
  const { runId = "" } = useParams();
  // Remonté à chaque changement de run : le fil d'activité repart de zéro.
  return <RunView key={runId} runId={runId} />;
}

function RunView({ runId }: { runId: string }) {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [confirmDelete, setConfirmDelete] = useState(false);

  const query = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api.run(runId),
    refetchInterval: (state) => {
      const data = state.state.data;
      if (!data) return false;
      return isActive(data.run.status) || data.regenerations.some((item) => isActive(item.status)) ? 2000 : false;
    },
  });
  const detail = query.data;
  const completed = detail?.run.status === "completed";
  const chatQuery = useQuery({
    queryKey: ["chat", runId],
    queryFn: () => api.chat(runId),
    enabled: completed,
    refetchInterval: (state) => (state.state.data?.pending_turn ? 2000 : false),
  });
  const chatPending = chatQuery.data?.pending_turn ?? "";
  // Ouvert par l'utilisateur, ou d'office quand l'agent est en train de répondre.
  const [chatChoice, setChatChoice] = useState<boolean | null>(null);
  const chatOpen = completed && (chatChoice ?? Boolean(chatPending));
  const [chatCitation, setChatCitation] = useState<Citation | null>(null);
  // Commentaires posés sur des passages de la spec : envoyés seuls, ou gardés puis envoyés ensemble.
  const [notes, setNotes] = useState<PassageNote[]>([]);
  const sendNote = useMutation({
    mutationFn: (note: PassageNote) => api.chatSend(runId, "", [note]),
    onSuccess: (data) => {
      queryClient.setQueryData(["chat", runId], data);
      setChatChoice(true);
    },
    onError: (error) => toast.error(error),
  });
  const keepNote = useCallback(
    (note: PassageNote) => {
      setNotes((current) => [...current, note].slice(-10));
      setChatChoice(true);
    },
    [setNotes],
  );
  const live = Boolean(
    detail &&
      (isActive(detail.run.status) || detail.regenerations.some((item) => isActive(item.status)) || chatPending),
  );
  const activity = useActivity(detail ? runId : "", live);

  const regenerating = useMemo(() => {
    const map = new Map<string, Regeneration>();
    for (const item of detail?.regenerations ?? []) if (isActive(item.status)) map.set(item.section_id, item);
    return map;
  }, [detail?.regenerations]);

  // Le contenu des sections change quand le run se termine ou qu'une régénération aboutit.
  const fingerprint = detail
    ? `${detail.run.status}|${detail.sections.filter((s) => s.written).length}|${detail.regenerations.map((r) => r.status).join(",")}|${chatPending}|${chatQuery.data?.messages.length ?? 0}`
    : "";
  const previous = useRef(fingerprint);
  useEffect(() => {
    if (previous.current && fingerprint && previous.current !== fingerprint) {
      void queryClient.invalidateQueries({ queryKey: ["sections", runId] });
      void queryClient.invalidateQueries({ queryKey: ["history", runId] });
      void queryClient.invalidateQueries({ queryKey: ["run", runId] });
      void queryClient.invalidateQueries({ queryKey: ["runs"] });
    }
    previous.current = fingerprint;
  }, [fingerprint, queryClient, runId]);

  const cancel = useMutation({
    mutationFn: () => api.cancelRun(runId),
    onSuccess: () => {
      toast.success("Annulation demandée.");
      void queryClient.invalidateQueries({ queryKey: ["run", runId] });
    },
    onError: (error) => toast.error(error),
  });
  const retry = useMutation({
    mutationFn: () => api.retryRun(runId),
    onSuccess: () => {
      toast.success("Run relancé : les sections déjà rédigées sont gardées.");
      setParams({ onglet: "suivi" }, { replace: true });
      void queryClient.invalidateQueries({ queryKey: ["run", runId] });
      void queryClient.invalidateQueries({ queryKey: ["runs"] });
    },
    onError: (error) => toast.error(error),
  });
  // Pendant un run, on surveille le worker : sans lui, le run reste « en cours » sans avancer.
  const runActive = Boolean(detail && isActive(detail.run.status));
  const system = useQuery({
    queryKey: ["system"],
    queryFn: api.systemStatus,
    enabled: runActive,
    refetchInterval: runActive ? 15_000 : false,
  });
  const workerDown = runActive && system.data?.services.some((service) => service.name === "worker" && !service.ok);
  const remove = useMutation({
    mutationFn: () => api.deleteRun(runId),
    onSuccess: () => {
      toast.success("Run supprimé.");
      void queryClient.invalidateQueries({ queryKey: ["runs"] });
      void navigate(specPath());
    },
    onError: (error) => toast.error(error),
  });

  const back = (
    <Link to={specPath()} className="inline-flex min-h-6 items-center gap-1.5 text-muted hover:text-ink">
      <ArrowLeft className="size-4" aria-hidden />
      Spécifications
    </Link>
  );

  if (query.isPending) return <Spinner />;
  if (query.isError || !detail) {
    const missing = query.error instanceof ApiError && query.error.status === 404;
    return (
      <>
        <PageHeader back={back} title="Run" />
        {missing ? (
          <Card>
            <EmptyState title="Run introuvable" description="Il a peut-être été supprimé." />
          </Card>
        ) : (
          <ErrorNotice error={query.error} retry={() => void query.refetch()} />
        )}
      </>
    );
  }

  const { run } = detail;
  const active = isActive(run.status);
  const done = run.status === "completed";
  const requested = params.get("onglet");
  const tab: Tab = requested === "suivi" || requested === "spec" || requested === "rapport" ? requested : done ? "spec" : "suivi";
  const written = detail.sections.filter((section) => section.written).length;

  const openSection = (id: string) => {
    setParams({ onglet: "spec" }, { replace: true });
    // L'onglet doit être affiché avant de pouvoir faire défiler jusqu'à la section.
    window.setTimeout(() => document.getElementById(`section-${id}`)?.scrollIntoView({ behavior: "smooth" }), 80);
  };

  return (
    <div className={cn(chatOpen && "xl:pr-[25rem]")}>
      <PageHeader
        back={back}
        title={
          <span className="flex flex-wrap items-center gap-3">
            <span className="break-all">{run.repo}</span>
            <RunStatusBadge status={run.status} />
          </span>
        }
        description={`${run.template_name} · lancé ${formatRelative(run.created_at)}${run.created_by_name ? ` par ${run.created_by_name}` : ""}`}
        actions={
          <>
            {done && (
              <a
                href={api.specDownloadUrl(run.id)}
                download
                className={buttonClass("primary", "md")}
              >
                <Download className="size-4" aria-hidden />
                Télécharger le Markdown
              </a>
            )}
            {active && (
              <Button loading={cancel.isPending} onClick={() => cancel.mutate()} icon={<Ban className="size-4" aria-hidden />}>
                Annuler
              </Button>
            )}
            {(run.status === "failed" || run.status === "cancelled") && (
              <Button
                variant="primary"
                loading={retry.isPending}
                onClick={() => retry.mutate()}
                icon={<RotateCw className="size-4" aria-hidden />}
              >
                Relancer
              </Button>
            )}
            {!active && (
              <Button
                variant="danger"
                onClick={() => setConfirmDelete(true)}
                icon={<Trash2 className="size-4" aria-hidden />}
                aria-label="Supprimer le run"
              >
                Supprimer
              </Button>
            )}
          </>
        }
      />

      {run.status === "failed" && (
        <div className="mb-5">
          <Notice tone="bad" title="Le run a échoué">
            <span className="break-words">
              {run.error || "Aucun détail renvoyé par l'orchestrateur."} « Relancer » reprend le run en gardant les
              sections déjà rédigées.
            </span>
          </Notice>
        </div>
      )}
      {workerDown && (
        <div className="mb-5">
          <Notice tone="warn" title="Aucun worker ne traite ce run">
            Le run reste en attente tant que le worker est arrêté. Il reprendra seul à son redémarrage
            (<code className="font-mono text-xs">docker compose up -d worker</code>).
          </Notice>
        </div>
      )}
      {done && run.summary && (run.summary.totals.citations ?? 0) === 0 && (
        <div className="mb-5">
          <Notice tone="warn" title="Aucune citation dans cette spécification">
            L'agent n'a cité aucun fichier : l'archive ne contenait peut-être pas de code lisible (fichiers trop gros,
            binaires, dossier vide). Vérifiez le dépôt déposé avant de vous fier au texte.
          </Notice>
        </div>
      )}
      {run.status === "cancelled" && (
        <div className="mb-5">
          <Notice tone="warn" title="Run annulé">
            Les sections déjà rédigées restent consultables. « Relancer » reprend le run là où il s'est arrêté.
          </Notice>
        </div>
      )}
      {done && (run.summary?.totals.invalid_citations ?? 0) > 0 && (
        <div className="mb-5">
          <Notice tone="warn" title="Des citations ne correspondent à aucun fichier">
            <span className="inline-flex items-center gap-1.5">
              <TriangleAlert className="size-4" aria-hidden />
              {plural(run.summary?.totals.invalid_citations ?? 0, "citation invalide", "citations invalides")} : elles sont
              signalées sur chaque section concernée.
            </span>
          </Notice>
        </div>
      )}

      <div className="mb-6">
        <Tabs<Tab>
          value={tab}
          onChange={(id) => setParams({ onglet: id }, { replace: true })}
          tabs={[
            { id: "suivi", label: "Suivi", icon: <Activity className="size-4" aria-hidden /> },
            { id: "spec", label: "Spécification", icon: <BookOpenText className="size-4" aria-hidden />, count: written },
            { id: "rapport", label: "Rapport", icon: <ChartNoAxesColumn className="size-4" aria-hidden /> },
          ]}
        />
      </div>

      {tab === "suivi" && <Progress detail={detail} activity={activity} live={active} />}
      {tab === "spec" && (
        <SpecView
          detail={detail}
          regenerating={regenerating}
          activity={activity}
          live={live}
          notes={notes}
          canSendNote={!chatPending && !sendNote.isPending && regenerating.size === 0}
          onSendNote={sendNote.mutate}
          onKeepNote={keepNote}
        />
      )}
      {tab === "rapport" && <Report detail={detail} />}

      <Dialog
        open={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        title="Supprimer ce run ?"
        description="La spécification, son historique et l'archive du dépôt seront effacés. Cette action est définitive."
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmDelete(false)}>
              Conserver
            </Button>
            <Button variant="danger" loading={remove.isPending} onClick={() => remove.mutate()}>
              Supprimer définitivement
            </Button>
          </>
        }
      >
        <p className="text-sm text-muted">
          Run <span className="font-mono text-ink">{run.id}</span> sur <span className="font-medium text-ink">{run.repo}</span>.
        </p>
      </Dialog>

      {done && !chatOpen && <ChatButton onClick={() => setChatChoice(true)} busy={Boolean(chatPending)} />}
      {chatOpen && (
        <ChatPanel
          runId={run.id}
          chat={chatQuery.data}
          activity={activity}
          sections={detail.sections}
          notes={notes}
          onRemoveNote={(id) => setNotes((current) => current.filter((note) => note.id !== id))}
          onNotesSent={() => setNotes([])}
          onClose={() => setChatChoice(false)}
          onCitation={setChatCitation}
          onOpenSection={openSection}
        />
      )}
      {chatCitation && <SourcePanel runId={run.id} citation={chatCitation} onClose={() => setChatCitation(null)} />}
    </div>
  );
}
