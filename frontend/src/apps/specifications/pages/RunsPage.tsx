import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, FileArchive, FileText, FolderGit2, Plus } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";

import { specPath } from "../paths";
import { isActive, RunStatusBadge } from "../../../components/status";
import { Button, Card, EmptyState, ErrorNotice, LinkButton, PageHeader, Spinner, Stat } from "../../../components/ui";
import { api } from "../../../lib/api";
import { formatDateTime, formatDuration, formatNumber, formatRelative } from "../../../lib/format";
import type { Run } from "../../../lib/types";

const PAGE_SIZE = 20;

function RunRow({ run }: { run: Run }) {
  const totals = run.summary?.totals;
  return (
    <li>
      <Link
        to={specPath(`/runs/${run.id}`)}
        className="group grid items-center gap-x-4 gap-y-2 px-5 py-4 transition-colors hover:bg-raised/60 sm:grid-cols-[minmax(0,1fr)_auto] lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)_auto_auto]"
      >
        <div className="flex min-w-0 items-center gap-3">
          <div className="grid size-9 shrink-0 place-items-center rounded-lg bg-raised text-muted">
            {run.source_kind === "zip" ? (
              <FileArchive className="size-[18px]" aria-hidden />
            ) : (
              <FolderGit2 className="size-[18px]" aria-hidden />
            )}
          </div>
          <div className="min-w-0">
            <p className="truncate font-medium group-hover:text-accent">{run.repo}</p>
            <p className="truncate text-sm text-muted">
              {run.template_name}
              {run.ref && ` · ${run.ref}`}
              {run.commit_sha && ` · ${run.commit_sha.slice(0, 7)}`}
            </p>
          </div>
        </div>
        <div className="hidden min-w-0 text-sm text-muted lg:block">
          {totals ? (
            <p className="truncate">
              {formatNumber(run.summary?.sections)} sections · {formatNumber(totals.citations)} citations
              {totals.invalid_citations ? ` (${totals.invalid_citations} invalides)` : ""} ·{" "}
              {formatNumber(totals.uncertainties)} incertitudes
            </p>
          ) : run.status === "failed" ? (
            <p className="truncate text-bad">{run.error || "Le run a échoué."}</p>
          ) : (
            <p>&nbsp;</p>
          )}
        </div>
        <div className="hidden text-right text-sm text-muted sm:block">
          <p title={formatDateTime(run.created_at)}>{formatRelative(run.created_at)}</p>
          <p className="text-xs text-faint">
            {run.created_by_name || "Compte supprimé"}
            {run.finished_at && ` · ${formatDuration(run.created_at, run.finished_at)}`}
          </p>
        </div>
        <div className="flex items-center justify-end gap-2">
          <RunStatusBadge status={run.status} />
          <ChevronRight className="size-4 text-faint transition-transform group-hover:translate-x-0.5" aria-hidden />
        </div>
      </Link>
    </li>
  );
}

export function RunsPage() {
  const [page, setPage] = useState(0);
  const query = useQuery({
    queryKey: ["runs", page],
    queryFn: () => api.runs(PAGE_SIZE, page * PAGE_SIZE),
    placeholderData: keepPreviousData,
    refetchInterval: (state) => (state.state.data?.items.some((run) => isActive(run.status)) ? 3000 : 30_000),
  });

  const runs = query.data?.items ?? [];
  const total = query.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const active = runs.filter((run) => isActive(run.status)).length;
  const completed = runs.filter((run) => run.status === "completed");
  const citations = completed.reduce((sum, run) => sum + (run.summary?.totals.citations ?? 0), 0);

  return (
    <>
      <PageHeader
        title="Spécifications"
        description="Chaque run lit un dépôt et rédige sa spécification technique en suivant un template."
        actions={
          <LinkButton to={specPath("/runs/new")} variant="primary" icon={<Plus className="size-4" aria-hidden />}>
            Nouvelle spécification
          </LinkButton>
        }
      />

      {query.isPending ? (
        <Spinner />
      ) : query.isError ? (
        <ErrorNotice error={query.error} retry={() => void query.refetch()} />
      ) : total === 0 ? (
        <Card>
          <EmptyState
            icon={<FileText className="size-6" aria-hidden />}
            title="Aucune spécification pour l'instant"
            description="Indiquez un dépôt GitHub ou déposez une archive zip, choisissez un template : l'agent s'occupe du reste."
            action={
              <LinkButton to={specPath("/runs/new")} variant="primary" icon={<Plus className="size-4" aria-hidden />}>
                Générer ma première spécification
              </LinkButton>
            }
          />
        </Card>
      ) : (
        <>
          <div className="mb-6 grid gap-3 sm:grid-cols-3">
            <Stat label="Runs" value={formatNumber(total)} hint="au total" />
            <Stat label="En cours" value={formatNumber(active)} hint={active ? "mise à jour en direct" : "aucun run actif"} />
            <Stat
              label="Citations"
              value={formatNumber(citations)}
              hint={`dans ${completed.length} spec${completed.length > 1 ? "s" : ""} terminée${completed.length > 1 ? "s" : ""} de cette page`}
            />
          </div>
          <Card className="overflow-hidden">
            <ul className="divide-y divide-line">
              {runs.map((run) => (
                <RunRow key={run.id} run={run} />
              ))}
            </ul>
            {pages > 1 && (
              <footer className="flex items-center justify-between border-t border-line px-5 py-3 text-sm text-muted">
                <span>
                  Page {page + 1} sur {pages}
                </span>
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    disabled={page === 0}
                    onClick={() => setPage((p) => p - 1)}
                    icon={<ChevronLeft className="size-4" aria-hidden />}
                  >
                    Précédente
                  </Button>
                  <Button size="sm" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>
                    Suivante
                    <ChevronRight className="size-4" aria-hidden />
                  </Button>
                </div>
              </footer>
            )}
          </Card>
        </>
      )}
    </>
  );
}
