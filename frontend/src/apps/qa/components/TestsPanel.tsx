import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, CircleDashed, FlaskConical, Pencil, Plus, Trash2, TriangleAlert } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { useToast } from "../../../components/toast";
import { Badge, Button, Card, EmptyState, Notice, Textarea } from "../../../components/ui";
import { cn } from "../../../lib/cn";
import { formatRelative, plural } from "../../../lib/format";
import { qaApi } from "../api";
import { kindLabel } from "../labels";
import type { RequirementTests, Scenario } from "../types";
import { Gherkin } from "./Gherkin";

const NEW_SCENARIO = `@nominal
Scenario: Titre du scénario
  Given un contexte
  When une action
  Then un résultat attendu`;

function useTestsMutation<T>(campaignId: string, call: (input: T) => Promise<RequirementTests>, onDone?: () => void) {
  const client = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: call,
    onSuccess: async (updated) => {
      client.setQueryData<RequirementTests[]>(["qa", "tests", campaignId], (list) =>
        list?.map((item) => (item.requirement_id === updated.requirement_id ? updated : item)),
      );
      onDone?.();
      await client.invalidateQueries({ queryKey: ["qa", "campaign", campaignId] });
      await client.invalidateQueries({ queryKey: ["qa", "requirements", campaignId] });
    },
    onError: (error) => toast.error(error),
  });
}

function Editor({
  initial,
  saving,
  onSave,
  onCancel,
}: {
  initial: string;
  saving: boolean;
  onSave: (gherkin: string) => void;
  onCancel: () => void;
}) {
  const [text, setText] = useState(initial);
  return (
    <div>
      <Textarea
        className="font-mono text-[13px]"
        rows={Math.min(Math.max(text.split("\n").length + 1, 6), 24)}
        spellCheck={false}
        aria-label="Texte Gherkin du scénario"
        value={text}
        onChange={(event) => setText(event.target.value)}
      />
      <p className="mt-1 text-xs text-muted">
        Un seul scénario, mots-clés en anglais (Scenario, Given, When, Then, And, But, Examples). Les étiquettes comme
        @limite deviennent des labels dans Jira.
      </p>
      <div className="mt-2 flex justify-end gap-2">
        <Button size="sm" onClick={onCancel}>
          Annuler
        </Button>
        <Button size="sm" variant="primary" loading={saving} disabled={!text.trim()} onClick={() => onSave(text)}>
          Enregistrer
        </Button>
      </div>
    </div>
  );
}

function ScenarioCard({ campaignId, requirementId, scenario, locked }: { campaignId: string; requirementId: string; scenario: Scenario; locked: boolean }) {
  const [editing, setEditing] = useState(false);
  const update = useTestsMutation(
    campaignId,
    (body: { gherkin?: string; included?: boolean }) => qaApi.updateScenario(campaignId, requirementId, scenario.id, body),
    () => setEditing(false),
  );
  const remove = useTestsMutation(campaignId, () => qaApi.deleteScenario(campaignId, requirementId, scenario.id));

  return (
    <li className="px-5 py-4">
      <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
        <div className="min-w-0 flex-1">
          <p className={cn("font-medium", !scenario.included && "text-muted line-through")}>
            <span className="mr-2 font-mono text-xs font-normal text-faint">{scenario.id}</span>
            {scenario.name}
          </p>
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
            <Badge tone="accent">{kindLabel(scenario.kind)}</Badge>
            {scenario.outline && <Badge>Plan de scénario</Badge>}
            {scenario.coverage.map((point) => (
              <Badge key={point} title="Point de couverture traité par ce scénario">
                {point}
              </Badge>
            ))}
            {scenario.hypothesis && (
              <Badge tone="warn" title="Ce scénario repose sur une hypothèse : la spécification ne tranche pas.">
                Hypothèse
              </Badge>
            )}
            {scenario.manual && <Badge tone="info">Ajouté à la main</Badge>}
            {scenario.edited && !scenario.manual && <Badge tone="info">Modifié</Badge>}
            {!scenario.included && <Badge tone="warn">Exclu de l'envoi</Badge>}
          </div>
        </div>
        {!editing && (
          <div className="flex shrink-0 gap-1">
            <Button size="sm" variant="ghost" disabled={locked} onClick={() => setEditing(true)} icon={<Pencil className="size-4" aria-hidden />}>
              Modifier
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={locked}
              loading={update.isPending && !editing}
              onClick={() => update.mutate({ included: !scenario.included })}
            >
              {scenario.included ? "Exclure" : "Inclure"}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={locked}
              loading={remove.isPending}
              aria-label={`Supprimer ${scenario.id}`}
              onClick={() => {
                if (window.confirm(`Supprimer le scénario « ${scenario.name} » ?`)) remove.mutate(undefined);
              }}
              icon={<Trash2 className="size-4" aria-hidden />}
            />
          </div>
        )}
      </div>
      {scenario.problems.length > 0 && (
        <ul className="mt-2 space-y-1 text-sm text-warn">
          {scenario.problems.map((problem) => (
            <li key={problem} className="flex items-start gap-1.5">
              <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
              {problem}
            </li>
          ))}
        </ul>
      )}
      <div className="mt-3">
        {editing ? (
          <Editor
            initial={scenario.gherkin}
            saving={update.isPending}
            onSave={(gherkin) => update.mutate({ gherkin })}
            onCancel={() => setEditing(false)}
          />
        ) : (
          <Gherkin text={scenario.gherkin} muted={!scenario.included} />
        )}
      </div>
    </li>
  );
}

function RequirementTestsCard({ campaignId, tests, locked, focused }: { campaignId: string; tests: RequirementTests; locked: boolean; focused: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const [adding, setAdding] = useState(false);
  const add = useTestsMutation(
    campaignId,
    (gherkin: string) => qaApi.addScenario(campaignId, tests.requirement_id, gherkin),
    () => setAdding(false),
  );
  const { coverage } = tests;
  const ratio = coverage.total > 0 ? coverage.covered / coverage.total : 1;
  const covered = new Set(tests.scenarios.filter((scenario) => scenario.included).flatMap((scenario) => scenario.coverage));

  useEffect(() => {
    if (focused) ref.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [focused]);

  return (
    <div ref={ref} className="scroll-mt-20">
      <Card className={cn("overflow-hidden", focused && "ring-2 ring-accent/50")}>
        <header className="border-b border-line px-5 py-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="font-mono text-xs text-faint">{tests.requirement_id}</p>
              <h3 className="text-[17px] font-semibold tracking-tight">{tests.requirement_title}</h3>
              <p className="mt-0.5 text-sm text-muted">
                {plural(tests.scenarios.length, "scénario")} · écrit {formatRelative(tests.generated_at)}
                {tests.corrections > 0 && ` · ${plural(tests.corrections, "passe")} de correction`}
              </p>
            </div>
            <div className="w-full sm:w-56">
              <p className="flex justify-between text-sm">
                <span className="text-muted">Couverture</span>
                <span className={cn("font-medium tabular-nums", ratio < 1 && "text-warn")}>
                  {coverage.covered}/{coverage.total} points
                </span>
              </p>
              <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-line" aria-hidden>
                <div className={cn("h-full", ratio < 1 ? "bg-warn" : "bg-ok")} style={{ width: `${Math.round(ratio * 100)}%` }} />
              </div>
            </div>
          </div>
        </header>

        <details className="border-b border-line px-5 py-3 text-sm" open={ratio < 1}>
          <summary className="cursor-pointer font-medium">Points à couvrir ({tests.coverage_points.length})</summary>
          <ul className="mt-2 space-y-1.5">
            {tests.coverage_points.map((point) => {
              const done = covered.has(point.id);
              return (
                <li key={point.id} className="flex items-start gap-2">
                  {done ? (
                    <CircleCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-label="Couvert" />
                  ) : (
                    <CircleDashed className="mt-0.5 size-4 shrink-0 text-warn" aria-label="Non couvert" />
                  )}
                  <span>
                    <span className="font-mono text-xs text-faint">{point.id}</span> <span className="text-muted">({kindLabel(point.type)})</span>{" "}
                    {point.description}
                  </span>
                </li>
              );
            })}
          </ul>
        </details>

        {tests.hypotheses.length > 0 && (
          <div className="border-b border-line px-5 py-3">
            <Notice tone="warn" title="Hypothèses prises par l'agent, à confirmer">
              <ul className="list-disc pl-5">
                {tests.hypotheses.map((hypothesis) => (
                  <li key={hypothesis}>{hypothesis}</li>
                ))}
              </ul>
            </Notice>
          </div>
        )}

        <details className="border-b border-line px-5 py-3 text-sm">
          <summary className="cursor-pointer font-medium">
            Passages utilisés ({tests.passages.length}) · recherche {tests.retrieval.mode}
          </summary>
          <p className="mt-2 text-muted">
            {plural(tests.retrieval.queries.length, "requête")}, {plural(tests.retrieval.candidates, "passage")} candidat
            {tests.retrieval.candidates > 1 ? "s" : ""}, {tests.retrieval.kept} retenu{tests.retrieval.kept > 1 ? "s" : ""}
            {tests.retrieval.reranked ? " après reclassement par le modèle" : ""}.
          </p>
          {tests.retrieval.queries.length > 0 && (
            <ul className="mt-1.5 flex flex-wrap gap-1.5">
              {tests.retrieval.queries.map((query) => (
                <li key={query}>
                  <Badge>{query}</Badge>
                </li>
              ))}
            </ul>
          )}
          <ul className="mt-3 space-y-3">
            {tests.passages.map((passage) => (
              <li key={passage.ref} className="rounded-lg border border-line p-3">
                <p className="text-xs text-faint">
                  <span className="font-mono">{passage.ref}</span> · {passage.filename}
                  {passage.role === "context" && " (contexte)"}
                  {passage.path && ` · ${passage.path}`}
                </p>
                <p className="mt-1 whitespace-pre-wrap text-muted">{passage.text}</p>
              </li>
            ))}
          </ul>
        </details>

        <ul className="divide-y divide-line">
          {tests.scenarios.map((scenario) => (
            <ScenarioCard key={scenario.id} campaignId={campaignId} requirementId={tests.requirement_id} scenario={scenario} locked={locked} />
          ))}
        </ul>

        <footer className="border-t border-line px-5 py-3">
          {adding ? (
            <Editor initial={NEW_SCENARIO} saving={add.isPending} onSave={(gherkin) => add.mutate(gherkin)} onCancel={() => setAdding(false)} />
          ) : (
            <Button size="sm" disabled={locked} onClick={() => setAdding(true)} icon={<Plus className="size-4" aria-hidden />}>
              Ajouter un scénario
            </Button>
          )}
        </footer>
      </Card>
    </div>
  );
}

/** Cas de test écrits, par exigence : couverture, hypothèses, passages utilisés, scénarios modifiables. */
export function TestsPanel({
  campaignId,
  tests,
  locked,
  focus,
}: {
  campaignId: string;
  tests: RequirementTests[];
  /** L'agent réécrit des cas de test : les modifications attendent. */
  locked: boolean;
  focus: string | null;
}) {
  if (tests.length === 0) {
    return (
      <Card>
        <EmptyState
          icon={<FlaskConical className="size-6" aria-hidden />}
          title="Aucun cas de test pour l'instant"
          description="Dans l'onglet Exigences, cochez une ou deux exigences puis lancez « Générer les cas de test »."
        />
      </Card>
    );
  }
  return (
    <div className="space-y-6">
      {locked && <Notice tone="info">L'agent écrit des cas de test : les modifications sont en pause jusqu'à la fin.</Notice>}
      {tests.map((item) => (
        <RequirementTestsCard key={item.requirement_id} campaignId={campaignId} tests={item} locked={locked} focused={focus === item.requirement_id} />
      ))}
    </div>
  );
}
