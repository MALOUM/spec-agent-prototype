import { useQuery } from "@tanstack/react-query";
import { CircleCheck, CircleX, RefreshCw } from "lucide-react";

import { Button, Card, CardHeader, ErrorNotice, ExternalLink, PageHeader, Spinner } from "../../../components/ui";
import { api } from "../../../lib/api";
import { cn } from "../../../lib/cn";

const ROLES: Record<string, string> = {
  database: "Comptes, templates et suivi des runs.",
  storage: "Archives des dépôts, sections et spécifications.",
  hatchet: "Orchestration des étapes et des reprises.",
  litellm: "Passerelle unique vers les modèles : clés, alias, journal des appels.",
  langfuse: "Traces, coûts et versions des prompts.",
  worker: "Rédige les sections. Sans lui, les runs restent en attente.",
  redis: "Texte en cours d'écriture et actions de l'agent, affichés en direct.",
};

export function SystemPage() {
  const query = useQuery({ queryKey: ["system"], queryFn: api.systemStatus, refetchInterval: 15_000 });
  const services = query.data?.services ?? [];
  const down = services.filter((service) => !service.ok).length;

  return (
    <>
      <PageHeader
        title="Observabilité"
        description="État des services dont dépend l'application, et accès aux outils de suivi."
        actions={
          <Button
            loading={query.isFetching}
            onClick={() => void query.refetch()}
            icon={<RefreshCw className="size-4" aria-hidden />}
          >
            Actualiser
          </Button>
        }
      />
      {query.isPending ? (
        <Spinner />
      ) : query.isError ? (
        <ErrorNotice error={query.error} retry={() => void query.refetch()} />
      ) : (
        <div className="space-y-5">
          <div
            role="status"
            className={cn(
              "flex items-center gap-3 rounded-2xl border px-5 py-4",
              down ? "border-bad/30 bg-bad-soft" : "border-ok/30 bg-ok-soft",
            )}
          >
            {down ? <CircleX className="size-5 text-bad" aria-hidden /> : <CircleCheck className="size-5 text-ok" aria-hidden />}
            <p className="font-medium">
              {down
                ? `${down} service${down > 1 ? "s" : ""} sur ${services.length} ne répond${down > 1 ? "ent" : ""} pas.`
                : `Les ${services.length} services répondent.`}
            </p>
          </div>

          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {services.map((service) => (
              <Card key={service.name} className="p-5">
                <div className="flex items-start justify-between gap-3">
                  <h2 className="font-semibold tracking-tight">{service.label}</h2>
                  <span
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium",
                      service.ok ? "bg-ok-soft text-ok" : "bg-bad-soft text-bad",
                    )}
                  >
                    <span className={cn("size-1.5 rounded-full", service.ok ? "bg-ok" : "bg-bad")} aria-hidden />
                    {service.ok ? "Disponible" : "Indisponible"}
                  </span>
                </div>
                <p className="mt-1 text-sm text-muted">{ROLES[service.name] ?? ""}</p>
                <p className="mt-3 min-h-5 text-xs break-words text-faint">
                  {service.detail}
                  {service.ok && ` · ${Math.round(service.latency_ms)} ms`}
                </p>
                {service.url && (
                  <p className="mt-3 border-t border-line pt-3 text-sm">
                    <ExternalLink href={service.url}>Ouvrir la console</ExternalLink>
                  </p>
                )}
              </Card>
            ))}
          </div>

          <Card>
            <CardHeader
              title="Modèles exposés par LiteLLM"
              description="L'agent n'appelle que ces alias ; le modèle réel derrière chacun se change dans la configuration, sans toucher au code."
            />
            <div className="p-5">
              {query.data.models.length === 0 ? (
                <p className="text-sm text-muted">Aucun modèle listé : la passerelle ne répond pas.</p>
              ) : (
                <ul className="flex flex-wrap gap-2">
                  {query.data.models.map((model) => (
                    <li key={model} className="rounded-lg border border-line bg-raised px-3 py-1.5 font-mono text-[13px]">
                      {model}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </Card>
        </div>
      )}
    </>
  );
}
