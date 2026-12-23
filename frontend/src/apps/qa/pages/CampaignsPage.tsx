import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ChevronRight, ClipboardCheck, Plus } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";

import { isActive, RunStatusBadge } from "../../../components/status";
import { Button, Card, EmptyState, ErrorNotice, LinkButton, PageHeader, Spinner } from "../../../components/ui";
import { formatRelative, plural } from "../../../lib/format";
import { qaApi } from "../api";
import { qaPath } from "../paths";
import type { Campaign } from "../types";

const PAGE_SIZE = 25;

function CampaignRow({ campaign }: { campaign: Campaign }) {
  const spec = campaign.documents.find((document) => document.role === "spec");
  const context = campaign.documents.filter((document) => document.role === "context").length;
  const requirements = campaign.summary?.requirements;
  const lastPush = campaign.pushes[campaign.pushes.length - 1];
  return (
    <li>
      <Link
        to={qaPath(`/campagnes/${campaign.id}`)}
        className="group grid gap-2 px-5 py-4 transition-colors hover:bg-raised/60 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center"
      >
        <div className="min-w-0">
          <p className="truncate font-medium">{campaign.name}</p>
          <p className="mt-0.5 truncate text-sm text-muted">
            {spec?.filename ?? "Document"}
            {context > 0 && ` · ${plural(context, "document")} de contexte`}
            {requirements !== undefined && ` · ${plural(requirements, "exigence")}`}
            {lastPush?.plan && ` · envoyée dans ${lastPush.plan.key}`}
          </p>
          <p className="mt-0.5 text-xs text-faint">
            {formatRelative(campaign.created_at)}
            {campaign.created_by_name && ` · ${campaign.created_by_name}`}
          </p>
        </div>
        <div className="flex items-center justify-end gap-2">
          <RunStatusBadge status={campaign.status} />
          <ChevronRight className="size-4 text-faint transition-transform group-hover:translate-x-0.5" aria-hidden />
        </div>
      </Link>
    </li>
  );
}

export function CampaignsPage() {
  const [page, setPage] = useState(0);
  const query = useQuery({
    queryKey: ["qa", "campaigns", page],
    queryFn: () => qaApi.campaigns(PAGE_SIZE, page * PAGE_SIZE),
    placeholderData: keepPreviousData,
    refetchInterval: (state) => (state.state.data?.items.some((item) => isActive(item.status)) ? 3000 : 30_000),
  });
  const campaigns = query.data?.items ?? [];
  const total = query.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const create = (
    <LinkButton to={qaPath("/campagnes/nouvelle")} variant="primary" icon={<Plus className="size-4" aria-hidden />}>
      Nouvelle campagne
    </LinkButton>
  );

  return (
    <>
      <PageHeader
        title="Campagnes de test"
        description="Une campagne part d'une spécification : l'agent en relève les exigences, puis écrit les cas de test Gherkin de celles que vous choisissez."
        actions={create}
      />
      {query.isPending ? (
        <Spinner />
      ) : query.isError ? (
        <ErrorNotice error={query.error} retry={() => void query.refetch()} />
      ) : total === 0 ? (
        <Card>
          <EmptyState
            icon={<ClipboardCheck className="size-6" aria-hidden />}
            title="Aucune campagne pour l'instant"
            description="Chargez une spécification : l'agent en extrait toutes les exigences, et vous choisissez celles à tester."
            action={create}
          />
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-line">
            {campaigns.map((campaign) => (
              <CampaignRow key={campaign.id} campaign={campaign} />
            ))}
          </ul>
          {pages > 1 && (
            <footer className="flex items-center justify-between border-t border-line px-5 py-3 text-sm text-muted">
              <span>
                Page {page + 1} sur {pages}
              </span>
              <div className="flex gap-2">
                <Button size="sm" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>
                  Précédente
                </Button>
                <Button size="sm" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>
                  Suivante
                </Button>
              </div>
            </footer>
          )}
        </Card>
      )}
    </>
  );
}
