import { FileText, Upload as UploadIcon, X } from "lucide-react";
import { type DragEvent, useRef, useState } from "react";

import { Button } from "../../../components/ui";
import { errorMessage } from "../../../lib/api";
import { cn } from "../../../lib/cn";
import { formatBytes } from "../../../lib/format";
import { qaApi } from "../api";
import { DOCUMENT_TYPES, MAX_DOCUMENT_MB } from "../labels";
import type { UploadedDocument } from "../types";

/**
 * Dépôt de documents (Markdown, texte, Word, PDF). `max` vaut 1 pour la spécification,
 * davantage pour les documents de contexte.
 */
export function DocumentDrop({
  documents,
  onChange,
  max = 1,
  label,
}: {
  documents: UploadedDocument[];
  onChange: (documents: UploadedDocument[]) => void;
  max?: number;
  label: string;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [over, setOver] = useState(false);
  const room = max - documents.length;

  async function send(files: File[]) {
    setError("");
    let current = documents;
    for (const file of files.slice(0, Math.max(room, 0))) {
      const name = file.name.toLowerCase();
      if (!DOCUMENT_TYPES.some((extension) => name.endsWith(extension))) {
        setError(`« ${file.name} » : format non pris en charge. Formats lus : Markdown, texte, Word (.docx), PDF.`);
        continue;
      }
      if (file.size > MAX_DOCUMENT_MB * 1024 * 1024) {
        setError(`« ${file.name} » est trop volumineux (${formatBytes(file.size)}, maximum ${MAX_DOCUMENT_MB} Mo).`);
        continue;
      }
      setProgress(0);
      try {
        const uploaded = await qaApi.uploadDocument(file, setProgress);
        current = [...current, uploaded];
        onChange(current);
      } catch (cause) {
        setError(errorMessage(cause));
      } finally {
        setProgress(null);
      }
    }
    if (files.length > room) setError(`${max} document${max > 1 ? "s" : ""} au plus.`);
  }

  function drop(event: DragEvent) {
    event.preventDefault();
    setOver(false);
    void send([...event.dataTransfer.files]);
  }

  return (
    <div>
      {documents.length > 0 && (
        <ul className="mb-3 space-y-2">
          {documents.map((document) => (
            <li key={document.key} className="flex items-center gap-3 rounded-xl border border-ok/30 bg-ok-soft px-4 py-2.5">
              <FileText className="size-5 shrink-0 text-ok" aria-hidden />
              <div className="min-w-0 flex-1">
                <p className="truncate font-medium">{document.filename}</p>
                <p className="text-sm text-muted">{formatBytes(document.size)}</p>
              </div>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => onChange(documents.filter((item) => item.key !== document.key))}
                icon={<X className="size-4" aria-hidden />}
              >
                Retirer
              </Button>
            </li>
          ))}
        </ul>
      )}
      {room > 0 && (
        <div
          onDragOver={(event) => {
            event.preventDefault();
            setOver(true);
          }}
          onDragLeave={() => setOver(false)}
          onDrop={drop}
          className={cn(
            "flex flex-col items-center rounded-xl border-2 border-dashed px-6 py-6 text-center transition-colors",
            over ? "border-accent bg-accent-soft" : "border-line bg-raised/40",
          )}
        >
          <UploadIcon className="size-6 text-faint" aria-hidden />
          <p className="mt-2 font-medium">{label}</p>
          <p className="mt-0.5 text-sm text-muted">
            Markdown, texte, Word (.docx) ou PDF, {MAX_DOCUMENT_MB} Mo au plus{max > 1 ? ` · ${max} documents au plus` : ""}
          </p>
          {progress === null ? (
            <Button className="mt-3" size="sm" onClick={() => input.current?.click()}>
              Parcourir…
            </Button>
          ) : (
            <div className="mt-3 w-full max-w-xs" role="status">
              <div className="h-1.5 overflow-hidden rounded-full bg-line">
                <div className="h-full bg-accent transition-[width]" style={{ width: `${Math.round(progress * 100)}%` }} />
              </div>
              <p className="mt-1 text-sm text-muted">Envoi… {Math.round(progress * 100)} %</p>
            </div>
          )}
          <input
            ref={input}
            type="file"
            multiple={max > 1}
            accept={DOCUMENT_TYPES.join(",")}
            className="sr-only"
            aria-label={label}
            onChange={(event) => {
              void send([...(event.target.files ?? [])]);
              event.target.value = "";
            }}
          />
        </div>
      )}
      {error && (
        <p role="alert" className="mt-2 text-sm text-bad">
          {error}
        </p>
      )}
    </div>
  );
}
