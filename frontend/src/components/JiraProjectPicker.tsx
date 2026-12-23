// Choix du projet Jira et état de la connexion. Commun aux applications qui envoient dans Jira.

import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

import { api, errorMessage } from "../lib/api";
import { ExternalLink, Field, Notice, Select } from "./ui";

/** État de la connexion Jira du portail : vérifié une fois, puis gardé cinq minutes. */
export function useJiraStatus() {
  return useQuery({ queryKey: ["jira", "status"], queryFn: api.jiraStatus, staleTime: 5 * 60_000 });
}

export function JiraProjectPicker({
  value,
  onChange,
  disabled,
}: {
  value: string;
  onChange: (key: string) => void;
  disabled?: boolean;
}) {
  const status = useJiraStatus();
  const connected = status.data?.connected ?? false;
  const projects = useQuery({
    queryKey: ["jira", "projects"],
    queryFn: api.jiraProjects,
    enabled: connected,
    staleTime: 5 * 60_000,
  });

  // Sans choix, le projet par défaut de la configuration est proposé s'il existe dans Jira.
  const fallback = status.data?.default_project ?? "";
  useEffect(() => {
    if (!value && fallback && projects.data?.some((project) => project.key === fallback)) onChange(fallback);
  }, [value, fallback, projects.data, onChange]);

  if (status.isPending) return <p className="text-sm text-muted">Vérification de la connexion à Jira…</p>;
  if (status.isError) return <Notice tone="bad" title={errorMessage(status.error)} />;
  if (!status.data.configured) {
    return (
      <Notice tone="warn" title="Jira n'est pas encore connecté">
        Renseignez <code>JIRA_BASE_URL</code>, <code>JIRA_EMAIL</code> et <code>JIRA_API_TOKEN</code> dans le fichier{" "}
        <code>.env</code>, puis redémarrez l'API.
      </Notice>
    );
  }
  if (!status.data.connected) return <Notice tone="bad" title="Connexion à Jira refusée">{status.data.error}</Notice>;

  return (
    <div className="space-y-2">
      <Field
        label="Projet Jira"
        error={projects.isError ? errorMessage(projects.error) : undefined}
        hint={
          <>
            Connecté à <ExternalLink href={status.data.base_url}>{status.data.base_url.replace(/^https?:\/\//, "")}</ExternalLink>{" "}
            en tant que {status.data.account || "compte inconnu"}.
          </>
        }
      >
        {(props) => (
          <Select
            {...props}
            value={value}
            disabled={disabled || projects.isPending}
            onChange={(event) => onChange(event.target.value)}
          >
            <option value="">{projects.isPending ? "Chargement des projets…" : "Choisir un projet"}</option>
            {(projects.data ?? []).map((project) => (
              <option key={project.key} value={project.key}>
                {project.name} ({project.key})
              </option>
            ))}
          </Select>
        )}
      </Field>
    </div>
  );
}
