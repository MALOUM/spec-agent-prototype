import { TriangleAlert } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

let counter = 0;

/**
 * Diagramme Mermaid. La bibliothèque est chargée à la demande (elle est lourde) et réglée en
 * `securityLevel: "strict"` : le texte du diagramme vient d'un modèle, il est traité comme non
 * fiable (libellés échappés, pas de liens cliquables, SVG assaini par DOMPurify).
 */
export function Mermaid({ code }: { code: string }) {
  const container = useRef<HTMLDivElement>(null);
  const [error, setError] = useState("");
  const labelId = useId();

  useEffect(() => {
    let cancelled = false;
    const dark = document.documentElement.classList.contains("dark");
    void (async () => {
      try {
        const { default: mermaid } = await import("mermaid");
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: dark ? "dark" : "neutral",
          fontFamily: "inherit",
          suppressErrorRendering: true,
        });
        const { svg } = await mermaid.render(`mermaid-${++counter}`, code);
        if (cancelled || !container.current) return;
        // Le SVG déjà assaini est analysé hors de la page, puis inséré comme nœud : aucun innerHTML.
        const parsed = new DOMParser().parseFromString(svg, "image/svg+xml");
        const root = parsed.documentElement;
        if (root.nodeName.toLowerCase() !== "svg" || parsed.querySelector("parsererror, script")) {
          throw new Error("rendu inattendu");
        }
        root.setAttribute("role", "img");
        root.setAttribute("aria-labelledby", labelId);
        container.current.replaceChildren(document.importNode(root, true));
        setError("");
      } catch (cause) {
        if (!cancelled) setError(cause instanceof Error ? cause.message.split("\n")[0] ?? "" : "erreur de syntaxe");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [code, labelId]);

  return (
    <figure className="not-prose my-5 overflow-hidden rounded-xl border border-line bg-surface">
      <span id={labelId} className="sr-only">
        Diagramme
      </span>
      {error ? (
        <div>
          <p className="flex items-center gap-2 border-b border-line bg-warn-soft px-4 py-2 text-sm text-warn">
            <TriangleAlert className="size-4" aria-hidden />
            Diagramme illisible : {error}
          </p>
          <pre className="overflow-x-auto p-4 font-mono text-xs text-muted">{code}</pre>
        </div>
      ) : (
        <div ref={container} className="flex justify-center overflow-x-auto p-4 [&_svg]:h-auto [&_svg]:max-w-full" />
      )}
    </figure>
  );
}
