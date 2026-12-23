import { ArrowRight, Check, Lock, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router";

import { APPS, UPCOMING_APPS } from "../apps/registry";
import { appBase, type PortalApp, type UpcomingApp } from "../apps/types";
import { useUser } from "../auth/AuthContext";
import { Badge, EmptyState, Input, PageHeader } from "../components/ui";
import { cn } from "../lib/cn";

const ALL = "Toutes";

function normalize(text: string): string {
  return text
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

function AppCard({ app, locked }: { app: PortalApp; locked: boolean }) {
  const Icon = app.icon;
  if (locked) {
    return (
      <li className="flex h-full flex-col rounded-2xl border border-line bg-surface/60 p-5">
        <div className="flex items-start justify-between gap-3">
          <span className="grid size-11 place-items-center rounded-xl bg-raised text-faint">
            <Icon className="size-5" aria-hidden />
          </span>
          <Badge>{app.category}</Badge>
        </div>
        <h2 className="mt-4 text-[17px] font-semibold tracking-tight text-muted">{app.name}</h2>
        <p className="mt-1 text-sm text-muted">{app.description}</p>
        <p className="mt-auto flex items-start gap-2 pt-5 text-sm text-faint">
          <Lock className="mt-0.5 size-4 shrink-0" aria-hidden />
          Accès non ouvert. Demandez-le à un administrateur.
        </p>
      </li>
    );
  }
  return (
    <li>
      <Link
        to={appBase(app)}
        className="group flex h-full flex-col rounded-2xl border border-line bg-surface p-5 shadow-card transition-all hover:-translate-y-0.5 hover:border-accent/50 hover:shadow-pop"
      >
        <div className="flex items-start justify-between gap-3">
          <span className="grid size-11 place-items-center rounded-xl bg-accent text-on-accent">
            <Icon className="size-5" aria-hidden />
          </span>
          <Badge>{app.category}</Badge>
        </div>
        <h2 className="mt-4 text-[17px] font-semibold tracking-tight">{app.name}</h2>
        <p className="mt-1 text-sm text-muted">{app.description}</p>
        <ul className="mt-4 space-y-1.5 text-sm text-muted">
          {app.highlights.map((highlight) => (
            <li key={highlight} className="flex items-start gap-2">
              <Check className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden />
              {highlight}
            </li>
          ))}
        </ul>
        <span className="mt-auto flex items-center gap-1.5 pt-5 text-sm font-medium text-accent">
          Ouvrir
          <ArrowRight className="size-4 transition-transform group-hover:translate-x-0.5" aria-hidden />
        </span>
      </Link>
    </li>
  );
}

function UpcomingCard({ app }: { app: UpcomingApp }) {
  const Icon = app.icon;
  return (
    <li className="flex h-full flex-col rounded-2xl border border-dashed border-line p-5">
      <div className="flex items-start justify-between gap-3">
        <span className="grid size-11 place-items-center rounded-xl bg-raised text-faint">
          <Icon className="size-5" aria-hidden />
        </span>
        <Badge tone="info">Bientôt</Badge>
      </div>
      <h2 className="mt-4 text-[17px] font-semibold tracking-tight text-muted">{app.name}</h2>
      <p className="mt-1 text-sm text-muted">{app.description}</p>
      <p className="mt-auto pt-5 text-sm text-faint">{app.category}</p>
    </li>
  );
}

export function CataloguePage() {
  const user = useUser();
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState(ALL);

  const categories = useMemo(
    () => [ALL, ...new Set([...APPS, ...UPCOMING_APPS].map((app) => app.category))],
    [],
  );
  const needle = normalize(search.trim());
  const matches = (app: UpcomingApp) =>
    (category === ALL || app.category === category) &&
    (!needle || normalize(`${app.name} ${app.description} ${app.category}`).includes(needle));
  const visible = APPS.filter(matches);
  const upcoming = UPCOMING_APPS.filter(matches);

  return (
    <>
      <PageHeader
        title={`Bonjour ${user.display_name}`}
        description="Choisissez une application pour commencer. Votre compte et vos réglages sont les mêmes partout."
      />

      <div className="mb-6 flex flex-wrap items-center gap-3">
        <div className="relative min-w-56 flex-1 sm:max-w-sm">
          <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-faint" aria-hidden />
          <Input
            type="search"
            aria-label="Rechercher une application"
            placeholder="Rechercher une application"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            className="h-10 pl-9"
          />
        </div>
        {categories.length > 2 && (
          <div role="group" aria-label="Catégorie" className="flex flex-wrap gap-1.5">
            {categories.map((name) => (
              <button
                key={name}
                type="button"
                aria-pressed={category === name}
                onClick={() => setCategory(name)}
                className={cn(
                  "h-8 rounded-full px-3 text-[13px] font-medium transition-colors",
                  category === name ? "bg-accent-soft text-accent" : "text-muted hover:bg-raised hover:text-ink",
                )}
              >
                {name}
              </button>
            ))}
          </div>
        )}
      </div>

      {visible.length + upcoming.length === 0 ? (
        <div className="rounded-2xl border border-line bg-surface shadow-card">
          <EmptyState
            icon={<Search className="size-6" aria-hidden />}
            title="Aucune application ne correspond"
            description="Essayez un autre mot ou une autre catégorie."
          />
        </div>
      ) : (
        <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {visible.map((app) => (
            <AppCard key={app.id} app={app} locked={!user.apps.includes(app.id)} />
          ))}
          {upcoming.map((app) => (
            <UpcomingCard key={app.id} app={app} />
          ))}
        </ul>
      )}
    </>
  );
}
