import { useMutation } from "@tanstack/react-query";
import { ArrowLeft, Sparkles } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link, useNavigate } from "react-router";

import { useToast } from "../../../components/toast";
import { Button, Card, CardHeader, Field, Input, PageHeader, Select } from "../../../components/ui";
import { qaApi } from "../api";
import { DocumentDrop } from "../components/DocumentDrop";
import { MAX_CONTEXT_DOCUMENTS } from "../labels";
import { qaPath } from "../paths";
import type { UploadedDocument } from "../types";

const LANGUAGES = ["français", "anglais", "espagnol", "allemand", "italien", "portugais"];

export function NewCampaignPage() {
  const navigate = useNavigate();
  const toast = useToast();
  const [spec, setSpec] = useState<UploadedDocument[]>([]);
  const [context, setContext] = useState<UploadedDocument[]>([]);
  const [name, setName] = useState("");
  const [language, setLanguage] = useState(LANGUAGES[0] ?? "français");

  const create = useMutation({
    mutationFn: () => {
      const document = spec[0];
      if (!document) throw new Error("Chargez la spécification.");
      return qaApi.createCampaign({ name: name.trim(), language, spec: document, context });
    },
    onSuccess: (campaign) => void navigate(qaPath(`/campagnes/${campaign.id}`)),
    onError: (error) => toast.error(error),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    if (spec.length > 0) create.mutate();
  }

  return (
    <>
      <PageHeader
        title="Nouvelle campagne"
        description="L'agent lit la spécification en entier et en relève toutes les exigences. Vous choisirez ensuite celles à tester."
        back={
          <Link to={qaPath()} className="inline-flex items-center gap-1.5 text-sm text-muted hover:text-ink">
            <ArrowLeft className="size-4" aria-hidden />
            Campagnes
          </Link>
        }
      />
      <form onSubmit={submit} className="mx-auto max-w-3xl space-y-6">
        <Card>
          <CardHeader title="1. Spécification" description="Le document dont les exigences seront extraites." />
          <div className="p-5">
            <DocumentDrop documents={spec} onChange={setSpec} label="Déposez la spécification ici" />
          </div>
        </Card>
        <Card>
          <CardHeader
            title="2. Documents de contexte (facultatif)"
            description="Règles métier, glossaire, normes, comptes rendus : l'agent s'en sert pour préciser les exigences et pour écrire des tests plus justes. Vous pourrez en ajouter plus tard."
          />
          <div className="p-5">
            <DocumentDrop documents={context} onChange={setContext} max={MAX_CONTEXT_DOCUMENTS} label="Déposez les documents de contexte ici" />
          </div>
        </Card>
        <Card>
          <CardHeader title="3. Campagne" />
          <div className="grid gap-4 p-5 sm:grid-cols-2">
            <Field label="Nom" hint="Vide : le nom du document.">
              {(props) => <Input {...props} value={name} maxLength={120} onChange={(event) => setName(event.target.value)} />}
            </Field>
            <Field label="Langue des exigences et des tests" hint="Les mots-clés Gherkin restent en anglais (Given, When, Then).">
              {(props) => (
                <Select {...props} value={language} onChange={(event) => setLanguage(event.target.value)}>
                  {LANGUAGES.map((item) => (
                    <option key={item} value={item}>
                      {item}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          </div>
        </Card>
        <div className="flex justify-end">
          <Button
            type="submit"
            variant="primary"
            disabled={spec.length === 0}
            loading={create.isPending}
            icon={<Sparkles className="size-4" aria-hidden />}
          >
            Extraire les exigences
          </Button>
        </div>
      </form>
    </>
  );
}
