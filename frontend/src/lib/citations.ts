// Citations de la spec : `[chemin/fichier.py:L10-L42]`, parfois plusieurs plages séparées par des
// virgules. Même grammaire que le worker (`spec_agent/citations.py`).

const RANGE = String.raw`L?\d+(?:\s*[-–]\s*L?\d+)?`;
const CITATION = new RegExp(String.raw`\[([^\[\]\s:]+):(${RANGE}(?:\s*,\s*${RANGE})*)\]`, "g");
const RANGE_PARTS = /L?(\d+)(?:\s*[-–]\s*L?(\d+))?/;

export interface Citation {
  path: string;
  first: number;
  last: number;
  /** Texte tel qu'écrit dans la spec, sans les crochets. */
  label: string;
}

export interface TextPart {
  text: string;
  citation?: Citation;
}

function parseRange(range: string): { first: number; last: number } | null {
  const match = RANGE_PARTS.exec(range);
  if (!match) return null;
  const first = Number(match[1]);
  const last = match[2] ? Number(match[2]) : first;
  if (first < 1 || last < first) return null;
  return { first, last };
}

/** Découpe un texte en fragments ordinaires et en citations. */
export function splitCitations(text: string): TextPart[] {
  const parts: TextPart[] = [];
  let cursor = 0;
  for (const match of text.matchAll(CITATION)) {
    const [whole, path, ranges] = match;
    const index = match.index;
    if (path === undefined || ranges === undefined) continue;
    // Un lien Markdown `[texte:L1](url)` n'est pas une citation.
    if (text[index + whole.length] === "(") continue;
    const parsed = ranges.split(",").map(parseRange);
    if (parsed.some((range) => range === null)) continue;
    if (index > cursor) parts.push({ text: text.slice(cursor, index) });
    const valid = parsed.filter((range): range is { first: number; last: number } => range !== null);
    const first = Math.min(...valid.map((range) => range.first));
    const last = Math.max(...valid.map((range) => range.last));
    parts.push({ text: whole, citation: { path, first, last, label: whole.slice(1, -1) } });
    cursor = index + whole.length;
  }
  if (cursor < text.length) parts.push({ text: text.slice(cursor) });
  return parts;
}

const SCHEME = "cite:";

/** La citation voyage dans l'arbre Markdown sous forme de lien `cite:` ; rien d'autre n'utilise ce schéma. */
export function citationToHref(citation: Citation): string {
  return `${SCHEME}${encodeURIComponent(citation.path)}#${citation.first}-${citation.last}`;
}

export function hrefToCitation(href: string | undefined): Citation | null {
  if (!href?.startsWith(SCHEME)) return null;
  const [rawPath, range] = href.slice(SCHEME.length).split("#");
  const match = /^(\d+)-(\d+)$/.exec(range ?? "");
  if (!rawPath || !match) return null;
  let path: string;
  try {
    path = decodeURIComponent(rawPath);
  } catch {
    return null;
  }
  const first = Number(match[1]);
  const last = Number(match[2]);
  return { path, first, last, label: `${path}:L${first}${last > first ? `-L${last}` : ""}` };
}
