import { FileCode, TriangleAlert } from "lucide-react";
import { Children, cloneElement, isValidElement, memo, type ReactNode } from "react";
import ReactMarkdown, { defaultUrlTransform } from "react-markdown";
import remarkGfm from "remark-gfm";

import { type Citation, citationToHref, hrefToCitation, splitCitations } from "../lib/citations";
import { Mermaid } from "./Mermaid";

// Nœuds de l'arbre Markdown (mdast), réduits à ce dont le greffon a besoin.
interface MdNode {
  type: string;
  value?: string;
  url?: string;
  children?: MdNode[];
}

/** Greffon remark : transforme chaque `[fichier:L1-L9]` du texte en lien `cite:`. */
function remarkCitations() {
  const visit = (node: MdNode): void => {
    if (!node.children || node.type === "link" || node.type === "code" || node.type === "inlineCode") return;
    const next: MdNode[] = [];
    for (const child of node.children) {
      if (child.type !== "text" || !child.value?.includes("[")) {
        visit(child);
        next.push(child);
        continue;
      }
      for (const part of splitCitations(child.value)) {
        if (part.citation) {
          next.push({
            type: "link",
            url: citationToHref(part.citation),
            children: [{ type: "text", value: part.citation.label }],
          });
        } else {
          next.push({ type: "text", value: part.text });
        }
      }
    }
    node.children = next;
  };
  return (tree: MdNode) => visit(tree);
}

function textOf(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) return textOf(node.props.children);
  return "";
}

interface Props {
  markdown: string;
  onCitation?: (citation: Citation) => void;
  /** Texte en cours d'écriture : les diagrammes, encore incomplets, ne sont pas rendus. */
  streaming?: boolean;
}

/**
 * Rendu du Markdown produit par l'agent. Le HTML brut éventuel n'est pas interprété (comportement
 * par défaut de react-markdown) et seuls les liens http(s), mailto et `cite:` sont conservés.
 */
export const Markdown = memo(function Markdown({ markdown, onCitation, streaming }: Props) {
  return (
    <div className={streaming ? "spec-prose is-streaming" : "spec-prose"}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkCitations]}
        urlTransform={(url) => (url.startsWith("cite:") ? url : defaultUrlTransform(url))}
        components={{
          a({ href, children }) {
            const citation = hrefToCitation(href);
            if (citation) {
              return (
                <button
                  type="button"
                  onClick={() => onCitation?.(citation)}
                  title={`Voir ${citation.label}`}
                  className="not-prose mx-0.5 inline-flex max-w-full items-center gap-1 rounded-md border border-line bg-raised px-1.5 py-px align-baseline font-mono text-[0.72rem] leading-5 text-muted transition-colors hover:border-accent/40 hover:bg-accent-soft hover:text-accent"
                >
                  <FileCode className="size-3 shrink-0" aria-hidden />
                  <span className="truncate">{children}</span>
                </button>
              );
            }
            return (
              <a href={href} target="_blank" rel="noopener noreferrer nofollow">
                {children}
              </a>
            );
          },
          blockquote({ children }) {
            if (textOf(children).trimStart().startsWith("⚠️")) {
              return (
                <aside className="not-prose my-4 flex gap-3 rounded-xl border border-warn/25 bg-warn-soft px-4 py-3 text-[0.9rem] text-ink [&_p]:m-0 [&_strong]:text-warn">
                  <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden />
                  <div className="min-w-0">{stripWarningSign(children)}</div>
                </aside>
              );
            }
            return <blockquote>{children}</blockquote>;
          },
          pre({ children }) {
            const child = Children.toArray(children).find(isValidElement<{ className?: string; children?: ReactNode }>);
            if (child && /\blanguage-mermaid\b/.test(child.props.className ?? "")) {
              if (streaming) {
                return (
                  <div className="not-prose my-4 rounded-xl border border-dashed border-line bg-raised/50 px-4 py-3 text-sm text-muted">
                    Diagramme en cours d'écriture…
                  </div>
                );
              }
              return <Mermaid code={textOf(child.props.children).trim()} />;
            }
            return <pre>{children}</pre>;
          },
          img({ alt }) {
            // Pas de chargement d'image distante : la spec ne doit déclencher aucune requête externe.
            return <span className="text-muted">[image : {alt || "sans description"}]</span>;
          },
        }}
      >
        {markdown}
      </ReactMarkdown>
    </div>
  );
});

/** Retire le « ⚠️ » en tête du bloc : l'icône le remplace. */
function stripWarningSign(children: ReactNode): ReactNode {
  let done = false;
  const walk = (node: ReactNode): ReactNode => {
    if (done) return node;
    if (typeof node === "string") {
      const trimmed = node.replace(/^\s*⚠️\s*/, "");
      if (trimmed !== node || node.trim()) done = true;
      return trimmed;
    }
    if (Array.isArray(node)) return node.map(walk);
    if (isValidElement<{ children?: ReactNode }>(node) && node.props.children !== undefined) {
      return cloneElement(node, undefined, walk(node.props.children));
    }
    return node;
  };
  return walk(children);
}
