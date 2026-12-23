import { useQuery } from "@tanstack/react-query";
import { ChevronRight, MessageSquareText } from "lucide-react";
import { Link } from "react-router";

import { specPath } from "../paths";
import { Badge, Card, EmptyState, ErrorNotice, ExternalLink, Notice, PageHeader, Spinner } from "../../../components/ui";
import { api, ApiError } from "../../../lib/api";
import { formatRelative } from "../../../lib/format";

export function PromptsPage() {
  const query = useQuery({ queryKey: ["prompts"], queryFn: api.prompts });
  const unavailable = query.error instanceof ApiError && (query.error.status === 502 || query.error.status === 503);
  return (
    <>
      <PageHeader
        title="Prompts"
        description="Les consignes données aux modèles sont versionnées dans Langfuse. La version étiquetée « production » est celle que l'agent utilise ; chaque run note les versions qu'il a employées."
      />
      {query.isPending ? (
        <Spinner />
      ) : query.isError ? (
        unavailable ? (
          <Notice tone="warn" title="Gestion des prompts indisponible">
            {query.error.message} L'agent utilise alors les prompts par défaut du code.
          </Notice>
        ) : (
          <ErrorNotice error={query.error} retry={() => void query.refetch()} />
        )
      ) : query.data.length === 0 ? (
        <Card>
          <EmptyState
            icon={<MessageSquareText className="size-6" aria-hidden />}
            title="Aucun prompt publié"
            description="Le worker publie ses prompts par défaut à son démarrage. Vérifiez qu'il tourne et que Langfuse répond."
          />
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-line">
            {query.data.map((prompt) => (
              <li key={prompt.name}>
                <Link
                  to={specPath(`/prompts/${encodeURIComponent(prompt.name)}`)}
                  className="group flex items-center gap-4 px-5 py-4 transition-colors hover:bg-raised/60"
                >
                  <div className="min-w-0 flex-1">
                    <p className="font-mono text-sm font-medium group-hover:text-accent">{prompt.name}</p>
                    <p className="mt-0.5 truncate text-sm text-muted">{prompt.description || "Sans description."}</p>
                    {prompt.variables.length > 0 && (
                      <p className="mt-1.5 flex flex-wrap gap-1.5">
                        {prompt.variables.map((variable) => (
                          <code key={variable} className="rounded bg-raised px-1.5 py-0.5 text-xs text-muted">
                            {`{{${variable}}}`}
                          </code>
                        ))}
                      </p>
                    )}
                  </div>
                  <div className="hidden shrink-0 text-right text-xs text-faint sm:block">
                    {prompt.updated_at && <p>modifié {formatRelative(prompt.updated_at)}</p>}
                  </div>
                  <Badge tone="accent">v{prompt.latest_version}</Badge>
                  <ChevronRight className="size-4 text-faint" aria-hidden />
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}
      {query.data?.[0]?.url && (
        <p className="mt-4 text-sm text-muted">
          Historique complet, comparaison et étiquettes : <ExternalLink href={query.data[0].url}>ouvrir Langfuse</ExternalLink>
        </p>
      )}
    </>
  );
}
