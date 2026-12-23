import { useQuery } from "@tanstack/react-query";
import { ChevronRight, LayoutTemplate, Plus } from "lucide-react";
import { Link } from "react-router";

import { specPath } from "../paths";
import { Badge, Card, EmptyState, ErrorNotice, LinkButton, PageHeader, Spinner } from "../../../components/ui";
import { api } from "../../../lib/api";
import { formatRelative } from "../../../lib/format";

export function TemplatesPage() {
  const query = useQuery({ queryKey: ["templates"], queryFn: api.templates });
  return (
    <>
      <PageHeader
        title="Templates"
        description="Un template est un plan en Markdown : chaque titre de niveau 2 devient une section, et le commentaire qui le suit donne ses consignes à l'agent."
        actions={
          <LinkButton to={specPath("/templates/new")} variant="primary" icon={<Plus className="size-4" aria-hidden />}>
            Nouveau template
          </LinkButton>
        }
      />
      {query.isPending ? (
        <Spinner />
      ) : query.isError ? (
        <ErrorNotice error={query.error} retry={() => void query.refetch()} />
      ) : query.data.length === 0 ? (
        <Card>
          <EmptyState icon={<LayoutTemplate className="size-6" aria-hidden />} title="Aucun template" />
        </Card>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {query.data.map((template) => (
            <Link
              key={template.id}
              to={specPath(`/templates/${template.id}`)}
              className="group flex flex-col rounded-2xl border border-line bg-surface p-5 shadow-card transition-all hover:-translate-y-0.5 hover:border-accent/50 hover:shadow-lift"
            >
              <div className="flex items-start justify-between gap-3">
                <h2 className="font-semibold tracking-tight group-hover:text-accent">{template.name}</h2>
                {template.is_default ? <Badge tone="accent">Fourni</Badge> : <ChevronRight className="size-4 text-faint" aria-hidden />}
              </div>
              <p className="mt-1 line-clamp-2 min-h-10 text-sm text-muted">
                {template.description || "Sans description."}
              </p>
              <ol className="mt-4 flex flex-wrap gap-1.5">
                {template.sections.slice(0, 6).map((section) => (
                  <li key={section.id} className="rounded-full bg-raised px-2.5 py-0.5 text-xs text-muted">
                    {section.title}
                  </li>
                ))}
                {template.sections.length > 6 && (
                  <li className="rounded-full bg-raised px-2.5 py-0.5 text-xs text-faint">+{template.sections.length - 6}</li>
                )}
              </ol>
              <p className="mt-auto pt-4 text-xs text-faint">
                {template.sections.length} sections · modifié {formatRelative(template.updated_at)}
              </p>
            </Link>
          ))}
        </div>
      )}
    </>
  );
}
