import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";

import { useAuth } from "./auth/AuthContext";
import { LoginPage } from "./auth/LoginPage";
import { Layout } from "./components/Layout";
import { EmptyState, LinkButton, Spinner } from "./components/ui";
import { AccountPage } from "./pages/AccountPage";
import { NewRunPage } from "./pages/NewRunPage";
import { PromptPage } from "./pages/PromptPage";
import { PromptsPage } from "./pages/PromptsPage";
import { RunsPage } from "./pages/RunsPage";
import { SystemPage } from "./pages/SystemPage";
import { TemplateEditorPage } from "./pages/TemplateEditorPage";
import { TemplatesPage } from "./pages/TemplatesPage";
import { UsersPage } from "./pages/UsersPage";

// L'écran d'un run embarque le rendu Markdown et les diagrammes : chargé à la demande.
const RunPage = lazy(() => import("./pages/RunPage").then((module) => ({ default: module.RunPage })));

function NotFound() {
  return (
    <EmptyState
      title="Page introuvable"
      description="Cette adresse ne correspond à aucun écran."
      action={
        <LinkButton to="/" variant="primary">
          Retour aux spécifications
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
            <Route index element={<RunsPage />} />
            <Route path="runs/new" element={<NewRunPage />} />
            <Route path="runs/:runId" element={<RunPage />} />
            <Route path="templates" element={<TemplatesPage />} />
            <Route path="templates/new" element={<TemplateEditorPage />} />
            <Route path="templates/:templateId" element={<TemplateEditorPage />} />
            <Route path="prompts" element={<PromptsPage />} />
            <Route path="prompts/:name" element={<PromptPage />} />
            <Route path="observabilite" element={<SystemPage />} />
            <Route path="comptes" element={admin ? <UsersPage /> : <Navigate to="/" replace />} />
            <Route path="compte" element={<AccountPage />} />
            <Route path="*" element={<NotFound />} />
          </Route>
        </Routes>
      </Suspense>
    </BrowserRouter>
  );
}
