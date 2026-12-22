import { Ban, CircleCheck, CircleDashed, CircleX, Clock, LoaderCircle } from "lucide-react";

import type { RunStatus, StepState } from "../lib/types";
import { Badge, type Tone } from "./ui";

const RUN: Record<RunStatus, { label: string; tone: Tone }> = {
  queued: { label: "En attente", tone: "neutral" },
  running: { label: "En cours", tone: "info" },
  completed: { label: "Terminé", tone: "ok" },
  failed: { label: "Échec", tone: "bad" },
  cancelled: { label: "Annulé", tone: "warn" },
};

export function isActive(status: RunStatus): boolean {
  return status === "queued" || status === "running";
}

export function RunStatusBadge({ status }: { status: RunStatus }) {
  const { label, tone } = RUN[status];
  const icon = {
    queued: <Clock className="size-3.5" aria-hidden />,
    running: <LoaderCircle className="size-3.5 animate-spin" aria-hidden />,
    completed: <CircleCheck className="size-3.5" aria-hidden />,
    failed: <CircleX className="size-3.5" aria-hidden />,
    cancelled: <Ban className="size-3.5" aria-hidden />,
  }[status];
  return (
    <Badge tone={tone} icon={icon}>
      {label}
    </Badge>
  );
}

export const STEP_LABELS: Record<StepState, string> = {
  pending: "À venir",
  running: "En cours",
  done: "Terminé",
  failed: "Échec",
  cancelled: "Annulé",
};

export function StepIcon({ state }: { state: StepState }) {
  const size = "size-5";
  switch (state) {
    case "done":
      return <CircleCheck className={`${size} text-ok`} aria-hidden />;
    case "running":
      return <LoaderCircle className={`${size} animate-spin text-info`} aria-hidden />;
    case "failed":
      return <CircleX className={`${size} text-bad`} aria-hidden />;
    case "cancelled":
      return <Ban className={`${size} text-warn`} aria-hidden />;
    default:
      return <CircleDashed className={`${size} text-faint`} aria-hidden />;
  }
}
