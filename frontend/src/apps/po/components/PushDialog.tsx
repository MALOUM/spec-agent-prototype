import { CircleCheck, CircleX, LoaderCircle, Send } from "lucide-react";
import { useState } from "react";

import { JiraProjectPicker, useJiraStatus } from "../../../components/JiraProjectPicker";
import { Button, Dialog, ErrorNotice, ExternalLink, Notice } from "../../../components/ui";
import { plural } from "../../../lib/format";
import { poApi } from "../api";
import { pushBlockers, totals } from "../backlog";
import type { Backlog, PushResult } from "../types";

type StepState = "waiting" | "running" | "done" | "failed";

interface Step {
  epicId: string;
  title: string;
  state: StepState;
  result?: PushResult;
}

/**
 * Envoi dans Jira, un epic après l'autre : chaque requête reste courte, l'avancement est visible,
 * et ce qui est déjà créé reste créé si une étape échoue.
 */
export function PushDialog({
  backlog,
  open,
  onClose,
  onProgress,
}: {
  backlog: Backlog;
  open: boolean;
  onClose: () => void;
  onProgress: (backlog: Backlog) => void;
}) {
  const jira = useJiraStatus();
  const locked = backlog.pushed_count > 0 && backlog.jira_project_key !== "";
  const [project, setProject] = useState(backlog.jira_project_key);
  const [steps, setSteps] = useState<Step[] | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const counts = totals(backlog.epics);
  const blockers = pushBlockers(backlog.epics);
  const target = locked ? backlog.jira_project_key : project;

  async function run() {
    const plan: Step[] = backlog.epics.map((epic) => ({ epicId: epic.id, title: epic.title, state: "waiting" }));
    setSteps(plan);
    setRunning(true);
    setError(null);
    try {
      for (const step of plan) {
        step.state = "running";
        setSteps([...plan]);
        const result = await poApi.push(backlog.id, target, step.epicId);
        step.result = result;
        step.state = result.errors.length ? "failed" : "done";
        setSteps([...plan]);
        onProgress(result.backlog);
      }
    } catch (cause) {
      for (const step of plan) if (step.state === "running") step.state = "failed";
      setSteps([...plan]);
      setError(cause);
    } finally {
      setRunning(false);
    }
  }

  function close() {
    if (running) return;
    setSteps(null);
    setError(null);
    onClose();
  }

  const results = (steps ?? []).flatMap((step) => (step.result ? [step.result] : []));
  const sum = (key: "created" | "updated" | "unchanged") => results.reduce((total, result) => total + result[key], 0);
  const refused = results.flatMap((result) => result.errors);
  const finished = steps !== null && !running;

  return (
    <Dialog
      open={open}
      onClose={close}
      title="Envoyer dans Jira"
      description={`${plural(counts.epics, "epic")} et ${plural(counts.stories, "story", "stories")}. Un ticket déjà créé est mis à jour, jamais dupliqué.`}
    >
      <div className="space-y-4">
        {steps === null ? (
          <>
            {locked ? (
              <Notice tone="info" title={`Projet ${backlog.jira_project_key}`}>
                {counts.pushed} ticket(s) de ce backlog existent déjà dans ce projet : la suite y est envoyée aussi.
              </Notice>
            ) : (
              <JiraProjectPicker value={project} onChange={setProject} />
            )}
            {blockers.length > 0 && (
              <Notice tone="warn" title="À corriger avant l'envoi">
                <ul className="list-disc pl-4">
                  {blockers.map((text) => (
                    <li key={text}>{text}</li>
                  ))}
                </ul>
              </Notice>
            )}
            <p className="text-sm text-muted">
              Les tickets sont créés au nom du compte Jira du portail, avec l'étiquette <code>agent-po</code>. L'estimation et la
              priorité figurent dans la description de chaque story.
            </p>
          </>
        ) : (
          <>
            <ol className="space-y-1.5" aria-live="polite">
              {steps.map((step) => (
                <li key={step.epicId} className="flex items-start gap-2 text-sm">
                  {step.state === "running" ? (
                    <LoaderCircle className="mt-0.5 size-4 shrink-0 animate-spin text-accent" aria-hidden />
                  ) : step.state === "done" ? (
                    <CircleCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden />
                  ) : step.state === "failed" ? (
                    <CircleX className="mt-0.5 size-4 shrink-0 text-bad" aria-hidden />
                  ) : (
                    <span className="mt-1.5 ml-1 size-2 shrink-0 rounded-full bg-line" aria-hidden />
                  )}
                  <span className="min-w-0 flex-1 truncate">{step.title || "Epic sans titre"}</span>
                  {step.result && (
                    <span className="shrink-0 text-muted">
                      {step.result.created} créé(s), {step.result.updated} mis à jour
                    </span>
                  )}
                </li>
              ))}
            </ol>
            {finished && error === null && refused.length === 0 && (
              <Notice tone="ok" title="Backlog envoyé dans Jira">
                {sum("created")} ticket(s) créé(s), {sum("updated")} mis à jour, {sum("unchanged")} déjà à jour.{" "}
                {jira.data?.base_url && (
                  <ExternalLink href={`${jira.data.base_url}/browse/${target}`}>Ouvrir le projet {target}</ExternalLink>
                )}
              </Notice>
            )}
            {refused.length > 0 && (
              <Notice tone="bad" title={`${refused.length} ticket(s) refusé(s) par Jira`}>
                <ul className="list-disc pl-4">
                  {refused.map((item) => (
                    <li key={item.id}>
                      {item.title} : {item.message}
                    </li>
                  ))}
                </ul>
              </Notice>
            )}
            {error !== null && <ErrorNotice error={error} />}
          </>
        )}

        <div className="flex justify-end gap-2">
          <Button onClick={close} disabled={running}>
            {finished ? "Fermer" : "Annuler"}
          </Button>
          {(steps === null || (finished && (error !== null || refused.length > 0))) && (
            <Button
              variant="primary"
              loading={running}
              disabled={!target || blockers.length > 0 || !jira.data?.connected}
              icon={<Send className="size-4" aria-hidden />}
              onClick={() => void run()}
            >
              {steps === null ? "Envoyer" : "Réessayer"}
            </Button>
          )}
        </div>
      </div>
    </Dialog>
  );
}
