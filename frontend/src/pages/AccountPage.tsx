import { useMutation } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { type FormEvent, useState } from "react";

import { useAuth, useUser } from "../auth/AuthContext";
import { useToast } from "../components/toast";
import { Badge, Button, Card, CardHeader, ErrorNotice, Field, Input, PageHeader } from "../components/ui";
import { api } from "../lib/api";
import { formatDateTime } from "../lib/format";

const MIN_PASSWORD = 12;

export function AccountPage() {
  const user = useUser();
  const { logout } = useAuth();
  const toast = useToast();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");

  const mismatch = confirm.length > 0 && confirm !== next ? "Les deux saisies diffèrent." : "";
  const tooShort = next.length > 0 && next.length < MIN_PASSWORD ? `${MIN_PASSWORD} caractères au moins.` : "";

  const mutation = useMutation({
    mutationFn: () => api.changePassword(current, next),
    onSuccess: () => {
      toast.success("Mot de passe changé. Reconnectez-vous.");
      void logout();
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!mismatch && !tooShort) mutation.mutate();
  }

  return (
    <>
      <PageHeader title="Mon compte" />
      <div className="grid max-w-4xl gap-5 lg:grid-cols-2">
        <Card>
          <CardHeader title="Profil" />
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2.5 p-5 text-sm">
            <dt className="text-muted">Nom</dt>
            <dd className="font-medium">{user.display_name || "Non renseigné"}</dd>
            <dt className="text-muted">E-mail</dt>
            <dd className="truncate">{user.email}</dd>
            <dt className="text-muted">Rôle</dt>
            <dd>{user.role === "admin" ? <Badge tone="accent">Administrateur</Badge> : <Badge>Membre</Badge>}</dd>
            <dt className="text-muted">Créé le</dt>
            <dd>{formatDateTime(user.created_at)}</dd>
          </dl>
        </Card>
        <Card>
          <CardHeader
            icon={<ShieldCheck className="size-5" aria-hidden />}
            title="Mot de passe"
            description="Le changement ferme toutes vos sessions, sur tous vos appareils."
          />
          <form onSubmit={submit} className="space-y-4 p-5">
            <Field label="Mot de passe actuel">
              {(props) => (
                <Input
                  {...props}
                  type="password"
                  value={current}
                  onChange={(event) => setCurrent(event.target.value)}
                  required
                  autoComplete="current-password"
                />
              )}
            </Field>
            <Field label="Nouveau mot de passe" error={tooShort} hint={`${MIN_PASSWORD} caractères au moins.`}>
              {(props) => (
                <Input
                  {...props}
                  type="password"
                  value={next}
                  onChange={(event) => setNext(event.target.value)}
                  required
                  minLength={MIN_PASSWORD}
                  autoComplete="new-password"
                />
              )}
            </Field>
            <Field label="Confirmation" error={mismatch}>
              {(props) => (
                <Input
                  {...props}
                  type="password"
                  value={confirm}
                  onChange={(event) => setConfirm(event.target.value)}
                  required
                  autoComplete="new-password"
                />
              )}
            </Field>
            {mutation.isError && <ErrorNotice error={mutation.error} />}
            <Button
              type="submit"
              variant="primary"
              loading={mutation.isPending}
              disabled={!current || next.length < MIN_PASSWORD || confirm !== next}
            >
              Changer le mot de passe
            </Button>
          </form>
        </Card>
      </div>
    </>
  );
}
