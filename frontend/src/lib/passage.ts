/**
 * Ancrage d'un passage surligné dans une section rendue.
 *
 * Même principe que le `TextQuoteSelector` du W3C (repris par Hypothesis) : on retient le texte
 * exact et un peu de ce qui l'entoure, pas une position dans le DOM. La section peut donc être
 * rendue à nouveau, ou réécrite ailleurs, sans que le repère se décale.
 */
export interface Passage {
  quote: string;
  prefix: string;
  suffix: string;
}

export interface PassageNote extends Passage {
  id: string;
  section_id: string;
  section_title: string;
  comment: string;
}

export const CONTEXT_CHARS = 80;
export const MAX_QUOTE_CHARS = 2000;

/** Décalage, dans le texte de `root`, d'un point (nœud, position) d'une sélection. */
function textOffset(root: Node, node: Node, offset: number): number {
  const range = document.createRange();
  range.selectNodeContents(root);
  range.setEnd(node, offset);
  return range.toString().length;
}

/** Passage désigné par une sélection, ou `null` si elle est vide ou sort de `root`. */
export function passageFromRange(root: HTMLElement, range: Range): Passage | null {
  if (!root.contains(range.startContainer) || !root.contains(range.endContainer)) return null;
  const text = root.textContent ?? "";
  let start = textOffset(root, range.startContainer, range.startOffset);
  let end = textOffset(root, range.endContainer, range.endOffset);
  while (start < end && /\s/.test(text.charAt(start))) start += 1;
  while (end > start && /\s/.test(text.charAt(end - 1))) end -= 1;
  if (end <= start) return null;
  return {
    quote: text.slice(start, end).slice(0, MAX_QUOTE_CHARS),
    prefix: text.slice(Math.max(0, start - CONTEXT_CHARS), start),
    suffix: text.slice(end, end + CONTEXT_CHARS),
  };
}

/** Position du passage dans un texte : l'occurrence dont le contexte correspond, sinon la première. */
export function locate(text: string, passage: Passage): { start: number; end: number } | null {
  if (!passage.quote) return null;
  const withContext = text.indexOf(passage.prefix + passage.quote + passage.suffix);
  const start = withContext >= 0 ? withContext + passage.prefix.length : text.indexOf(passage.quote);
  return start < 0 ? null : { start, end: start + passage.quote.length };
}

/** Retrouve le passage dans `root` sous forme de `Range`, pour le surligner. */
export function rangeOfPassage(root: HTMLElement, passage: Passage): Range | null {
  const found = locate(root.textContent ?? "", passage);
  if (!found) return null;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  let seen = 0;
  let started = false;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const length = node.textContent?.length ?? 0;
    if (!started && found.start < seen + length) {
      range.setStart(node, found.start - seen);
      started = true;
    }
    if (started && found.end <= seen + length) {
      range.setEnd(node, found.end - seen);
      return range;
    }
    seen += length;
  }
  return null;
}
