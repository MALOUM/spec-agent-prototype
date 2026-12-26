import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Ban, Download, FilePlus2, Send, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import { LiveActivity } from "../../../components/LiveActivity";
import { isActive, RunStatusBadge } from "../../../components/status";
import { useToast } from "../../../components/toast";
import { Badge, Button, Card, CardHeader, ErrorNotice, ExternalLink, Notice, PageHeader, Spinner, Stat, Tabs } from "../../../components/ui";
import { useActivity } from "../../../hooks/useActivity";
import { formatBytes, formatDateTime, formatNumber, plural } from "../../../lib/format";
import { QA_ACTIVITY_BASE, qaApi } from "../api";
import { PushDialog } from "../components/PushDialog";
import { RefineDialog } from "../components/RefineDialog";
import { RequirementsPanel } from "../components/RequirementsPanel";
import { TestsPanel } from "../components/TestsPanel";
import { extractionLabel } from "../labels";
import { qaPath } from "../paths";
import type { CampaignDetail } from "../types";

type Tab = "requirements" | "tests" | "activity" | "documents";

const NO_SECTIONS: { id: string; title: string }[] = [];

function DocumentsTab({ campaign }: { campaign: CampaignDetail }) {
  const readers = campaign.summary?.readers ?? {};
  const scanned = campaign.summary?.ocr_documents ?? [];
  const passages = campaign.summary?.passages ?? 0;
  const situated = campaign.summary?.situated ?? 0;
  return (
    <div className="space-y-6">
      <Card className="overflow-hidden">
        <CardHeader
          title="Documents"
          description={
            passages
              ? `La spécification et les documents de contexte de cette campagne · ${formatNumber(passages)} passages enregistrés pour la recherche${
                  situated ? `, dont ${formatNumber(situated)} situés dans leur document` : ""
                }.`
              : "La spécification et les documents de contexte de cette campagne."
          }
        />
        <ul className="divide-y divide-line">
          {campaign.documents.map((document) => (
            <li key={document.id} className="flex flex-wrap items-center justify-between gap-2 px-5 py-3 text-sm">
              <span className="min-w-0 truncate font-medium">{document.filename}</span>
              <span className="flex flex-wrap items-center gap-2 text-muted">
                {readers[document.filename] === "model" && <Badge tone="neutral">Transcrit par le modèle</Badge>}
                {readers[document.filename] === "docling" && <Badge tone="neutral">Lu par Docling</Badge>}
                {scanned.includes(document.filename) && <Badge tone="warn">Pages numérisées (OCR)</Badge>}
                {formatBytes(document.size)} · {formatDateTime(document.added_at)}
                <Badge tone={document.role === "spec" ? "accent" : "info"}>{document.role === "spec" ? "Spécification" : "Contexte"}</Badge>
              </span>
            </li>
          ))}
        </ul>
      </Card>
      <Card className="overflow-hidden">
        <CardHeader title="Envois dans Jira (Xray)" />
        {campaign.pushes.length === 0 ? (
          <p className="px-5 py-6 text-sm text-muted">Cette campagne n'a pas encore été envoyée.</p>
        ) : (
          <ul className="divide-y divide-line">
            {[...campaign.pushes].reverse().map((push) => (
              <li key={push.id} className="px-5 py-3 text-sm">
                <p className="font-medium">
                  {plural(push.tests.length, "test")} dans {push.project_key}
                  {push.plan && (
                    <>
                      {" · plan "}
                      <ExternalLink href={push.plan.url}>{push.plan.key}</ExternalLink>
                    </>
                  )}
                  {push.execution && (
                    <>
                      {" · exécution "}
                      <ExternalLink href={push.execution.url}>{push.execution.key}</ExternalLink>
                    </>
                  )}
                </p>
                <p className="text-muted">
                  {formatDateTime(push.at)}
                  {push.by_name && ` · ${push.by_name}`}
                </p>
                {push.warnings.map((warning) => (
                  <p key={warning} className="text-warn">
                    {warning}
                  </p>
                ))}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

function CampaignView({ campaignId }: { campaignId: string }) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const toast = useToast();
  const [tab, setTab] = useState<Tab | null>(null);
  const [focus, setFocus] = useState<string | null>(null);
  const [refining, setRefining] = useState(false);
  const [pushing, setPushing] = useState(false);

  const query = useQuery({
    queryKey: ["qa", "campaign", campaignId],
    queryFn: () => qaApi.campaign(campaignId),
    refetchInterval: (state) => {
      const data = state.state.data;
      return data && (isActive(data.status) || data.operations.some((operation) => isActive(operation.status))) ? 2000 : false;
    },
  });
  const campaign = query.data;
  const extracting = campaign ? isActive(campaign.status) : false;
  const operation = campaign?.operations.find((item) => isActive(item.status));
  const busy = extracting || Boolean(operation);
  const ready = campaign?.status === "completed";
  const activity = useActivity(campaignId, busy, QA_ACTIVITY_BASE);

  const requirements = useQuery({
    queryKey: ["qa", "requirements", campaignId],
    queryFn: () => qaApi.requirements(campaignId),
    enabled: ready,
  });
  const tests = useQuery({ queryKey: ["qa", "tests", campaignId], queryFn: () => qaApi.tests(campaignId), enabled: ready });

  // À la fin d'un travail de l'agent : exigences et cas de test relus, et l'écran montre le résultat.
  const wasBusy = useRef(false);
  const lastKind = useRef<string | null>(null);
  useEffect(() => {
    if (operation) lastKind.current = operation.kind;
    if (wasBusy.current && !busy) {
      void client.invalidateQueries({ queryKey: ["qa", "requirements", campaignId] });
      void client.invalidateQueries({ queryKey: ["qa", "tests", campaignId] });
      setTab(lastKind.current === "generate" ? "tests" : "requirements");
      lastKind.current = null;
    }
    wasBusy.current = busy;
  }, [busy, operation, client, campaignId]);

  const cancel = useMutation({
    mutationFn: () => qaApi.cancel(campaignId),
    onSuccess: () => client.invalidateQueries({ queryKey: ["qa", "campaign", campaignId] }),
    onError: (error) => toast.error(error),
  });
  const remove = useMutation({
    mutationFn: () => qaApi.remove(campaignId),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["qa", "campaigns"] });
      void navigate(qaPath());
    },
    onError: (error) => toast.error(error),
  });

  if (query.isPending) return <Spinner />;
  if (query.isError || !campaign) return <ErrorNotice error={query.error} retry={() => void query.refetch()} />;

  const current: Tab = tab ?? (busy || !ready ? "activity" : "requirements");
  const summary = campaign.summary ?? {};
  const failedOperation = campaign.operations.find((item) => item.status === "failed" && item.error);
  const latestOperation = campaign.operations[0];
  const context = campaign.documents.filter((document) => document.role === "context").length;

  return (
    <>
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-3">
            {campaign.name}
            <RunStatusBadge status={operation ? "running" : campaign.status} />
          </span>
        }
        description={
          operation
            ? operation.kind === "generate"
              ? `L'agent écrit les cas de test de ${operation.requirement_ids.join(", ")}.`
              : "L'agent affine les exigences avec les documents de contexte."
            : extracting
              ? "L'agent lit la spécification et en relève les exigences."
              : `Créée le ${formatDateTime(campaign.created_at)}${campaign.created_by_name ? ` par ${campaign.created_by_name}` : ""} · langue : ${campaign.language}`
        }
        back={
          <Link to={qaPath()} className="inline-flex items-center gap-1.5 text-sm text-muted hover:text-ink">
            <ArrowLeft className="size-4" aria-hidden />
            Campagnes
          </Link>
        }
        actions={
          <>
            {extracting && (
              <Button loading={cancel.isPending} onClick={() => cancel.mutate()} icon={<Ban className="size-4" aria-hidden />}>
                Annuler
              </Button>
            )}
            {ready && (
              <>
                <Button disabled={busy} onClick={() => setRefining(true)} icon={<FilePlus2 className="size-4" aria-hidden />}>
                  Affiner avec des documents
                </Button>
                {campaign.scenarios > 0 && (
                  <a
                    href={qaApi.exportUrl(campaign.id)}
                    className="inline-flex h-10 items-center gap-2 rounded-lg border border-line bg-surface px-4 text-sm font-medium shadow-card hover:bg-raised"
                  >
                    <Download className="size-4" aria-hidden />
                    Fichiers .feature
                  </a>
                )}
                <Button
                  variant="primary"
                  disabled={busy || campaign.scenarios === 0}
                  onClick={() => setPushing(true)}
                  icon={<Send className="size-4" aria-hidden />}
                >
                  Envoyer dans Jira
                </Button>
              </>
            )}
            {!busy && (
              <Button
                variant="danger"
                loading={remove.isPending}
                aria-label="Supprimer la campagne"
                onClick={() => {
                  if (window.confirm(`Supprimer la campagne « ${campaign.name} » et ses cas de test ?`)) remove.mutate();
                }}
                icon={<Trash2 className="size-4" aria-hidden />}
              />
            )}
          </>
        }
      />

      {campaign.status === "failed" && (
        <div className="mb-6">
          <Notice tone="bad" title="L'extraction des exigences a échoué">
            {campaign.error || "Cause inconnue. Consultez l'onglet Suivi."}
          </Notice>
        </div>
      )}
      {!operation && failedOperation && failedOperation.id === latestOperation?.id && (
        <div className="mb-6">
          <Notice tone="bad" title={failedOperation.kind === "generate" ? "La génération des cas de test a échoué" : "L'affinage a échoué"}>
            {failedOperation.error}
          </Notice>
        </div>
      )}

      {ready && (
        <div className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Stat
            label="Exigences"
            value={formatNumber(summary.requirements ?? requirements.data?.length ?? 0)}
            hint={
              [
                summary.not_testable ? `dont ${summary.not_testable} non testable${summary.not_testable > 1 ? "s" : ""} en l'état` : "",
                extractionLabel(summary) ? `spécification ${extractionLabel(summary)}` : "",
              ]
                .filter(Boolean)
                .join(" · ") || "relevées dans la spécification"
            }
          />
          <Stat
            label="Affinées"
            value={formatNumber(summary.refined ?? 0)}
            hint={context ? `avec ${plural(context, "document")} de contexte` : "aucun document de contexte"}
          />
          <Stat label="Exigences testées" value={formatNumber(campaign.tested_requirements)} hint="avec des cas de test" />
          <Stat
            label="Cas de test"
            value={formatNumber(campaign.scenarios)}
            hint={summary.search_mode ? `recherche ${summary.search_mode}` : "retenus pour l'envoi"}
          />
        </div>
      )}

      <div className="mb-6">
        <Tabs<Tab>
          value={current}
          onChange={setTab}
          tabs={[
            { id: "requirements", label: "Exigences", count: requirements.data?.length },
            { id: "tests", label: "Cas de test", count: tests.data?.length ? campaign.scenarios : undefined },
            { id: "activity", label: "Suivi" },
            { id: "documents", label: "Documents et envois", count: campaign.documents.length },
          ]}
        />
      </div>

      {current === "requirements" &&
        (!ready ? (
          <Notice tone="info">Les exigences s'afficheront ici dès que l'agent aura fini de lire la spécification.</Notice>
        ) : requirements.isPending ? (
          <Spinner />
        ) : requirements.isError ? (
          <ErrorNotice error={requirements.error} retry={() => void requirements.refetch()} />
        ) : (
          <RequirementsPanel
            campaignId={campaign.id}
            requirements={requirements.data}
            busy={busy}
            onStarted={() => setTab("activity")}
            onShowTests={(id) => {
              setFocus(id);
              setTab("tests");
            }}
          />
        ))}
      {current === "tests" &&
        (!ready ? (
          <Notice tone="info">Les cas de test viennent après l'extraction des exigences.</Notice>
        ) : tests.isPending ? (
          <Spinner />
        ) : tests.isError ? (
          <ErrorNotice error={tests.error} retry={() => void tests.refetch()} />
        ) : (
          <TestsPanel campaignId={campaign.id} tests={tests.data} locked={operation?.kind === "generate"} focus={focus} />
        ))}
      {current === "activity" &&
        (activity.events === 0 && !busy ? (
          <Notice tone="info">Rien à afficher : l'historique en direct de cette campagne n'est plus conservé.</Notice>
        ) : (
          <LiveActivity
            activity={activity}
            sections={NO_SECTIONS}
            active={busy}
            finishedTitle="Déroulé"
            finishedDescription="Ce que l'agent a lu, cherché et écrit pour cette campagne."
          />
        ))}
      {current === "documents" && <DocumentsTab campaign={campaign} />}

      <RefineDialog campaignId={campaign.id} open={refining} onClose={() => setRefining(false)} existing={context} />
      <PushDialog campaign={campaign} open={pushing} onClose={() => setPushing(false)} />
    </>
  );
}

export function CampaignPage() {
  const { campaignId = "" } = useParams();
  return <CampaignView key={campaignId} campaignId={campaignId} />;
}
