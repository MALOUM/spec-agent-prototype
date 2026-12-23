import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileText, Upload, X } from "lucide-react";
import { type DragEvent, type FormEvent, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { Button, Card, CardHeader, ErrorNotice, Field, Input, Notice, PageHeader, Textarea } from "../../../components/ui";
import { cn } from "../../../lib/cn";
import { formatNumber } from "../../../lib/format";
import { poApi } from "../api";
import { MAX_DOCUMENT_CHARS, titleFromFilename } from "../backlog";
import { poPath } from "../paths";

const ACCEPTED = /\.(md|markdown|mdx|txt|text|rst|adoc)$/i;

export function NewBacklogPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [filename, setFilename] = useState("");
  const [content, setContent] = useState("");
  const [title, setTitle] = useState("");
  const [language, setLanguage] = useState("français");
  const [fileError, setFileError] = useState("");
  const [dragging, setDragging] = useState(false);

  const create = useMutation({
    mutationFn: () =>
      poApi.create({ title: title.trim(), document_name: filename, content, language: language.trim() }),
    onSuccess: (backlog) => {
      void queryClient.invalidateQueries({ queryKey: ["po", "backlogs"] });
      void navigate(poPath(`/backlogs/${backlog.id}`));
    },
  });

  async function load(file: File | undefined) {
    if (!file) return;
    setFileError("");
    if (!ACCEPTED.test(file.name) && !file.type.startsWith("text/")) {
      setFileError("Format non pris en charge : déposez un fichier Markdown (.md) ou texte (.txt).");
      return;
    }
    const text = await file.text();
    if (text.includes("\u0000")) {
      setFileError("Ce fichier n'est pas du texte. Exportez le document en Markdown ou en texte.");
      return;
    }
    if (text.length > MAX_DOCUMENT_CHARS) {
      setFileError("Document trop volumineux (plus d'un million de caractères).");
      return;
    }
    setFilename(file.name);
    setContent(text);
    setTitle((current) => current || titleFromFilename(file.name));
  }

  function drop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    void load(event.dataTransfer.files[0]);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (ready) create.mutate();
  }

  const tooShort = content.trim().length > 0 && content.trim().length < 40;
  const ready = content.trim().length >= 40 && title.trim().length > 0 && !create.isPending;

  return (
    <>
      <PageHeader
        title="Nouveau backlog"
        description="L'agent lit le document, le découpe en epics, puis rédige les user stories de chaque epic."
        back={
          <Link to={poPath()} className="text-muted hover:text-ink">
            ← Backlogs
          </Link>
        }
      />
      <form onSubmit={submit} className="max-w-3xl space-y-5">
        <Card>
          <CardHeader title="1. Document" description="Une spécification en Markdown ou en texte brut." />
          <div className="space-y-4 p-5">
            {filename ? (
              <div className="flex items-center gap-3 rounded-xl border border-line bg-raised/50 px-4 py-3">
                <FileText className="size-5 shrink-0 text-accent" aria-hidden />
                <div className="min-w-0 flex-1">
                  <p className="truncate font-medium">{filename}</p>
                  <p className="text-sm text-muted">{formatNumber(content.length)} caractères</p>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  icon={<X className="size-4" aria-hidden />}
                  onClick={() => {
                    setFilename("");
                    setContent("");
                  }}
                >
                  Retirer
                </Button>
              </div>
            ) : (
              <>
                <div
                  onDragOver={(event) => {
                    event.preventDefault();
                    setDragging(true);
                  }}
                  onDragLeave={() => setDragging(false)}
                  onDrop={drop}
                  className={cn(
                    "flex flex-col items-center gap-2 rounded-xl border-2 border-dashed px-6 py-8 text-center transition-colors",
                    dragging ? "border-accent bg-accent-soft/40" : "border-line",
                  )}
                >
                  <Upload className="size-6 text-faint" aria-hidden />
                  <p className="font-medium">Déposez la spécification ici</p>
                  <p className="text-sm text-muted">Fichier .md ou .txt, un million de caractères au plus.</p>
                  <Button size="sm" onClick={() => input.current?.click()}>
                    Choisir un fichier
                  </Button>
                  <input
                    ref={input}
                    type="file"
                    accept=".md,.markdown,.mdx,.txt,.text,.rst,.adoc,text/markdown,text/plain"
                    className="sr-only"
                    aria-label="Fichier de la spécification"
                    onChange={(event) => {
                      void load(event.target.files?.[0]);
                      event.target.value = "";
                    }}
                  />
                </div>
                <Field
                  label="Ou collez le texte"
                  error={tooShort ? "Le document est trop court pour en tirer un backlog." : undefined}
                >
                  {(props) => (
                    <Textarea
                      {...props}
                      rows={6}
                      value={content}
                      maxLength={MAX_DOCUMENT_CHARS}
                      onChange={(event) => setContent(event.target.value)}
                      placeholder="# Ma spécification…"
                      className="font-mono text-[13px]"
                    />
                  )}
                </Field>
              </>
            )}
            {fileError && <Notice tone="bad" title={fileError} />}
          </div>
        </Card>

        <Card>
          <CardHeader title="2. Backlog" />
          <div className="grid gap-4 p-5 sm:grid-cols-[2fr_1fr]">
            <Field label="Titre du backlog">
              {(props) => (
                <Input {...props} value={title} maxLength={160} onChange={(event) => setTitle(event.target.value)} required />
              )}
            </Field>
            <Field label="Langue de rédaction">
              {(props) => (
                <Input {...props} value={language} maxLength={40} onChange={(event) => setLanguage(event.target.value)} />
              )}
            </Field>
          </div>
        </Card>

        {create.isError && <ErrorNotice error={create.error} />}
        <div className="flex items-center gap-3">
          <Button type="submit" variant="primary" disabled={!ready} loading={create.isPending}>
            Générer le backlog
          </Button>
          <p className="text-sm text-muted">Rien n'est envoyé dans Jira à cette étape.</p>
        </div>
      </form>
    </>
  );
}
