import { useQuery } from "@tanstack/react-query";
import { ChevronRight, ListTree, Plus } from "lucide-react";
import { Link } from "react-router";

import { Badge, Card, EmptyState, ErrorNotice, LinkButton, PageHeader, Spinner } from "../../../components/ui";
import { formatDateTime, formatRelative, plural } from "../../../lib/format";
import { poApi } from "../api";
import { StatusBadge } from "../components/StatusBadge";
import { poPath } from "../paths";
import type { BacklogSummary } from "../types";

function Row({ backlog }: { backlog: BacklogSummary }) {
  const items = backlog.epic_count + backlog.story_count;
  return (
    <li>
      <Link
        to={poPath(`/backlogs/${backlog.id}`)}
        className="group grid items-center gap-x-4 gap-y-2 px-5 py-4 transition-colors hover:bg-raised/60 sm:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)_auto_auto]"
      >
        <div className="flex min-w-0 items-center gap-3">
          <div className="grid size-9 shrink-0 place-items-center rounded-lg bg-raised text-muted">
            <ListTree className="size-[18px]" aria-hidden />
          </div>
          <div className="min-w-0">
            <p className="truncate font-medium group-hover:text-accent">{backlog.title}</p>
            <p className="truncate text-sm text-muted">{backlog.document_name || "Document collé"}</p>
          </div>
        </div>
        <div className="min-w-0 text-sm text-muted">
          {backlog.status === "ready" ? (
            <p className="truncate">
              {plural(backlog.epic_count, "epic")} · {plural(backlog.story_count, "story", "stories")}
            </p>
          ) : backlog.status === "failed" ? (
            <p className="truncate text-bad">{backlog.error || "La génération a échoué."}</p>
          ) : (
            <p>L'agent lit le document…</p>
          )}
        </div>
        <div className="hidden text-right text-sm text-muted sm:block">
          <p title={formatDateTime(backlog.created_at)}>{formatRelative(backlog.created_at)}</p>
          <p className="text-xs text-faint">{backlog.created_by_name || "Compte supprimé"}</p>
        </div>
        <div className="flex items-center justify-end gap-2">
          {backlog.pushed_count > 0 && (
            <Badge tone={backlog.pushed_count >= items ? "ok" : "info"} title="Tickets déjà créés dans Jira">
              Jira {backlog.jira_project_key} · {backlog.pushed_count}/{items}
            </Badge>
          )}
          <StatusBadge status={backlog.status} />
          <ChevronRight className="size-4 text-faint transition-transform group-hover:translate-x-0.5" aria-hidden />
        </div>
      </Link>
    </li>
  );
}

export function BacklogsPage() {
  const query = useQuery({
    queryKey: ["po", "backlogs"],
    queryFn: poApi.backlogs,
    refetchInterval: (state) => (state.state.data?.some((backlog) => backlog.status === "generating") ? 3000 : 30_000),
  });
  const create = (
    <LinkButton to={poPath("/nouveau")} variant="primary" icon={<Plus className="size-4" aria-hidden />}>
      Nouveau backlog
    </LinkButton>
  );
  return (
    <>
      <PageHeader
        title="Backlogs"
        description="Chargez une spécification : l'agent en tire les epics et les user stories, vous les ajustez, puis vous les envoyez dans Jira."
        actions={create}
      />
      {query.isPending ? (
        <Spinner />
      ) : query.isError ? (
        <ErrorNotice error={query.error} retry={() => void query.refetch()} />
      ) : query.data.length === 0 ? (
        <Card>
          <EmptyState
            icon={<ListTree className="size-6" aria-hidden />}
            title="Aucun backlog pour l'instant"
            description="Déposez une spécification en Markdown ou en texte : l'agent propose un premier découpage en quelques minutes."
            action={create}
          />
        </Card>
      ) : (
        <Card>
          <ul className="divide-y divide-line">
            {query.data.map((backlog) => (
              <Row key={backlog.id} backlog={backlog} />
            ))}
          </ul>
        </Card>
      )}
    </>
  );
}
