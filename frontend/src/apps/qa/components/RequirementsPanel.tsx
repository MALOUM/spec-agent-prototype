import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, FileSearch, FlaskConical, Quote, Search, Sparkles, TriangleAlert } from "lucide-react";
import { useMemo, useState } from "react";

import { useToast } from "../../../components/toast";
import { Badge, Button, Card, EmptyState, Input, Select, Textarea } from "../../../components/ui";
import { cn } from "../../../lib/cn";
import { plural } from "../../../lib/format";
import { qaApi } from "../api";
import { MAX_SELECTION, PRIORITY, typeLabel } from "../labels";
import type { Requirement } from "../types";

function normalize(text: string): string {
  return text
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

function CoverageBadge({ requirement }: { requirement: Requirement }) {
  const tests = requirement.tests;
  if (!tests) return null;
  const coverage = tests.coverage;
  const full = coverage ? coverage.covered >= coverage.total : true;
  return (
    <Badge tone={full ? "ok" : "warn"} icon={<FlaskConical className="size-3.5" aria-hidden />}>
      {plural(tests.scenarios, "cas", "cas")}
      {coverage && coverage.total > 0 && ` · ${coverage.covered}/${coverage.total} points couverts`}
    </Badge>
  );
}

function Details({ requirement }: { requirement: Requirement }) {
  const { refinement } = requirement;
  const sources = requirement.sources?.length ? requirement.sources : [requirement.source];
  return (
    <div className="space-y-4 border-t border-line bg-raised/30 px-5 py-4 text-sm sm:pl-14">
      {requirement.criteria.length > 0 && (
        <section>
          <h4 className="text-xs font-medium tracking-wide text-faint uppercase">Critères d'acceptation</h4>
          <ul className="mt-1.5 list-disc space-y-1 pl-5">
            {requirement.criteria.map((criterion) => (
              <li key={criterion}>{criterion}</li>
            ))}
          </ul>
        </section>
      )}
      {requirement.note && (
        <p className="flex items-start gap-2 text-muted">
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden />
          {requirement.note}
        </p>
      )}
      <section>
        <h4 className="text-xs font-medium tracking-wide text-faint uppercase">Source dans la spécification</h4>
        {sources.map((item) => (
          <div key={`${item.doc_id}-${item.section_id}-${item.quote}`} className="mt-1.5">
            <p className="text-muted">
              {item.filename}
              {item.section_title && ` · ${item.section_title}`}
            </p>
            {item.quote && (
              <blockquote className="mt-1.5 flex gap-2 border-l-2 border-line pl-3 text-muted italic">
                <Quote className="mt-0.5 size-3.5 shrink-0 text-faint" aria-hidden />
                <span>
                  {item.quote}
                  {!item.quote_found && (
                    <span className="ml-2 not-italic text-warn">(citation non retrouvée mot pour mot dans le document)</span>
                  )}
                </span>
              </blockquote>
            )}
          </div>
        ))}
        {sources.length > 1 && (
          <p className="mt-2 text-xs text-faint">
            Cette règle est énoncée à {sources.length} endroits de la spécification : elle n'est comptée qu'une fois.
          </p>
        )}
      </section>
      {refinement && (
        <section className="rounded-lg border border-info/30 bg-info-soft/50 p-3">
          <h4 className="text-xs font-medium tracking-wide text-info uppercase">Affinée par les documents de contexte</h4>
          {refinement.note && <p className="mt-1.5">{refinement.note}</p>}
          {refinement.sources.length > 0 && (
            <ul className="mt-2 space-y-1.5 text-muted">
              {refinement.sources.map((item, index) => (
                <li key={`${item.doc_id}-${index}`}>
                  <span className="font-medium text-ink">{item.filename}</span>
                  {item.section_title && ` · ${item.section_title}`}
                  {item.excerpt && <span className="block italic">« {item.excerpt} »</span>}
                </li>
              ))}
            </ul>
          )}
          <details className="mt-2">
            <summary className="cursor-pointer text-muted hover:text-ink">Voir la version d'origine</summary>
            <p className="mt-1.5">{refinement.original.statement}</p>
            {refinement.original.criteria.length > 0 && (
              <ul className="mt-1.5 list-disc space-y-1 pl-5 text-muted">
                {refinement.original.criteria.map((criterion) => (
                  <li key={criterion}>{criterion}</li>
                ))}
              </ul>
            )}
          </details>
        </section>
      )}
    </div>
  );
}

/** Étape 2 : l'utilisateur choisit quelques exigences et lance l'écriture de leurs cas de test. */
export function RequirementsPanel({
  campaignId,
  requirements,
  busy,
  onShowTests,
  onStarted,
}: {
  campaignId: string;
  requirements: Requirement[];
  /** Une opération de l'agent est en cours : pas de nouvelle génération. */
  busy: boolean;
  onShowTests: (requirementId: string) => void;
  onStarted: () => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [search, setSearch] = useState("");
  const [type, setType] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [instructions, setInstructions] = useState("");
  const [withInstructions, setWithInstructions] = useState(false);

  const types = useMemo(() => [...new Set(requirements.map((item) => item.type))], [requirements]);
  const visible = useMemo(() => {
    const needle = normalize(search.trim());
    return requirements.filter(
      (item) =>
        (!type || item.type === type) &&
        (!needle || normalize(`${item.id} ${item.title} ${item.statement} ${item.source.section_title}`).includes(needle)),
    );
  }, [requirements, search, type]);

  const generate = useMutation({
    mutationFn: () => qaApi.generate(campaignId, selected, withInstructions ? instructions.trim() : ""),
    onSuccess: async () => {
      setSelected([]);
      onStarted();
      await client.invalidateQueries({ queryKey: ["qa", "campaign", campaignId] });
    },
    onError: (error) => toast.error(error),
  });

  function toggle(id: string) {
    setSelected((list) => {
      if (list.includes(id)) return list.filter((item) => item !== id);
      if (list.length >= MAX_SELECTION) {
        toast.error(new Error(`${MAX_SELECTION} exigences au plus par génération : la couverture est meilleure sur un petit lot.`));
        return list;
      }
      return [...list, id];
    });
  }

  if (requirements.length === 0) {
    return (
      <Card>
        <EmptyState
          icon={<FileSearch className="size-6" aria-hidden />}
          title="Aucune exigence relevée"
          description="L'agent n'a trouvé aucune exigence dans ce document. Vérifiez qu'il s'agit bien d'une spécification."
        />
      </Card>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="relative min-w-56 flex-1">
          <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-faint" aria-hidden />
          <Input
            className="pl-9"
            type="search"
            placeholder="Chercher une exigence…"
            aria-label="Chercher une exigence"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
        <Select className="w-auto" aria-label="Type d'exigence" value={type} onChange={(event) => setType(event.target.value)}>
          <option value="">Tous les types</option>
          {types.map((item) => (
            <option key={item} value={item}>
              {typeLabel(item)}
            </option>
          ))}
        </Select>
      </div>

      <Card className="overflow-hidden">
        {visible.length === 0 ? (
          <p className="px-5 py-8 text-center text-sm text-muted">Aucune exigence ne correspond à cette recherche.</p>
        ) : (
          <ul className="divide-y divide-line">
            {visible.map((requirement) => {
              const checked = selected.includes(requirement.id);
              const expanded = open === requirement.id;
              const priority = PRIORITY[requirement.priority];
              return (
                <li key={requirement.id} className={cn(checked && "bg-accent-soft/40")}>
                  <div className="flex items-start gap-3 px-5 py-3.5">
                    <input
                      type="checkbox"
                      className="mt-1 size-4 shrink-0 accent-(--accent)"
                      checked={checked}
                      disabled={!requirement.testable}
                      onChange={() => toggle(requirement.id)}
                      aria-label={`Sélectionner ${requirement.id}`}
                    />
                    <button
                      type="button"
                      className="min-w-0 flex-1 text-left"
                      aria-expanded={expanded}
                      onClick={() => setOpen(expanded ? null : requirement.id)}
                    >
                      <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                        <span className="font-mono text-xs text-faint">{requirement.id}</span>
                        <span className="font-medium">{requirement.title}</span>
                      </span>
                      <span className="mt-1 block text-sm text-muted">{requirement.statement}</span>
                      <span className="mt-2 flex flex-wrap items-center gap-1.5">
                        <Badge>{typeLabel(requirement.type)}</Badge>
                        {priority && <Badge tone={priority.tone}>{priority.label}</Badge>}
                        {requirement.refined && <Badge tone="info">Affinée</Badge>}
                        {!requirement.testable && <Badge tone="warn">Non testable en l'état</Badge>}
                        <CoverageBadge requirement={requirement} />
                      </span>
                    </button>
                    <div className="flex shrink-0 items-center gap-1">
                      {requirement.tests && (
                        <Button size="sm" variant="ghost" onClick={() => onShowTests(requirement.id)}>
                          Voir les tests
                        </Button>
                      )}
                      <ChevronDown className={cn("size-4 text-faint transition-transform", expanded && "rotate-180")} aria-hidden />
                    </div>
                  </div>
                  {expanded && <Details requirement={requirement} />}
                </li>
              );
            })}
          </ul>
        )}
      </Card>

      {selected.length > 0 && (
        <div className="sticky bottom-4 z-10 rounded-2xl border border-accent/40 bg-surface p-4 shadow-pop">
          <div className="flex flex-wrap items-center gap-3">
            <p className="min-w-0 flex-1 text-sm">
              <span className="font-medium">{plural(selected.length, "exigence")} sélectionnée{selected.length > 1 ? "s" : ""}</span>
              <span className="text-muted"> · {selected.join(", ")}</span>
            </p>
            <Button size="sm" variant="ghost" onClick={() => setWithInstructions((value) => !value)}>
              {withInstructions ? "Retirer les consignes" : "Ajouter des consignes"}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setSelected([])}>
              Tout désélectionner
            </Button>
            <Button
              variant="primary"
              disabled={busy}
              loading={generate.isPending}
              onClick={() => generate.mutate()}
              icon={<Sparkles className="size-4" aria-hidden />}
            >
              Générer les cas de test
            </Button>
          </div>
          {withInstructions && (
            <Textarea
              className="mt-3"
              rows={3}
              maxLength={4000}
              aria-label="Consignes pour l'agent"
              placeholder="Par exemple : insister sur les valeurs limites des montants, ignorer l'interface mobile…"
              value={instructions}
              onChange={(event) => setInstructions(event.target.value)}
            />
          )}
          {busy && <p className="mt-2 text-sm text-muted">L'agent travaille déjà sur cette campagne : attendez qu'il ait terminé.</p>}
          {selected.some((id) => requirements.find((item) => item.id === id)?.tests) && (
            <p className="mt-2 text-sm text-warn">Les cas de test déjà écrits pour ces exigences seront remplacés.</p>
          )}
        </div>
      )}
    </div>
  );
}
