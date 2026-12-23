import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, Send } from "lucide-react";
import { useState } from "react";

import { Button, Dialog, ErrorNotice, ExternalLink, Field, Input, Notice, Spinner } from "../../../components/ui";
import { plural } from "../../../lib/format";
import { qaApi } from "../api";
import type { CampaignDetail, PushRecord } from "../types";

function Result({ record }: { record: PushRecord }) {
  return (
    <div className="space-y-4">
      <Notice tone="ok" title={`${plural(record.tests.length, "test")} dans le projet ${record.project_key}`}>
        {record.plan && (
          <p>
            Plan de test {record.plan_reused ? "complété" : "créé"} :{" "}
            <ExternalLink href={record.plan.url}>{record.plan.key}</ExternalLink>
          </p>
        )}
        {record.execution && (
          <p>
            Exécution de test créée : <ExternalLink href={record.execution.url}>{record.execution.key}</ExternalLink>
          </p>
        )}
      </Notice>
      {record.warnings.length > 0 && (
        <Notice tone="warn" title="À vérifier dans Jira">
          <ul className="list-disc pl-5">
            {record.warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </Notice>
      )}
      {record.tests.length > 0 && (
        <ul className="flex flex-wrap gap-2 text-sm">
          {record.tests.map((test) => (
            <li key={test.key || test.id}>
              <ExternalLink href={test.url}>{test.key || test.id}</ExternalLink>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Envoi de la campagne dans Jira (Xray) : tests Cucumber, plan de test, exécution facultative. */
export function PushDialog({ campaign, open, onClose }: { campaign: CampaignDetail; open: boolean; onClose: () => void }) {
  const client = useQueryClient();
  const status = useQuery({ queryKey: ["qa", "xray"], queryFn: qaApi.xray, enabled: open, staleTime: 60_000 });
  const previous = campaign.pushes[campaign.pushes.length - 1];
  const [project, setProject] = useState<string | null>(null);
  const [summary, setSummary] = useState<string | null>(null);
  const [reuse, setReuse] = useState(true);
  const [execution, setExecution] = useState(false);
  const [done, setDone] = useState<PushRecord | null>(null);

  const projectKey = project ?? previous?.project_key ?? status.data?.default_project ?? "";
  const planSummary = summary ?? previous?.plan?.summary ?? `Campagne de test : ${campaign.name}`;
  const canReuse = Boolean(previous?.plan) && previous?.project_key === projectKey.trim().toUpperCase();

  const push = useMutation({
    mutationFn: () =>
      qaApi.push(campaign.id, {
        project_key: projectKey.trim().toUpperCase(),
        plan_summary: planSummary.trim(),
        reuse_plan: canReuse && reuse,
        create_execution: execution,
      }),
    onSuccess: async (record) => {
      setDone(record);
      await client.invalidateQueries({ queryKey: ["qa", "campaign", campaign.id] });
    },
  });

  function close() {
    setDone(null);
    push.reset();
    onClose();
  }

  const ready = status.data?.configured && /^[A-Za-z][A-Za-z0-9_]{1,19}$/.test(projectKey.trim()) && planSummary.trim().length > 0;

  return (
    <Dialog
      open={open}
      onClose={close}
      title="Envoyer la campagne dans Jira (Xray)"
      description={`${plural(campaign.scenarios, "cas", "cas")} de test retenu${campaign.scenarios > 1 ? "s" : ""}, pour ${plural(campaign.tested_requirements, "exigence")}.`}
      footer={
        done ? (
          <Button variant="primary" onClick={close}>
            Fermer
          </Button>
        ) : (
          <>
            <Button onClick={close}>Annuler</Button>
            <Button
              variant="primary"
              disabled={!ready || campaign.scenarios === 0}
              loading={push.isPending}
              onClick={() => push.mutate()}
              icon={<Send className="size-4" aria-hidden />}
            >
              Envoyer
            </Button>
          </>
        )
      }
    >
      {done ? (
        <Result record={done} />
      ) : status.isPending ? (
        <Spinner />
      ) : status.isError ? (
        <ErrorNotice error={status.error} retry={() => void status.refetch()} />
      ) : !status.data.configured ? (
        <Notice tone="warn" title="Xray n'est pas encore configuré">
          Ajoutez la clé d'API Xray Cloud (<code>XRAY_CLIENT_ID</code>, <code>XRAY_CLIENT_SECRET</code>) et l'adresse Jira (
          <code>JIRA_BASE_URL</code>) dans le fichier <code>.env</code>, puis redémarrez l'API. En attendant, l'export des
          fichiers <code>.feature</code> reste disponible : Xray sait les importer à la main.
        </Notice>
      ) : (
        <div className="space-y-4">
          <Field label="Clé du projet Jira" hint="Par exemple QA. Les tests y sont créés avec le type Cucumber.">
            {(props) => <Input {...props} value={projectKey} maxLength={20} onChange={(event) => setProject(event.target.value)} />}
          </Field>
          <Field label="Titre du plan de test" hint="Le plan de test regroupe les tests de la campagne dans Xray.">
            {(props) => <Input {...props} value={planSummary} maxLength={250} onChange={(event) => setSummary(event.target.value)} />}
          </Field>
          {canReuse && previous?.plan && (
            <label className="flex items-start gap-2.5 text-sm">
              <input type="checkbox" className="mt-0.5 size-4 accent-(--accent)" checked={reuse} onChange={(event) => setReuse(event.target.checked)} />
              <span>
                Compléter le plan déjà créé ({previous.plan.key}) plutôt qu'en créer un nouveau
              </span>
            </label>
          )}
          <label className="flex items-start gap-2.5 text-sm">
            <input
              type="checkbox"
              className="mt-0.5 size-4 accent-(--accent)"
              checked={execution}
              onChange={(event) => setExecution(event.target.checked)}
            />
            <span>
              Créer aussi une exécution de test
              <span className="block text-muted">Pour commencer à saisir les résultats tout de suite.</span>
            </span>
          </label>
          {campaign.scenarios === 0 && <Notice tone="warn">Aucun cas de test retenu : générez-en avant d'envoyer.</Notice>}
          {push.isError && <ErrorNotice error={push.error} />}
          {previous && (
            <p className="flex items-center gap-1.5 text-sm text-muted">
              <CircleCheck className="size-4 text-ok" aria-hidden />
              Dernier envoi : {plural(previous.tests.length, "test")} dans {previous.project_key}
              {previous.by_name && `, par ${previous.by_name}`}.
            </p>
          )}
        </div>
      )}
    </Dialog>
  );
}
