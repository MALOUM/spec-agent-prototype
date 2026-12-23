import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Copy, Save, Trash2 } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import { specPath } from "../paths";
import { useUser } from "../../../auth/AuthContext";
import { useToast } from "../../../components/toast";
import { Button, Card, CardHeader, Dialog, ErrorNotice, Field, Input, Notice, PageHeader, Spinner, Textarea } from "../../../components/ui";
import { api, ApiError } from "../../../lib/api";
import type { Template } from "../../../lib/types";

const STARTER = `# Spécification technique

## Vue d'ensemble
<!-- Rôle du système, public visé, périmètre. Deux ou trois paragraphes. -->

## Architecture
<!-- Composants principaux et leurs échanges. Ajoute un diagramme Mermaid. -->

## Modèle de données
<!-- Entités, relations, stockage. -->
`;

function useDebounced<T>(value: T, delay: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}

function Preview({ content }: { content: string }) {
  const debounced = useDebounced(content, 400);
  const query = useQuery({
    queryKey: ["template-preview", debounced],
    queryFn: ({ signal }) => api.previewTemplate(debounced, signal),
    enabled: debounced.trim().length > 0,
    staleTime: Infinity,
    retry: false,
    placeholderData: keepPreviousData,
  });

  if (!debounced.trim()) return <p className="p-5 text-sm text-muted">Écrivez un plan pour voir son découpage.</p>;
  if (query.isError) {
    const invalid = query.error instanceof ApiError && query.error.status === 422;
    return (
      <div className="p-5">
        {invalid ? <Notice tone="warn" title="Template incomplet">{query.error.message}</Notice> : <ErrorNotice error={query.error} />}
      </div>
    );
  }
  if (!query.data) return <Spinner />;
  return (
    <ol className="divide-y divide-line">
      {query.data.sections.map((section, index) => (
        <li key={`${section.id}-${index}`} className="px-5 py-3.5">
          <p className="flex items-baseline gap-2 font-medium">
            <span className="text-sm text-faint tabular-nums">{index + 1}</span>
            {section.title}
          </p>
          {section.instructions ? (
            <p className="mt-1 text-sm whitespace-pre-line text-muted">{section.instructions}</p>
          ) : (
            <p className="mt-1 text-sm text-warn">Aucune consigne : l'agent n'aura que le titre pour se guider.</p>
          )}
          {section.static_text && (
            <p className="mt-1.5 line-clamp-2 border-l-2 border-line pl-3 text-xs text-faint">
              Texte fixe conservé : {section.static_text}
            </p>
          )}
        </li>
      ))}
    </ol>
  );
}

function Editor({ template }: { template: Template | null }) {
  const user = useUser();
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [name, setName] = useState(template?.name ?? "");
  const [description, setDescription] = useState(template?.description ?? "");
  const [content, setContent] = useState(template?.content ?? STARTER);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const readOnly = template !== null && (template.is_default || (user.role !== "admin" && template.created_by !== user.id));
  const dirty =
    template === null || name !== template.name || description !== template.description || content !== template.content;

  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), description: description.trim(), content };
      return template ? api.updateTemplate(template.id, body) : api.createTemplate(body);
    },
    onSuccess: (saved) => {
      toast.success(template ? "Template enregistré." : "Template créé.");
      void queryClient.invalidateQueries({ queryKey: ["templates"] });
      queryClient.setQueryData(["template", saved.id], saved);
      if (!template) void navigate(specPath(`/templates/${saved.id}`), { replace: true });
    },
  });
  const duplicate = useMutation({
    mutationFn: () => api.createTemplate({ name: `${name.trim()} (copie)`.slice(0, 120), description: description.trim(), content }),
    onSuccess: (saved) => {
      toast.success("Copie créée : elle est modifiable.");
      void queryClient.invalidateQueries({ queryKey: ["templates"] });
      void navigate(specPath(`/templates/${saved.id}`));
    },
    onError: (error) => toast.error(error),
  });
  const remove = useMutation({
    mutationFn: () => api.deleteTemplate(template?.id ?? ""),
    onSuccess: () => {
      toast.success("Template supprimé.");
      void queryClient.invalidateQueries({ queryKey: ["templates"] });
      void navigate(specPath("/templates"));
    },
    onError: (error) => toast.error(error),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!readOnly) save.mutate();
  }

  return (
    <form onSubmit={submit}>
      <PageHeader
        back={
          <Link to={specPath("/templates")} className="inline-flex min-h-6 items-center gap-1.5 text-muted hover:text-ink">
            <ArrowLeft className="size-4" aria-hidden />
            Templates
          </Link>
        }
        title={template ? template.name : "Nouveau template"}
        description={template ? undefined : "Décrivez le plan de la spécification ; le découpage s'affiche à droite pendant la saisie."}
        actions={
          <>
            {template && (
              <Button loading={duplicate.isPending} onClick={() => duplicate.mutate()} icon={<Copy className="size-4" aria-hidden />}>
                Dupliquer
              </Button>
            )}
            {template && !readOnly && (
              <Button variant="danger" onClick={() => setConfirmDelete(true)} icon={<Trash2 className="size-4" aria-hidden />}>
                Supprimer
              </Button>
            )}
            {!readOnly && (
              <Button
                type="submit"
                variant="primary"
                loading={save.isPending}
                disabled={!dirty || !name.trim() || !content.trim()}
                icon={<Save className="size-4" aria-hidden />}
              >
                Enregistrer
              </Button>
            )}
          </>
        }
      />

      {readOnly && (
        <div className="mb-5">
          <Notice tone="info" title="Lecture seule">
            {template?.is_default
              ? "Ce template est fourni avec l'application. Dupliquez-le pour l'adapter."
              : "Seuls son auteur et les administrateurs peuvent modifier ce template. Vous pouvez le dupliquer."}
          </Notice>
        </div>
      )}
      {save.isError && (
        <div className="mb-5">
          <ErrorNotice error={save.error} />
        </div>
      )}

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <Card>
          <div className="space-y-4 p-5">
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Nom">
                {(props) => (
                  <Input {...props} value={name} onChange={(event) => setName(event.target.value)} maxLength={120} required readOnly={readOnly} />
                )}
              </Field>
              <Field label="Description">
                {(props) => (
                  <Input
                    {...props}
                    value={description}
                    onChange={(event) => setDescription(event.target.value)}
                    maxLength={500}
                    readOnly={readOnly}
                  />
                )}
              </Field>
            </div>
            <Field
              label="Plan en Markdown"
              hint="« ## Titre » ouvre une section. Un commentaire <!-- … --> donne les consignes. Le reste du texte est conservé tel quel."
            >
              {(props) => (
                <Textarea
                  {...props}
                  value={content}
                  onChange={(event) => setContent(event.target.value)}
                  rows={24}
                  maxLength={100_000}
                  spellCheck={false}
                  readOnly={readOnly}
                  className="font-mono text-[13px] leading-relaxed"
                />
              )}
            </Field>
          </div>
        </Card>
        <Card className="self-start overflow-hidden xl:sticky xl:top-6">
          <CardHeader title="Découpage" description="Ce que l'agent recevra, section par section." />
          <div className="max-h-[70vh] overflow-y-auto">
            <Preview content={content} />
          </div>
        </Card>
      </div>

      <Dialog
        open={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        title="Supprimer ce template ?"
        description="Les spécifications déjà générées avec lui ne sont pas touchées."
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmDelete(false)}>
              Conserver
            </Button>
            <Button variant="danger" loading={remove.isPending} onClick={() => remove.mutate()}>
              Supprimer
            </Button>
          </>
        }
      >
        <p className="text-sm text-muted">« {template?.name} » sera retiré de la liste.</p>
      </Dialog>
    </form>
  );
}

export function TemplateEditorPage() {
  const { templateId } = useParams();
  const query = useQuery({
    queryKey: ["template", templateId],
    queryFn: () => api.template(templateId ?? ""),
    enabled: Boolean(templateId),
  });
  if (!templateId) return <Editor key="new" template={null} />;
  if (query.isPending) return <Spinner />;
  if (query.isError) return <ErrorNotice error={query.error} retry={() => void query.refetch()} />;
  return <Editor key={`${query.data.id}:${query.data.updated_at}`} template={query.data} />;
}
