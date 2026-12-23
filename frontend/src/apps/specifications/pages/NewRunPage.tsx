import { useMutation, useQuery } from "@tanstack/react-query";
import { ArrowLeft, Check, FileArchive, FolderGit2, Sparkles, Upload as UploadIcon, X } from "lucide-react";
import { type DragEvent, type FormEvent, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { specPath } from "../paths";
import { useToast } from "../../../components/toast";
import { Button, Card, CardHeader, ErrorNotice, Field, Input, Notice, PageHeader, Select, Spinner } from "../../../components/ui";
import { api, errorMessage } from "../../../lib/api";
import { cn } from "../../../lib/cn";
import { formatBytes } from "../../../lib/format";
import type { Upload } from "../../../lib/types";

const LANGUAGES = ["français", "anglais", "espagnol", "allemand", "italien", "portugais"];
const REPO_PATTERN = /^(https?:\/\/)?(www\.)?(github\.com\/)?[A-Za-z0-9][A-Za-z0-9-]*\/[A-Za-z0-9._-]+(\.git)?\/?$/;

type Source = "github" | "zip";

function ZipDrop({
  upload,
  onUploaded,
  onClear,
  maxMb,
}: {
  upload: Upload | null;
  onUploaded: (upload: Upload) => void;
  onClear: () => void;
  maxMb: number;
}) {
  const input = useRef<HTMLInputElement>(null);
  const abort = useRef<AbortController | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [over, setOver] = useState(false);

  async function send(file: File | undefined) {
    if (!file) return;
    setError("");
    if (!file.name.toLowerCase().endsWith(".zip")) {
      setError("Choisissez une archive .zip.");
      return;
    }
    if (file.size > maxMb * 1024 * 1024) {
      setError(`Archive trop volumineuse (${formatBytes(file.size)}, maximum ${maxMb} Mo).`);
      return;
    }
    abort.current = new AbortController();
    setProgress(0);
    try {
      onUploaded(await api.uploadZip(file, setProgress, abort.current.signal));
    } catch (cause) {
      if (!(cause instanceof DOMException && cause.name === "AbortError")) setError(errorMessage(cause));
    } finally {
      setProgress(null);
    }
  }

  function drop(event: DragEvent) {
    event.preventDefault();
    setOver(false);
    void send(event.dataTransfer.files[0]);
  }

  if (upload) {
    return (
      <div className="flex items-center gap-3 rounded-xl border border-ok/30 bg-ok-soft px-4 py-3">
        <FileArchive className="size-5 shrink-0 text-ok" aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="truncate font-medium">{upload.filename}</p>
          <p className="text-sm text-muted">
            {formatBytes(upload.size)} · {upload.files} fichiers
          </p>
        </div>
        <Button size="sm" variant="ghost" onClick={onClear} icon={<X className="size-4" aria-hidden />}>
          Retirer
        </Button>
      </div>
    );
  }

  return (
    <div>
      <div
        onDragOver={(event) => {
          event.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={drop}
        className={cn(
          "flex flex-col items-center rounded-xl border-2 border-dashed px-6 py-8 text-center transition-colors",
          over ? "border-accent bg-accent-soft" : "border-line bg-raised/40",
        )}
      >
        <UploadIcon className="mb-3 size-6 text-faint" aria-hidden />
        {progress === null ? (
          <>
            <p className="font-medium">Glissez l'archive zip du dépôt ici</p>
            <p className="mt-1 text-sm text-muted">ou</p>
            <Button className="mt-2" size="sm" onClick={() => input.current?.click()}>
              Choisir un fichier
            </Button>
            <p className="mt-3 text-xs text-faint">Zip uniquement, {maxMb} Mo au plus. Le contenu est lu, jamais exécuté.</p>
          </>
        ) : (
          <div className="w-full max-w-xs">
            <p className="font-medium">Envoi en cours… {Math.round(progress * 100)} %</p>
            <div
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={Math.round(progress * 100)}
              className="mt-3 h-1.5 overflow-hidden rounded-full bg-line"
            >
              <div className="h-full rounded-full bg-accent transition-[width]" style={{ width: `${progress * 100}%` }} />
            </div>
            <Button className="mt-3" size="sm" variant="ghost" onClick={() => abort.current?.abort()}>
              Annuler
            </Button>
          </div>
        )}
        <input
          ref={input}
          type="file"
          accept=".zip,application/zip"
          className="sr-only"
          aria-label="Archive zip du dépôt"
          onChange={(event) => {
            void send(event.target.files?.[0]);
            event.target.value = "";
          }}
        />
      </div>
      {error && <p className="mt-2 text-sm text-bad">{error}</p>}
    </div>
  );
}

export function NewRunPage() {
  const navigate = useNavigate();
  const toast = useToast();
  const templates = useQuery({ queryKey: ["templates"], queryFn: api.templates });
  const system = useQuery({ queryKey: ["system"], queryFn: api.systemStatus, staleTime: 60_000 });

  const [source, setSource] = useState<Source>("github");
  const [repo, setRepo] = useState("");
  const [ref, setRef] = useState("");
  const [upload, setUpload] = useState<Upload | null>(null);
  const [label, setLabel] = useState("");
  const [templateId, setTemplateId] = useState("");
  const [language, setLanguage] = useState("français");
  const [touched, setTouched] = useState(false);

  const selectedId = templateId || templates.data?.find((t) => t.is_default)?.id || templates.data?.[0]?.id || "";
  const selected = templates.data?.find((t) => t.id === selectedId);
  const repoError = touched && source === "github" && !REPO_PATTERN.test(repo.trim()) ? "Attendu : propriétaire/nom ou une URL github.com." : "";
  const ready = Boolean(selectedId) && (source === "github" ? REPO_PATTERN.test(repo.trim()) : upload !== null);

  const create = useMutation({
    mutationFn: () =>
      api.createRun({
        repo: source === "github" ? repo.trim() : label.trim() || upload?.filename.replace(/\.zip$/i, "") || "",
        ref: source === "github" ? ref.trim() : "",
        zip_key: source === "zip" ? (upload?.key ?? "") : "",
        template_id: selectedId,
        language,
      }),
    onSuccess: (run) => {
      toast.success("Run lancé.");
      void navigate(specPath(`/runs/${run.id}`));
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (ready) create.mutate();
  }

  const downServices = system.data?.services.filter((s) => !s.ok && ["hatchet", "litellm", "storage"].includes(s.name)) ?? [];

  return (
    <>
      <PageHeader
        back={
          <Link to={specPath()} className="inline-flex min-h-6 items-center gap-1.5 text-muted hover:text-ink">
            <ArrowLeft className="size-4" aria-hidden />
            Spécifications
          </Link>
        }
        title="Nouvelle spécification"
        description="Trois choix : le dépôt à lire, le template à suivre, la langue de rédaction."
      />

      {downServices.length > 0 && (
        <div className="mb-5">
          <Notice tone="warn" title="Un service nécessaire ne répond pas">
            {downServices.map((s) => s.label).join(", ")}. Le run risque d'échouer ; voir l'écran Observabilité.
          </Notice>
        </div>
      )}

      <form onSubmit={submit} className="space-y-5" noValidate>
        <Card>
          <CardHeader title="1. Dépôt à analyser" description="Le dépôt est archivé puis lu en lecture seule." />
          <div className="space-y-4 p-5">
            <div role="radiogroup" aria-label="Origine du dépôt" className="grid gap-3 sm:grid-cols-2">
              {(
                [
                  { id: "github", title: "Dépôt GitHub", text: "Public, ou privé si un jeton est configuré.", Icon: FolderGit2 },
                  { id: "zip", title: "Archive zip", text: "Pour un dépôt hors de GitHub ou une copie locale.", Icon: FileArchive },
                ] as const
              ).map(({ id, title, text, Icon }) => (
                <button
                  key={id}
                  type="button"
                  role="radio"
                  aria-checked={source === id}
                  onClick={() => setSource(id)}
                  className={cn(
                    "flex items-start gap-3 rounded-xl border px-4 py-3 text-left transition-colors",
                    source === id ? "border-accent bg-accent-soft" : "border-line hover:bg-raised",
                  )}
                >
                  <Icon className={cn("mt-0.5 size-5 shrink-0", source === id ? "text-accent" : "text-faint")} aria-hidden />
                  <span>
                    <span className="block font-medium">{title}</span>
                    <span className="block text-sm text-muted">{text}</span>
                  </span>
                </button>
              ))}
            </div>

            {source === "github" ? (
              <div className="grid gap-4 sm:grid-cols-[2fr_1fr]">
                <Field label="Dépôt" error={repoError} hint="Par exemple pallets/itsdangerous, ou l'URL du dépôt.">
                  {(props) => (
                    <Input
                      {...props}
                      value={repo}
                      onChange={(event) => setRepo(event.target.value)}
                      onBlur={() => setTouched(true)}
                      placeholder="propriétaire/nom"
                      autoComplete="off"
                      spellCheck={false}
                      autoFocus
                    />
                  )}
                </Field>
                <Field label="Branche, tag ou commit" hint="Vide : branche par défaut.">
                  {(props) => (
                    <Input
                      {...props}
                      value={ref}
                      onChange={(event) => setRef(event.target.value)}
                      placeholder="main"
                      autoComplete="off"
                      spellCheck={false}
                      maxLength={200}
                    />
                  )}
                </Field>
              </div>
            ) : (
              <div className="space-y-4">
                <ZipDrop
                  upload={upload}
                  onUploaded={(result) => {
                    setUpload(result);
                    setLabel((current) => current || result.filename.replace(/\.zip$/i, ""));
                  }}
                  onClear={() => setUpload(null)}
                  maxMb={system.data?.max_upload_mb ?? 200}
                />
                {upload && (
                  <Field label="Nom affiché" hint="Sert de titre à la spec et au run.">
                    {(props) => (
                      <Input {...props} value={label} onChange={(event) => setLabel(event.target.value)} maxLength={100} />
                    )}
                  </Field>
                )}
              </div>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader
            title="2. Template"
            description="Chaque titre de niveau 2 du template devient une section rédigée par un agent."
            action={
              <Link to={specPath("/templates")} className="inline-flex min-h-6 items-center text-sm font-medium text-accent hover:underline">
                Gérer les templates
              </Link>
            }
          />
          <div className="p-5">
            {templates.isPending ? (
              <Spinner />
            ) : templates.isError ? (
              <ErrorNotice error={templates.error} retry={() => void templates.refetch()} />
            ) : (
              <>
                <div role="radiogroup" aria-label="Template" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  {templates.data.map((template) => {
                    const checked = template.id === selectedId;
                    return (
                      <button
                        key={template.id}
                        type="button"
                        role="radio"
                        aria-checked={checked}
                        onClick={() => setTemplateId(template.id)}
                        className={cn(
                          "relative rounded-xl border px-4 py-3 text-left transition-colors",
                          checked ? "border-accent bg-accent-soft" : "border-line hover:bg-raised",
                        )}
                      >
                        {checked && <Check className="absolute top-3 right-3 size-4 text-accent" aria-hidden />}
                        <span className="block pr-6 font-medium">{template.name}</span>
                        <span className="mt-0.5 block text-sm text-muted">
                          {template.sections.length} sections{template.is_default ? " · fourni" : ""}
                        </span>
                      </button>
                    );
                  })}
                </div>
                {selected && (
                  <ol className="mt-4 flex flex-wrap gap-2 text-sm">
                    {selected.sections.map((section, index) => (
                      <li key={section.id} className="rounded-full border border-line bg-surface px-3 py-1 text-muted">
                        <span className="mr-1.5 text-faint tabular-nums">{index + 1}</span>
                        {section.title}
                      </li>
                    ))}
                  </ol>
                )}
              </>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader title="3. Langue de rédaction" />
          <div className="max-w-xs p-5">
            <Field label="Langue">
              {(props) => (
                <Select {...props} value={language} onChange={(event) => setLanguage(event.target.value)}>
                  {LANGUAGES.map((name) => (
                    <option key={name} value={name}>
                      {name.charAt(0).toUpperCase() + name.slice(1)}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          </div>
        </Card>

        {create.isError && <ErrorNotice error={create.error} />}

        <div className="flex items-center justify-end gap-3">
          <Link to={specPath()} className="inline-flex min-h-6 items-center text-sm font-medium text-muted hover:text-ink">
            Annuler
          </Link>
          <Button
            type="submit"
            variant="primary"
            loading={create.isPending}
            disabled={!ready}
            icon={<Sparkles className="size-4" aria-hidden />}
          >
            Générer la spécification
          </Button>
        </div>
      </form>
    </>
  );
}
