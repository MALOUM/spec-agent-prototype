import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, UserPlus } from "lucide-react";
import { type FormEvent, useState } from "react";

import { APPS } from "../apps/registry";
import { useUser } from "../auth/AuthContext";
import { useToast } from "../components/toast";
import { Badge, Button, Card, Dialog, ErrorNotice, Field, Input, PageHeader, Select, Spinner } from "../components/ui";
import { api } from "../lib/api";
import { cn } from "../lib/cn";
import { formatDateTime } from "../lib/format";
import type { Role, User } from "../lib/types";

const MIN_PASSWORD = 12;

/** Cases à cocher des applications ouvertes à un compte. */
function AppAccess({
  value,
  onChange,
  disabled,
  label,
}: {
  value: string[];
  onChange: (apps: string[]) => void;
  disabled?: boolean;
  label: string;
}) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-1.5">
      {APPS.map((app) => {
        const granted = value.includes(app.id);
        return (
          <label
            key={app.id}
            className={cn(
              "inline-flex min-h-8 cursor-pointer items-center gap-2 rounded-lg border px-2.5 text-[13px] font-medium transition-colors",
              granted ? "border-accent/40 bg-accent-soft text-accent" : "border-line text-muted hover:bg-raised",
              disabled && "pointer-events-none opacity-60",
            )}
          >
            <input
              type="checkbox"
              className="size-3.5 accent-(--accent)"
              checked={granted}
              disabled={disabled}
              onChange={() => onChange(granted ? value.filter((id) => id !== app.id) : [...value, app.id])}
            />
            {app.name}
          </label>
        );
      })}
    </div>
  );
}

function CreateDialog({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [apps, setApps] = useState<string[]>([]);
  const mutation = useMutation({
    mutationFn: () => api.createUser({ email: email.trim(), display_name: displayName.trim(), password, role, apps }),
    onSuccess: (user) => {
      toast.success(`Compte créé pour ${user.email}.`);
      void queryClient.invalidateQueries({ queryKey: ["users"] });
      onClose();
    },
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    mutation.mutate();
  }
  return (
    <Dialog
      open
      onClose={onClose}
      title="Nouveau compte"
      description="Transmettez le mot de passe par un canal sûr ; la personne pourra le changer depuis « Mon compte »."
    >
      <form onSubmit={submit} className="space-y-4">
        <Field label="Adresse e-mail">
          {(props) => (
            <Input {...props} type="email" value={email} onChange={(event) => setEmail(event.target.value)} required autoComplete="off" autoFocus />
          )}
        </Field>
        <Field label="Nom affiché">
          {(props) => <Input {...props} value={displayName} onChange={(event) => setDisplayName(event.target.value)} maxLength={80} />}
        </Field>
        <Field label="Mot de passe initial" hint={`${MIN_PASSWORD} caractères au moins.`}>
          {(props) => (
            <Input
              {...props}
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              minLength={MIN_PASSWORD}
              required
              autoComplete="new-password"
            />
          )}
        </Field>
        <Field label="Rôle" hint="Un administrateur gère les comptes et publie les prompts.">
          {(props) => (
            <Select {...props} value={role} onChange={(event) => setRole(event.target.value as Role)}>
              <option value="member">Membre</option>
              <option value="admin">Administrateur</option>
            </Select>
          )}
        </Field>
        <div>
          <p className="mb-1.5 text-sm font-medium">Applications</p>
          {role === "admin" ? (
            <p className="text-sm text-muted">Un administrateur accède à toutes les applications.</p>
          ) : (
            <>
              <AppAccess label="Applications ouvertes à ce compte" value={apps} onChange={setApps} />
              <p className="mt-1.5 text-xs text-faint">
                {apps.length === 0
                  ? "Sans application cochée, ce compte ne pourra rien ouvrir."
                  : "Modifiable ensuite depuis la liste des comptes."}
              </p>
            </>
          )}
        </div>
        {mutation.isError && <ErrorNotice error={mutation.error} />}
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onClick={onClose}>
            Annuler
          </Button>
          <Button type="submit" variant="primary" loading={mutation.isPending} disabled={password.length < MIN_PASSWORD || !email.trim()}>
            Créer le compte
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

function PasswordDialog({ user, onClose }: { user: User; onClose: () => void }) {
  const toast = useToast();
  const [password, setPassword] = useState("");
  const mutation = useMutation({
    mutationFn: () => api.updateUser(user.id, { password }),
    onSuccess: () => {
      toast.success("Mot de passe remplacé ; les sessions de ce compte sont fermées.");
      onClose();
    },
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    mutation.mutate();
  }
  return (
    <Dialog open onClose={onClose} title="Nouveau mot de passe" description={`Pour ${user.email}. Ses sessions ouvertes seront fermées.`}>
      <form onSubmit={submit} className="space-y-4">
        <Field label="Mot de passe" hint={`${MIN_PASSWORD} caractères au moins.`}>
          {(props) => (
            <Input
              {...props}
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              minLength={MIN_PASSWORD}
              required
              autoComplete="new-password"
              autoFocus
            />
          )}
        </Field>
        {mutation.isError && <ErrorNotice error={mutation.error} />}
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onClick={onClose}>
            Annuler
          </Button>
          <Button type="submit" variant="primary" loading={mutation.isPending} disabled={password.length < MIN_PASSWORD}>
            Remplacer
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

export function UsersPage() {
  const me = useUser();
  const toast = useToast();
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: ["users"], queryFn: api.users });
  const [creating, setCreating] = useState(false);
  const [resetting, setResetting] = useState<User | null>(null);

  const update = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Parameters<typeof api.updateUser>[1] }) => api.updateUser(id, body),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["users"] }),
    onError: (error) => toast.error(error),
  });

  return (
    <>
      <PageHeader
        title="Comptes"
        description="Il n'y a pas d'inscription libre : un administrateur crée chaque compte et choisit les applications qu'il ouvre."
        actions={
          <Button variant="primary" onClick={() => setCreating(true)} icon={<UserPlus className="size-4" aria-hidden />}>
            Nouveau compte
          </Button>
        }
      />
      {query.isPending ? (
        <Spinner />
      ) : query.isError ? (
        <ErrorNotice error={query.error} retry={() => void query.refetch()} />
      ) : (
        <Card className="overflow-x-auto">
          <table className="w-full min-w-[980px] text-sm">
            <thead>
              <tr className="border-b border-line text-left text-xs tracking-wide text-faint uppercase">
                <th scope="col" className="px-5 py-3 font-medium">Compte</th>
                <th scope="col" className="px-5 py-3 font-medium">Rôle</th>
                <th scope="col" className="px-5 py-3 font-medium">Applications</th>
                <th scope="col" className="px-5 py-3 font-medium">État</th>
                <th scope="col" className="px-5 py-3 font-medium">Créé le</th>
                <th scope="col" className="px-5 py-3 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {query.data.map((user) => {
                const self = user.id === me.id;
                return (
                  <tr key={user.id}>
                    <td className="px-5 py-3.5">
                      <p className="font-medium">
                        {user.display_name || user.email}
                        {self && <span className="ml-2 text-xs font-normal text-faint">vous</span>}
                      </p>
                      {user.display_name && <p className="text-muted">{user.email}</p>}
                    </td>
                    <td className="px-5 py-3.5">
                      <Select
                        aria-label={`Rôle de ${user.email}`}
                        value={user.role}
                        disabled={self || update.isPending}
                        onChange={(event) => update.mutate({ id: user.id, body: { role: event.target.value } })}
                        className="h-8 w-40 min-w-40"
                      >
                        <option value="member">Membre</option>
                        <option value="admin">Administrateur</option>
                      </Select>
                    </td>
                    <td className="px-5 py-3.5">
                      {user.role === "admin" ? (
                        <span className="text-muted">Toutes</span>
                      ) : (
                        <AppAccess
                          label={`Applications de ${user.email}`}
                          value={user.apps}
                          disabled={update.isPending}
                          onChange={(apps) => update.mutate({ id: user.id, body: { apps } })}
                        />
                      )}
                    </td>
                    <td className="px-5 py-3.5">
                      {user.is_active ? <Badge tone="ok">Actif</Badge> : <Badge tone="warn">Désactivé</Badge>}
                    </td>
                    <td className="px-5 py-3.5 text-muted">{formatDateTime(user.created_at)}</td>
                    <td className="px-5 py-3.5">
                      <div className="flex justify-end gap-2">
                        <Button size="sm" variant="ghost" onClick={() => setResetting(user)} icon={<KeyRound className="size-4" aria-hidden />}>
                          Mot de passe
                        </Button>
                        {!self && (
                          <Button
                            size="sm"
                            variant={user.is_active ? "danger" : "secondary"}
                            disabled={update.isPending}
                            onClick={() => update.mutate({ id: user.id, body: { is_active: !user.is_active } })}
                          >
                            {user.is_active ? "Désactiver" : "Réactiver"}
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </Card>
      )}
      {creating && <CreateDialog onClose={() => setCreating(false)} />}
      {resetting && <PasswordDialog user={resetting} onClose={() => setResetting(null)} />}
    </>
  );
}
