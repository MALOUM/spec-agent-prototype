import { CircleCheck, CircleX, LoaderCircle } from "lucide-react";

import { Badge } from "../../../components/ui";
import type { BacklogStatus } from "../types";

export function StatusBadge({ status }: { status: BacklogStatus }) {
  if (status === "generating") {
    return (
      <Badge tone="info" icon={<LoaderCircle className="size-3 animate-spin" aria-hidden />}>
        En cours
      </Badge>
    );
  }
  if (status === "failed") {
    return (
      <Badge tone="bad" icon={<CircleX className="size-3" aria-hidden />}>
        Échec
      </Badge>
    );
  }
  return (
    <Badge tone="ok" icon={<CircleCheck className="size-3" aria-hidden />}>
      Prêt
    </Badge>
  );
}
