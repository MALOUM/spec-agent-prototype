import { LayoutGrid, Lock, ShieldCheck } from "lucide-react";
import { type FormEvent, useState } from "react";

import { Button, Field, Input, Notice } from "../components/ui";
import { errorMessage } from "../lib/api";
import { useAuth } from "./AuthContext";

export function LoginPage() {
  const { login, state, retry } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const reason = state.status === "anonymous" ? state.reason : undefined;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setPending(true);
    try {
      await login(email, password);
    } catch (cause) {
      setError(errorMessage(cause));
      setPassword("");
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="grid min-h-screen lg:grid-cols-[1.1fr_1fr]">
      <aside className="relative hidden overflow-hidden bg-slate-950 p-12 text-white lg:flex lg:flex-col lg:justify-between">
        <div
          aria-hidden
          className="absolute inset-0 opacity-70"
          style={{
            background:
              "radial-gradient(60rem 30rem at 10% 0%, rgb(99 102 241 / 0.45), transparent 60%), radial-gradient(50rem 28rem at 100% 100%, rgb(168 85 247 / 0.35), transparent 60%)",
          }}
        />
        <div className="relative flex items-center gap-3">
          <div className="grid size-10 place-items-center rounded-xl bg-white/10 ring-1 ring-white/20">
            <LayoutGrid className="size-5" aria-hidden />
          </div>
          <span className="text-lg font-semibold tracking-tight">Portail IA</span>
        </div>
        <div className="relative max-w-lg">
          <h1 className="text-4xl leading-tight font-semibold tracking-tight text-balance">
            Vos agents IA, réunis au même endroit.
          </h1>
          <p className="mt-4 text-lg text-white/70">
            Un seul compte pour toutes les applications. La première rédige la spécification technique d'un dépôt de
            code, en citant ses sources ligne par ligne. D'autres agents suivront.
          </p>
          <ul className="mt-8 space-y-3 text-white/80">
            {[
              "Un catalogue d'applications, une seule connexion",
              "Vous relisez et corrigez ce que les agents produisent",
              "Appels au modèle tracés, prompts versionnés",
            ].map((line) => (
              <li key={line} className="flex items-start gap-3">
                <ShieldCheck className="mt-0.5 size-5 shrink-0 text-indigo-300" aria-hidden />
                {line}
              </li>
            ))}
          </ul>
        </div>
        <p className="relative text-sm text-white/40">Le code analysé n'est jamais exécuté.</p>
      </aside>

      <main className="flex items-center justify-center px-6 py-12">
        <div className="w-full max-w-sm animate-rise">
          <div className="mb-8 flex items-center gap-3 lg:hidden">
            <div className="grid size-10 place-items-center rounded-xl bg-accent text-on-accent">
              <LayoutGrid className="size-5" aria-hidden />
            </div>
            <span className="text-lg font-semibold tracking-tight">Portail IA</span>
          </div>
          <h2 className="text-2xl font-semibold tracking-tight">Connexion</h2>
          <p className="mt-1 text-muted">Accédez à vos applications.</p>

          <div className="mt-6 space-y-3">
            {reason === "expired" && <Notice tone="warn" title="Votre session a expiré. Reconnectez-vous." />}
            {reason === "unreachable" && (
              <Notice
                tone="bad"
                title="L'API ne répond pas."
                action={
                  <Button size="sm" onClick={retry}>
                    Réessayer
                  </Button>
                }
              />
            )}
            {error && <Notice tone="bad" title={error} />}
          </div>

          <form onSubmit={submit} className="mt-6 space-y-4" noValidate>
            <Field label="Adresse e-mail">
              {(props) => (
                <Input
                  {...props}
                  type="email"
                  name="email"
                  autoComplete="username"
                  autoFocus
                  required
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                />
              )}
            </Field>
            <Field label="Mot de passe">
              {(props) => (
                <Input
                  {...props}
                  type="password"
                  name="password"
                  autoComplete="current-password"
                  required
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                />
              )}
            </Field>
            <Button
              type="submit"
              variant="primary"
              className="w-full"
              loading={pending}
              disabled={!email || !password}
              icon={<Lock className="size-4" aria-hidden />}
            >
              Se connecter
            </Button>
          </form>
          <p className="mt-6 text-sm text-faint">
            Pas de compte ? Un administrateur peut vous en créer un depuis l'écran « Comptes ».
          </p>
        </div>
      </main>
    </div>
  );
}
