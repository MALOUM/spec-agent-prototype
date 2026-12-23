import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Rocket, Undo2 } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link, useParams } from "react-router";

import { specPath } from "../paths";
import { useUser } from "../../../auth/AuthContext";
import { useToast } from "../../../components/toast";
import { Badge, Button, Card, CardHeader, Dialog, ErrorNotice, ExternalLink, Field, Input, Notice, PageHeader, Select, Spinner, Textarea } from "../../../components/ui";
import { api } from "../../../lib/api";
import type { Prompt } from "../../../lib/types";

function variablesIn(text: string): string[] {
  return [...new Set([...text.matchAll(/\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}/g)].map((match) => match[1] ?? ""))].filter(Boolean);
}

function Editor({ prompt, onPickVersion }: { prompt: Prompt; onPickVersion: (version: number | undefined) => void }) {
  const user = useUser();
  const toast = useToast();
  const queryClient = useQueryClient();
  const admin = user.role === "admin";
  const [text, setText] = useState(prompt.text);
  const [message, setMessage] = useState("");
  const [confirming, setConfirming] = useState(false);

  const latest = Math.max(...prompt.versions, prompt.version);
  const inProduction = prompt.labels.includes("production");
  const used = variablesIn(text);
  const missing = prompt.variables.filter((variable) => !used.includes(variable));
  const unknown = used.filter((variable) => !prompt.variables.includes(variable));
  const dirty = text !== prompt.text;

  // Une ancienne version affichée sans retouche : on la remet en production telle quelle.
  const restoring = !dirty && !inProduction;
  const blocked = unknown.length > 0 || missing.length > 0 || !text.trim();
  const publish = useMutation({
    mutationFn: () =>
      restoring ? api.restorePrompt(prompt.name, prompt.version) : api.publishPrompt(prompt.name, text, message.trim()),
    onSettled: () => setConfirming(false),
    onSuccess: (saved) => {
      toast.success(`Version ${saved.version} publiée en production.`);
      setMessage("");
      void queryClient.invalidateQueries({ queryKey: ["prompts"] });
      void queryClient.invalidateQueries({ queryKey: ["prompt", prompt.name] });
      onPickVersion(undefined);
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    if (admin && !blocked && (dirty || restoring)) setConfirming(true);
  }

  return (
    <form onSubmit={submit} className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_320px]">
      <Card>
        <CardHeader
          title={
            <span className="flex flex-wrap items-center gap-2">
              Version {prompt.version}
              {inProduction ? <Badge tone="ok">production</Badge> : <Badge>ancienne version</Badge>}
            </span>
          }
          description={prompt.commit_message || undefined}
          action={
            <Select
              aria-label="Version affichée"
              value={String(prompt.version)}
              onChange={(event) => {
                const picked = Number(event.target.value);
                onPickVersion(picked === latest ? undefined : picked);
              }}
            >
              {[...prompt.versions].sort((a, b) => b - a).map((version) => (
                <option key={version} value={version}>
                  Version {version}
                </option>
              ))}
            </Select>
          }
        />
        <div className="space-y-4 p-5">
          <Field label="Texte du prompt" hint="Les variables s'écrivent {{nom}} et sont remplies par l'agent.">
            {(props) => (
              <Textarea
                {...props}
                value={text}
                onChange={(event) => setText(event.target.value)}
                rows={22}
                maxLength={50_000}
                spellCheck={false}
                readOnly={!admin}
                className="font-mono text-[13px] leading-relaxed"
              />
            )}
          </Field>
          {unknown.length > 0 && (
            <Notice tone="bad" title="Variable inconnue">
              {unknown.map((variable) => `{{${variable}}}`).join(", ")} : l'agent ne sait pas la remplir.
            </Notice>
          )}
          {missing.length > 0 && (
            <Notice tone="bad" title="Variable attendue absente">
              {missing.map((variable) => `{{${variable}}}`).join(", ")} n'apparaît plus dans le texte : l'information
              correspondante ne serait plus transmise au modèle. Remettez-la pour pouvoir publier.
            </Notice>
          )}
          {publish.isError && <ErrorNotice error={publish.error} />}
        </div>
      </Card>

      <div className="space-y-5">
        <Card>
          <CardHeader title="Publier" />
          <div className="space-y-4 p-5">
            {admin ? (
              <>
                <Field label="Note de version" hint="Visible dans l'historique Langfuse.">
                  {(props) => (
                    <Input
                      {...props}
                      value={message}
                      onChange={(event) => setMessage(event.target.value)}
                      maxLength={200}
                      placeholder="Ce qui change et pourquoi"
                    />
                  )}
                </Field>
                <Button
                  type="submit"
                  variant="primary"
                  className="w-full"
                  loading={publish.isPending}
                  disabled={(!dirty && inProduction) || blocked}
                  icon={dirty || inProduction ? <Rocket className="size-4" aria-hidden /> : <Undo2 className="size-4" aria-hidden />}
                >
                  {dirty || inProduction ? "Publier en production" : `Revenir à la version ${prompt.version}`}
                </Button>
                <p className="text-xs text-muted">
                  Une publication crée une nouvelle version. Les runs en cours gardent la leur ; les suivants et les
                  régénérations prennent la nouvelle.
                </p>
              </>
            ) : (
              <p className="text-sm text-muted">Seuls les administrateurs peuvent publier une nouvelle version.</p>
            )}
          </div>
        </Card>
        <Card>
          <CardHeader title="Variables" />
          <div className="p-5 text-sm">
            {prompt.variables.length === 0 ? (
              <p className="text-muted">Ce prompt n'attend aucune variable.</p>
            ) : (
              <ul className="space-y-1.5">
                {prompt.variables.map((variable) => (
                  <li key={variable} className="flex items-center justify-between gap-2">
                    <code className="rounded bg-raised px-1.5 py-0.5 text-xs">{`{{${variable}}}`}</code>
                    <span className={used.includes(variable) ? "text-xs text-ok" : "text-xs text-warn"}>
                      {used.includes(variable) ? "utilisée" : "absente"}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {prompt.url && (
              <p className="mt-4 border-t border-line pt-4">
                <ExternalLink href={prompt.url}>Voir dans Langfuse</ExternalLink>
              </p>
            )}
          </div>
        </Card>
      </div>
      <Dialog
        open={confirming}
        onClose={() => setConfirming(false)}
        title={restoring ? `Revenir à la version ${prompt.version} ?` : "Publier en production ?"}
        description="Les prochains runs et les prochaines régénérations utiliseront ce texte dès maintenant."
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirming(false)}>
              Annuler
            </Button>
            <Button variant="primary" loading={publish.isPending} onClick={() => publish.mutate()}>
              {restoring ? "Remettre en production" : "Publier"}
            </Button>
          </>
        }
      >
        <p className="text-sm text-muted">
          Prompt <span className="font-mono text-ink">{prompt.name}</span>. La version actuelle reste dans l'historique :
          vous pourrez y revenir depuis la liste des versions.
        </p>
      </Dialog>
    </form>
  );
}

export function PromptPage() {
  const { name = "" } = useParams();
  const [version, setVersion] = useState<number | undefined>(undefined);
  const query = useQuery({
    queryKey: ["prompt", name, version ?? "production"],
    queryFn: () => api.prompt(name, version),
    placeholderData: keepPreviousData,
  });
  return (
    <>
      <PageHeader
        back={
          <Link to={specPath("/prompts")} className="inline-flex min-h-6 items-center gap-1.5 text-muted hover:text-ink">
            <ArrowLeft className="size-4" aria-hidden />
            Prompts
          </Link>
        }
        title={<span className="font-mono text-xl">{name}</span>}
        description={query.data?.description}
      />
      {query.isPending ? (
        <Spinner />
      ) : query.isError ? (
        <ErrorNotice error={query.error} retry={() => void query.refetch()} />
      ) : (
        <Editor key={`${query.data.name}:${query.data.version}`} prompt={query.data} onPickVersion={setVersion} />
      )}
    </>
  );
}
