import { Lock } from "lucide-react";
import { Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router";

import { APPS } from "./apps/registry";
import { specPath } from "./apps/specifications/paths";
import { appBase } from "./apps/types";
import { useAuth } from "./auth/AuthContext";
import { LoginPage } from "./auth/LoginPage";
import { Layout } from "./components/Layout";
import { EmptyState, LinkButton, Spinner } from "./components/ui";
import { AccountPage } from "./pages/AccountPage";
import { CataloguePage } from "./pages/CataloguePage";
import { UsersPage } from "./pages/UsersPage";

/** Adresses d'avant le portail (`/runs/…`, `/templates/…`) : renvoyées vers l'application. */
function LegacyRedirect() {
  const location = useLocation();
  return <Navigate to={`${specPath(location.pathname)}${location.search}${location.hash}`} replace />;
}

function NotFound() {
  return (
    <EmptyState
      title="Page introuvable"
      description="Cette adresse ne correspond à aucun écran."
      action={
        <LinkButton to="/" variant="primary">
          Retour au catalogue
        </LinkButton>
      }
    />
  );
}

function NoAccess({ name }: { name: string }) {
  return (
    <EmptyState
      icon={<Lock className="size-6" aria-hidden />}
      title="Accès non ouvert"
      description={`Votre compte n'a pas accès à « ${name} ». Un administrateur peut vous l'ouvrir depuis l'écran Comptes.`}
      action={
        <LinkButton to="/" variant="primary">
          Retour au catalogue
        </LinkButton>
      }
    />
  );
}

export function App() {
  const { state } = useAuth();
  if (state.status === "loading") {
    return (
      <div className="grid min-h-screen place-items-center">
        <Spinner />
      </div>
    );
  }
  if (state.status === "anonymous") return <LoginPage />;

  const admin = state.user.role === "admin";
  return (
    <BrowserRouter>
      <Suspense
        fallback={
          <div className="grid min-h-screen place-items-center">
            <Spinner />
          </div>
        }
      >
        <Routes>
          <Route element={<Layout />}>
            <Route index element={<CataloguePage />} />
            {APPS.map((app) => (
              <Route key={app.id} path={appBase(app).slice(1)}>
                {state.user.apps.includes(app.id) ? (
                  app.routes
                ) : (
                  <>
                    {/* « * » ne couvre pas l'accueil de l'application : il lui faut sa propre route. */}
                    <Route index element={<NoAccess name={app.name} />} />
                    <Route path="*" element={<NoAccess name={app.name} />} />
                  </>
                )}
              </Route>
            ))}
            {["runs/*", "templates/*", "prompts/*", "observabilite"].map((path) => (
              <Route key={path} path={path} element={<LegacyRedirect />} />
            ))}
            <Route path="comptes" element={admin ? <UsersPage /> : <Navigate to="/" replace />} />
            <Route path="compte" element={<AccountPage />} />
            <Route path="*" element={<NotFound />} />
          </Route>
        </Routes>
      </Suspense>
    </BrowserRouter>
  );
}
