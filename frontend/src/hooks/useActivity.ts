import { useEffect, useReducer, useRef } from "react";

import { type ActivityEvent, type ActivityState, EMPTY_ACTIVITY, reduceActivity } from "../lib/activity";

function reducer(state: ActivityState, events: ActivityEvent[]): ActivityState {
  return reduceActivity(state, events);
}

const MAX_CONSECUTIVE_ERRORS = 6;

/**
 * Suit le fil d'activité d'un run par Server-Sent Events.
 *
 * `follow` : le run (ou une régénération) est en cours, la connexion reste ouverte et le
 * navigateur se reconnecte seul en reprenant après le dernier événement reçu. Sinon l'historique
 * conservé est chargé une fois. Les événements sont appliqués par lots, une fois par image.
 * Le composant appelant doit être remonté quand le run change (`key={runId}`).
 * `base` : adresse de la collection suivie, pour les autres applications du portail.
 */
export function useActivity(runId: string, follow: boolean, base = "/api/v1/runs"): ActivityState {
  const [state, dispatch] = useReducer(reducer, EMPTY_ACTIVITY);
  const cursor = useRef("0");

  useEffect(() => {
    if (!runId || typeof EventSource === "undefined") return;

    const url = `${base}/${encodeURIComponent(runId)}/activity?follow=${follow}&after=${cursor.current}`;
    const source = new EventSource(url);
    let pending: ActivityEvent[] = [];
    let frame = 0;
    let errors = 0;

    const flush = () => {
      frame = 0;
      if (pending.length === 0) return;
      const events = pending;
      pending = [];
      dispatch(events);
    };

    source.onmessage = (message) => {
      errors = 0;
      if (message.lastEventId) cursor.current = message.lastEventId;
      try {
        pending.push(JSON.parse(message.data as string) as ActivityEvent);
      } catch {
        return;
      }
      frame ||= requestAnimationFrame(flush);
    };
    source.addEventListener("end", () => source.close());
    source.onerror = () => {
      // Session expirée ou API arrêtée : inutile de réessayer sans fin.
      if (++errors >= MAX_CONSECUTIVE_ERRORS) source.close();
    };

    return () => {
      source.close();
      if (frame) cancelAnimationFrame(frame);
      flush();
    };
  }, [runId, follow, base]);

  return state;
}
