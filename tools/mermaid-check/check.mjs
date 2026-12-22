// Lit des diagrammes Mermaid sur l'entrée standard (JSON : liste de chaînes), renvoie l'erreur de syntaxe de chacun.
import { JSDOM } from "jsdom";
const dom = new JSDOM("<!DOCTYPE html><body></body>", { pretendToBeVisual: true });
globalThis.window = dom.window; globalThis.document = dom.window.document;
for (const k of ["navigator", "Element", "SVGElement", "HTMLElement", "Node", "DOMParser"]) {
  try { Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true }); } catch {}
}
const mermaid = (await import("mermaid")).default;
mermaid.initialize({ startOnLoad: false });
let input = ""; for await (const c of process.stdin) input += c;
const out = [];
for (const code of JSON.parse(input)) {
  try { await mermaid.parse(code); out.push(null); }
  catch (e) { out.push(String(e && e.message || e).slice(0, 300)); }
}
console.log(JSON.stringify(out));
