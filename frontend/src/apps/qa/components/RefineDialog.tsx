import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { useToast } from "../../../components/toast";
import { Button, Dialog } from "../../../components/ui";
import { qaApi } from "../api";
import { MAX_CONTEXT_DOCUMENTS } from "../labels";
import type { UploadedDocument } from "../types";
import { DocumentDrop } from "./DocumentDrop";

/** Ajoute des documents de contexte à la campagne et relance l'affinage des exigences. */
export function RefineDialog({
  campaignId,
  open,
  onClose,
  existing,
}: {
  campaignId: string;
  open: boolean;
  onClose: () => void;
  existing: number;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [documents, setDocuments] = useState<UploadedDocument[]>([]);
  const room = Math.max(MAX_CONTEXT_DOCUMENTS - existing, 0);
  const refine = useMutation({
    mutationFn: () => qaApi.refine(campaignId, documents),
    onSuccess: async () => {
      setDocuments([]);
      onClose();
      toast.success("Affinage lancé : suivez-le dans l'onglet Suivi.");
      await client.invalidateQueries({ queryKey: ["qa", "campaign", campaignId] });
    },
    onError: (error) => toast.error(error),
  });

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Affiner avec des documents de contexte"
      description="L'agent relit chaque exigence à la lumière de ces documents : il précise l'énoncé et les critères quand un document le permet, et garde la version d'origine."
      footer={
        <>
          <Button onClick={onClose}>Annuler</Button>
          <Button variant="primary" disabled={documents.length === 0} loading={refine.isPending} onClick={() => refine.mutate()}>
            Affiner les exigences
          </Button>
        </>
      }
    >
      {room === 0 ? (
        <p className="text-sm text-muted">Cette campagne a déjà {MAX_CONTEXT_DOCUMENTS} documents de contexte, le maximum.</p>
      ) : (
        <DocumentDrop documents={documents} onChange={setDocuments} max={room} label="Déposez les documents de contexte ici" />
      )}
    </Dialog>
  );
}
