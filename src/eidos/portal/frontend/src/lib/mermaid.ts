import DOMPurify from "dompurify";
import type { MermaidConfig } from "mermaid";

/**
 * Mermaid is bundled from npm (version pinned in package.json / pnpm-lock.yaml) and loaded lazily.
 * The single-file Vite build (`inlineDynamicImports`) folds this dynamic import into the one
 * inline <script>, so no extra chunk or remote request is ever emitted (INV-PORTAL-AIR-GAPPED-BUNDLE).
 */
export type MermaidApi = (typeof import("mermaid"))["default"];

let mermaidPromise: Promise<MermaidApi> | null = null;
let renderQueue: Promise<void> = Promise.resolve();
let lastInitializedDark: boolean | null = null;
let svgIdSequence = 0;

export function loadMermaid(): Promise<MermaidApi> {
  if (!mermaidPromise) {
    mermaidPromise = import("mermaid").then((mod) => mod.default);
  }
  return mermaidPromise;
}

function enqueueMermaidRender<T>(task: () => Promise<T>): Promise<T> {
  const run = renderQueue.then(task, task);
  renderQueue = run.then(
    () => undefined,
    () => undefined,
  );
  return run;
}

function sanitizeSvgIdPrefix(id: string): string {
  const cleaned = (id || "diagram")
    .replace(/[^a-zA-Z0-9_-]/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
  return cleaned || "diagram";
}

function cleanupOrphanMermaidErrorNodes(uniqueId: string): void {
  if (typeof document === "undefined") return;
  document.getElementById(`d${uniqueId}`)?.remove();
  const straySvg = document.getElementById(uniqueId);
  if (straySvg && straySvg.parentElement === document.body) {
    straySvg.remove();
  }
}

const CLOSE_BY_OPEN: Record<string, string> = { "[": "]", "(": ")", "{": "}" };

function hasClosingDelimiterAhead(after: string, bracketStack: string[], inPipe: boolean): boolean {
  if (inPipe) {
    return after.includes("|");
  }
  if (bracketStack.length > 0) {
    const top = bracketStack[bracketStack.length - 1];
    const closeCh = CLOSE_BY_OPEN[top];
    return Boolean(closeCh && after.includes(closeCh));
  }
  return false;
}

function splitMermaidStatements(line: string): string[] {
  const parts: string[] = [];
  let cur = "";
  let inQuote = false;
  const bracketStack: string[] = [];
  let inPipe = false;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (inQuote) {
      cur += ch;
      if (ch === '"') {
        inQuote = false;
      }
      continue;
    }
    if (ch === '"') {
      inQuote = true;
      cur += ch;
    } else if (ch === "[" || ch === "(" || ch === "{") {
      bracketStack.push(ch);
      cur += ch;
    } else if (ch === "]" || ch === ")" || ch === "}") {
      if (bracketStack.length > 0) bracketStack.pop();
      cur += ch;
    } else if (ch === "|") {
      inPipe = !inPipe;
      cur += ch;
    } else if (ch === ";") {
      const after = line.slice(i + 1);
      const nextIsDirective = /^\s*(?:click|links?|callback)\b/i.test(after);
      const isHtmlEntity = /&(?:[A-Za-z][A-Za-z0-9]*|#[0-9]+|#x[0-9a-fA-F]+)$/.test(cur);
      const isMermaidNumEntity =
        /#[0-9]+$/.test(cur) &&
        !/^\s*(?:style|classDef|linkStyle)\b/i.test(cur) &&
        !/(?:fill|stroke|color|background)\s*:\s*#[0-9]+$/i.test(cur);
      let keepEntity = false;
      if (isHtmlEntity || isMermaidNumEntity) {
        if (!nextIsDirective) {
          keepEntity = true;
        } else if ((bracketStack.length > 0 || inPipe) && hasClosingDelimiterAhead(after, bracketStack, inPipe)) {
          keepEntity = true;
        }
      }
      if (keepEntity) {
        cur += ch;
      } else {
        parts.push(cur);
        cur = "";
        bracketStack.length = 0;
        inPipe = false;
      }
    } else {
      cur += ch;
    }
  }
  parts.push(cur);
  return parts;
}

const MERMAID_EDGE_OP_RE = /^(?:--|==|-\.|\|\||\}\{|\|<|->|->>|-x|-\)|o--|\*--|:)/;
const MERMAID_LINK_EDGE_OP_RE = /^(?:--|==|-\.|\|\||\}\{|\|<|->|->>|-x|-\)|o--|\*--)/;
const MERMAID_EDGE_TOKEN_RE =
  /^(?:<?(?:--+|=+|-\.+-?|~+)[>ox]?|[ox<*]--+[>ox]?|\.\.[>|]|<\|--|--\|>|->>?|-->>?|-x|-\)|[|}o][|}o]--[o{|][o{|]|<--?>?|:)$/;

const MERMAID_ENTITY_SENTINELS: ReadonlyArray<readonly [string, string]> = [
  ["\uFB02\u00B0\u00B0", "&#"],
  ["\uFB02\u00B0", "&"],
  ["\u00B6\u00DF", ";"],
];

function decodeMermaidEntities(raw: string): string {
  let cur = raw;
  for (let pass = 0; pass < 8; pass++) {
    let desentinel = cur;
    for (const [sentinel, replacement] of MERMAID_ENTITY_SENTINELS) {
      if (desentinel.includes(sentinel)) {
        desentinel = desentinel.replaceAll(sentinel, replacement);
      }
    }
    const afterHtml = desentinel
      .replace(/&#x([0-9a-fA-F]+);?/gi, (_, hex: string) => {
        const cp = Number.parseInt(hex, 16);
        return Number.isFinite(cp) && cp > 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : "";
      })
      .replace(/&#([0-9]+);?/g, (_, dec: string) => {
        const cp = Number.parseInt(dec, 10);
        return Number.isFinite(cp) && cp > 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : "";
      })
      .replace(/&colon;?/gi, ":")
      .replace(/&num;?/gi, "#")
      .replace(/&amp;?/gi, "&")
      .replace(/&(?:tab|newline);?/gi, "");
    const next = afterHtml
      .replace(/(?<!&)#x([0-9a-fA-F]+);/gi, (_, hex: string) => {
        const cp = Number.parseInt(hex, 16);
        return Number.isFinite(cp) && cp > 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : "";
      })
      .replace(/(?<!&)#([0-9]+);/g, (_, dec: string) => {
        const cp = Number.parseInt(dec, 10);
        return Number.isFinite(cp) && cp > 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : "";
      })
      .replace(/(?<!&)#colon;/gi, ":")
      .replace(/(?<!&)#num;/gi, "#")
      .replace(/(?<!&)#amp;/gi, "&")
      .replace(/(?<!&)#(?:tab|newline);/gi, "");
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function isUnsafeMermaidUrl(rawUrl: string): boolean {
  const decoded = decodeMermaidEntities(rawUrl);
  const normalized = decoded.replace(/[\u0000-\u0020\u007F\uFFFD]+/g, "");
  if (/(?:javascript|data|vbscript)\s*:/i.test(decoded) || /(?:javascript|data|vbscript):/i.test(normalized)) {
    return true;
  }
  const schemeMatch = normalized.match(/^([A-Za-z][A-Za-z0-9+.-]*):/);
  return Boolean(schemeMatch && !/^(?:http|https)$/i.test(schemeMatch[1]));
}

export function isUnsafeMermaidClickStatement(stmt: string): boolean {
  const trimmed = stmt.trim();
  const match = trimmed.match(/^click\s+(\S+)\s+([\s\S]+)$/i);
  if (match) {
    const nodeId = match[1];
    const rest = match[2].trim();
    // Exclude valid diagram edges where a node/participant/entity happens to be named `click`
    if (MERMAID_EDGE_TOKEN_RE.test(nodeId) || MERMAID_EDGE_OP_RE.test(rest)) {
      return false;
    }
    // 1. Strip any `click ... call ...` directive (including Gantt `click id href "..." call fn()`)
    const unquotedRest = rest.replace(/"[^"]*"|'[^']*'/g, " ");
    if (/\bcall\b/i.test(unquotedRest)) {
      return true;
    }
    // 2. Strip control-char / entity-obfuscated dangerous URL schemes
    const decodedRest = decodeMermaidEntities(rest);
    const compactRest = decodedRest.replace(/[\u0000-\u0020\u007F\uFFFD]+/g, "");
    if (/(?:javascript|data|vbscript)\s*:/i.test(decodedRest) || /(?:javascript|data|vbscript):/i.test(compactRest)) {
      return true;
    }
    // 3. Allow only safe http/https/relative href directives; strip callbacks and non-HTTP(S) schemes
    const hrefMatch = rest.match(
      /^(?:href\s+)?(["'])(.*?)\1(?:\s+(["'])(?:(?!\3).)*\3)?(?:\s+_(?:self|blank|parent|top))?\s*$/i
    );
    if (!hrefMatch) {
      return true;
    }
    return isUnsafeMermaidUrl(hrefMatch[2]);
  }

  // classDiagram `callback ClassName "fn" ["tooltip"]`
  const cbMatch = trimmed.match(/^callback\s+(\S+)\s+([\s\S]+)$/i);
  if (cbMatch) {
    const cbTok = cbMatch[1];
    const cbRest = cbMatch[2].trim();
    if (MERMAID_EDGE_TOKEN_RE.test(cbTok) || MERMAID_EDGE_OP_RE.test(cbRest)) {
      return false;
    }
    return true;
  }

  // sequenceDiagram `link Participant: Label @ URL` (checked BEFORE classDiagram link; only handles @-links)
  const seqLinkMatch = trimmed.match(/^link\s+([^:\s"'][^:"']*?)\s*:\s*([\s\S]+)$/i);
  if (seqLinkMatch) {
    const firstTok = seqLinkMatch[1].trim().split(/\s+/)[0] || "";
    const body = seqLinkMatch[2].trim();
    if (MERMAID_EDGE_TOKEN_RE.test(firstTok)) {
      return false;
    }
    if (body.includes("@")) {
      const firstAt = body.indexOf("@");
      const lastAt = body.lastIndexOf("@");
      const firstUrl = body.slice(firstAt + 1).trim();
      const lastUrl = body.slice(lastAt + 1).trim();
      return !firstUrl || isUnsafeMermaidUrl(firstUrl) || isUnsafeMermaidUrl(lastUrl);
    }
  }

  // classDiagram `link ClassName "url" ["tooltip"]` — fail closed on non-edge unrecognized forms
  const linkMatch = trimmed.match(/^link\s+(\S+)\s+([\s\S]+)$/i);
  if (linkMatch) {
    const targetTok = linkMatch[1];
    const rest = linkMatch[2].trim();
    if (MERMAID_EDGE_TOKEN_RE.test(targetTok) || MERMAID_LINK_EDGE_OP_RE.test(rest)) {
      return false;
    }
    const clsLinkMatch = rest.match(
      /^(["'])(.*?)\1(?:\s+(["'])(?:(?!\3).)*\3)?(?:\s+_(?:self|blank|parent|top))?\s*$/i
    );
    if (!clsLinkMatch) {
      return true;
    }
    return isUnsafeMermaidUrl(clsLinkMatch[2]);
  }

  // sequenceDiagram `links Participant: {"Label": "url", ...}`
  const linksMatch = trimmed.match(/^links\s+([^:\s][^:]*?)\s*:\s*([\s\S]+)$/i);
  if (linksMatch) {
    const firstTok = linksMatch[1].trim().split(/\s+/)[0] || "";
    if (MERMAID_EDGE_TOKEN_RE.test(firstTok)) {
      return false;
    }
    const rawJson = linksMatch[2].trim();
    if (!rawJson.startsWith("{")) {
      return false;
    }
    try {
      const parsed: unknown = JSON.parse(rawJson);
      return Object.values(parsed as Record<string, unknown>).some(
        (v) => typeof v !== "string" || isUnsafeMermaidUrl(v)
      );
    } catch {
      return true;
    }
  }

  return false;
}

export function sanitizeMermaidCode(rawCode: string): string {
  // Normalize CR / CRLF line endings first so bare `\r` cannot bypass frontmatter, directive, or click checks.
  // Iteratively strip leading whitespace/BOM, Mermaid v12 YAML frontmatter (without requiring symmetric fence
  // indentation), closed/unclosed `%%{...` directives, and unsafe click statements to a fixed point.
  let cleaned = (rawCode || "").replace(/\r\n?/g, "\n");
  while (true) {
    const withoutDirectives = cleaned
      .replace(/^[\s\uFEFF]+/, "")
      .replace(/^---[^\S\n]*\n(?:[\s\S]*?\n)?[^\S\n]*---[^\S\n]*(?:\n|$)/, "")
      .replace(/%%\{[\s\S]*?(?:\}%%|$)/g, "");
    const cleanedLines: string[] = [];
    for (const line of withoutDirectives.split("\n")) {
      const stmts = splitMermaidStatements(line);
      const kept = stmts.filter((stmt) => !isUnsafeMermaidClickStatement(stmt));
      if (kept.length === stmts.length) {
        cleanedLines.push(line);
        continue;
      }
      const nonEmpty = kept.map((s) => s.trim()).filter(Boolean);
      if (nonEmpty.length > 0) {
        const indent = (line.match(/^(\s*)/) || ["", ""])[1];
        cleanedLines.push(`${indent}${nonEmpty.join("; ")}`);
      }
    }
    const nextCleaned = cleanedLines.join("\n");
    if (nextCleaned === cleaned) {
      break;
    }
    cleaned = nextCleaned;
  }
  return cleaned.trim();
}

const MERMAID_FORBIDDEN_DOMPURIFY_TAGS = [
  "dialog",
  "form",
  "input",
  "button",
  "textarea",
  "select",
  "option",
  "optgroup",
  "fieldset",
  "img",
  "audio",
  "video",
  "source",
  "track",
  "picture",
  "iframe",
  "frame",
  "frameset",
  "object",
  "embed",
  "applet",
  "link",
  "meta",
  "base",
  "script",
  "noscript",
  "template",
  "style",
  "svg",
  "math",
] as const;

const MERMAID_FORBIDDEN_LABEL_ATTRS = [
  "id",
  "name",
  "popover",
  "popovertarget",
  "popovertargetaction",
  "src",
  "srcset",
  "poster",
  "action",
  "formaction",
  "ping",
  "background",
  "xlink:href",
  "data-spec-ref",
  "data-mermaid-index",
  "data-c4-entity",
  "data-c4-highlight",
  "data-c4-edge-state",
  "data-blast-hop",
  "data-risk-level",
  "data-risk-score",
] as const;

const MERMAID_SVG_FORBIDDEN_TAGS = new Set<string>([
  "dialog",
  "form",
  "input",
  "button",
  "textarea",
  "select",
  "option",
  "optgroup",
  "fieldset",
  "img",
  "image",
  "feimage",
  "audio",
  "video",
  "source",
  "track",
  "picture",
  "iframe",
  "frame",
  "frameset",
  "object",
  "embed",
  "applet",
  "link",
  "meta",
  "base",
  "script",
  "noscript",
  "template",
  "animate",
  "set",
  "animatemotion",
  "animatetransform",
  "handler",
]);

// Option A strict HTML allowlist inside Mermaid `<foreignObject>` label subtrees:
// only benign phrasing/layout tags survive; active/media/form/embedded subtrees are removed,
// and any other disallowed tag (such as `<a>`, `<details>`, `<table>`, custom elements) is unwrapped.
const FOREIGN_OBJECT_ALLOWED_TAGS = new Set<string>([
  "div",
  "span",
  "p",
  "br",
  "b",
  "strong",
  "i",
  "em",
  "code",
  "small",
  "sub",
  "sup",
  "ul",
  "ol",
  "li",
]);

const FOREIGN_OBJECT_DROP_SUBTREE_TAGS = new Set<string>([
  "style",
  "svg",
  "math",
  "foreignobject",
  "canvas",
  "marquee",
  "portal",
  "slot",
  "title",
  "head",
  "html",
  "body",
]);

// Only Mermaid 12.4.1's own label classes are allowed inside `<foreignObject>`, blocking
// portal hook spoofing (`md-*`, `heading-anchor-link`) AND Tailwind utility-class overlays
// (e.g. `class="fixed inset-0 z-50 w-screen h-screen"`).
const FOREIGN_OBJECT_ALLOWED_CLASSES = new Set<string>([
  "labelBkg",
  "nodeLabel",
  "edgeLabel",
  "markdown-node-label",
  "cluster-label",
  "label",
]);

const ALWAYS_FORBIDDEN_ATTRS = new Set<string>([
  "popover",
  "popovertarget",
  "popovertargetaction",
  "src",
  "srcset",
  "poster",
  "action",
  "formaction",
  "ping",
  "background",
  "dynsrc",
  "lowsrc",
  "codebase",
  "archive",
  "data-spec-ref",
  "data-mermaid-index",
  "data-c4-entity",
  "data-c4-highlight",
  "data-c4-edge-state",
  "data-blast-hop",
  "data-risk-level",
  "data-risk-score",
  "data-c4-connection-pill",
  "data-c4-fullpage-trigger",
  "data-document-mermaid",
  "data-copy-label",
  "data-lang",
  "data-alert-type",
]);

const RESERVED_PORTAL_CLASSES = new Set<string>([
  "heading-anchor-link",
  "spec-heading",
  "c4-heatmap-node",
]);

const RESERVED_PORTAL_IDS = new Set<string>([
  "root",
  "c4DiagramContainer",
  "c4DiagramStage",
  "c4ActiveDiagram",
]);

// Strict allowlist of SVG stylesheet & SVG element inline CSS properties emitted by Mermaid 12.4.1.
// Any unlisted property (`position`, `inset*`, `top`/`left`/`right`/`bottom`, `z-index`,
// `background-image`, `border-image`, `content`, arbitrary `--*`, future CSS features) is blocked.
const SVG_ALLOWED_CSS_PROPS = new Set<string>([
  "--mermaid-font-family",
  "fill",
  "fill-opacity",
  "fill-rule",
  "stroke",
  "stroke-width",
  "stroke-dasharray",
  "stroke-dashoffset",
  "stroke-linecap",
  "stroke-linejoin",
  "stroke-miterlimit",
  "stroke-opacity",
  "opacity",
  "rx",
  "ry",
  "shape-rendering",
  "filter",
  "clip-path",
  "mask",
  "marker-start",
  "marker-mid",
  "marker-end",
  "dominant-baseline",
  "alignment-baseline",
  "text-anchor",
  "dy",
  "color",
  "background",
  "background-color",
  "border",
  "border-top",
  "border-right",
  "border-bottom",
  "border-left",
  "border-radius",
  "box-shadow",
  "font-family",
  "font-size",
  "font-style",
  "font-weight",
  "line-height",
  "text-align",
  "text-decoration",
  "vertical-align",
  "white-space",
  "word-break",
  "padding",
  "margin",
  "display",
  "align-items",
  "justify-content",
  "max-width",
  "min-width",
  "width",
  "height",
  "overflow",
  "cursor",
  "pointer-events",
  "animation",
  "transition-duration",
  "transform",
  "scale",
]);

const SVG_LOCAL_URL_PROPS = new Set<string>([
  "fill",
  "stroke",
  "filter",
  "clip-path",
  "mask",
  "marker-start",
  "marker-mid",
  "marker-end",
]);

const SVG_URL_PRESENTATION_ATTRS = new Set<string>([
  ...SVG_LOCAL_URL_PROPS,
  "cursor",
]);

const LOCAL_FRAGMENT_REF_RE = /^#[A-Za-z0-9_.:-]+$/;
const VIEWPORT_UNIT_RE = /\d(?:(?:d|s|l)?(?:vw|vh|vi|vb|vmin|vmax)|cq(?:w|h|i|b|min|max))\b/i;
const SAFE_HEX_COLOR_RE = /^#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})$/i;
const SAFE_NAMED_COLOR_RE = /^[a-z]{3,24}$/i;
const SAFE_RGB_COLOR_RE =
  /^rgba?\(\s*(\d+(?:\.\d+)?%?)(?:\s*,\s*|\s+)(\d+(?:\.\d+)?%?)(?:\s*,\s*|\s+)(\d+(?:\.\d+)?%?)(?:\s*[,/]\s*(\d+(?:\.\d+)?%?))?\s*\)$/i;
const SAFE_HSL_COLOR_RE =
  /^hsla?\(\s*(-?\d+(?:\.\d+)?(?:deg|rad|grad|turn)?)(?:\s*,\s*|\s+)(\d+(?:\.\d+)?%)(?:\s*,\s*|\s+)(\d+(?:\.\d+)?%)(?:\s*[,/]\s*(\d+(?:\.\d+)?%?))?\s*\)$/i;
const BOUNDED_LENGTH_RE = /^(\d+(?:\.\d+)?)(px|em|rem|%)$/i;
const UNITLESS_NUMBER_RE = /^\d+(?:\.\d+)?$/;

function decodeCssEscapes(raw: string): string {
  let cur = raw;
  for (let pass = 0; pass < 4; pass += 1) {
    const next = cur
      .replace(/\/\*[\s\S]*?(?:\*\/|$)/g, "")
      .replace(/\\([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?/g, (_, hex: string) => {
        const cp = Number.parseInt(hex, 16);
        return Number.isFinite(cp) && cp > 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : "";
      })
      .replace(/\\([^\r\n\f])/g, "$1");
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function splitCssDeclarations(cssText: string): string[] {
  const out: string[] = [];
  let cur = "";
  let quote = "";
  let parenDepth = 0;
  for (let i = 0; i < cssText.length; i += 1) {
    const ch = cssText[i];
    if (quote) {
      cur += ch;
      if (ch === "\\" && i + 1 < cssText.length) {
        i += 1;
        cur += cssText[i];
      } else if (ch === quote) {
        quote = "";
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      cur += ch;
    } else if (ch === "(") {
      parenDepth += 1;
      cur += ch;
    } else if (ch === ")") {
      if (parenDepth > 0) parenDepth -= 1;
      cur += ch;
    } else if (ch === ";" && parenDepth === 0) {
      out.push(cur);
      cur = "";
    } else {
      cur += ch;
    }
  }
  if (cur.trim()) out.push(cur);
  return out;
}

function hasOnlySafeLocalUrlRefs(decodedVal: string): boolean {
  const urlCallRe = /url\s*\(/gi;
  let match: RegExpExecArray | null;
  while ((match = urlCallRe.exec(decodedVal)) !== null) {
    const startArg = match.index + match[0].length;
    let i = startArg;
    let quote = "";
    let closeIdx = -1;
    while (i < decodedVal.length) {
      const ch = decodedVal[i];
      if (quote) {
        if (ch === "\\" && i + 1 < decodedVal.length) {
          i += 2;
          continue;
        }
        if (ch === quote) quote = "";
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === ")") {
        closeIdx = i;
        break;
      }
      i += 1;
    }
    if (closeIdx < 0) return false;
    let arg = decodedVal.slice(startArg, closeIdx).trim();
    if (
      (arg.startsWith('"') && arg.endsWith('"') && arg.length >= 2) ||
      (arg.startsWith("'") && arg.endsWith("'") && arg.length >= 2)
    ) {
      arg = arg.slice(1, -1).trim();
    }
    if (!LOCAL_FRAGMENT_REF_RE.test(arg)) return false;
    urlCallRe.lastIndex = closeIdx + 1;
  }
  return true;
}

function validateBoundedCssLength(
  token: string,
  limits: { minPx?: number; maxPx: number; minEm?: number; maxEm: number; minPct?: number; maxPct: number }
): string | null {
  const minPx = limits.minPx ?? 0;
  if (token === "0") {
    return minPx <= 0 ? "0" : null;
  }
  const match = BOUNDED_LENGTH_RE.exec(token);
  if (!match) return null;
  const num = Number.parseFloat(match[1]);
  const unit = match[2].toLowerCase();
  if (!Number.isFinite(num) || num < 0) return null;
  if (unit === "px") {
    return num >= minPx && num <= limits.maxPx ? `${match[1]}px` : null;
  }
  if (unit === "em" || unit === "rem") {
    const minEm = limits.minEm ?? 0;
    return num >= minEm && num <= limits.maxEm ? `${match[1]}${unit}` : null;
  }
  const minPct = limits.minPct ?? 0;
  return num >= minPct && num <= limits.maxPct ? `${match[1]}%` : null;
}

function validateSafeCssColor(val: string): string | null {
  if (SAFE_HEX_COLOR_RE.test(val) || SAFE_NAMED_COLOR_RE.test(val)) {
    return val.toLowerCase();
  }
  if (SAFE_RGB_COLOR_RE.test(val) || SAFE_HSL_COLOR_RE.test(val)) {
    return val.replace(/\s+/g, " ");
  }
  return null;
}

function validateSafeCssBorder(val: string): string | null {
  const lower = val.toLowerCase();
  if (lower === "none" || lower === "0") return lower;
  const match = /^(\d+(?:\.\d+)?px|0)\s+(solid|dashed|dotted|double)\s+(.+)$/i.exec(val);
  if (!match) return null;
  const width = validateBoundedCssLength(match[1], { maxPx: 8, maxEm: 0, maxPct: 0 });
  const color = validateSafeCssColor(match[3].trim());
  if (!width || !color) return null;
  return `${width} ${match[2].toLowerCase()} ${color}`;
}

function validateForeignObjectWidth(val: string, allowNone: boolean): string | null {
  const lower = val.toLowerCase();
  if (
    lower === "auto" ||
    lower === "fit-content" ||
    lower === "max-content" ||
    lower === "min-content" ||
    (allowNone && lower === "none")
  ) {
    return lower;
  }
  return validateBoundedCssLength(val, { maxPx: 1200, maxEm: 80, maxPct: 100 });
}

// Strict Option A allowlist of benign Mermaid/C4 `<foreignObject>` layout & typography CSS
// properties with bounded literal value validators. Unknown properties, positioning, stacking,
// custom properties (`--*`), CSS functions (`var()`, `url()`, `image()`, `calc()`, `expression()`),
// and viewport units (`vw`/`vh`) are rejected by default.
const FOREIGN_OBJECT_CSS_VALIDATORS: Record<string, (val: string) => string | null> = {
  display: (val) =>
    /^(?:table|table-cell|block|inline|inline-block)$/i.test(val) ? val.toLowerCase() : null,
  "white-space": (val) =>
    /^(?:normal|nowrap|pre|pre-wrap|pre-line|break-spaces)$/i.test(val) ? val.toLowerCase() : null,
  "word-break": (val) =>
    /^(?:normal|break-word|break-all|keep-all)$/i.test(val) ? val.toLowerCase() : null,
  "text-align": (val) =>
    /^(?:left|right|center|start|end)$/i.test(val) ? val.toLowerCase() : null,
  "line-height": (val) => {
    if (val.toLowerCase() === "normal") return "normal";
    if (UNITLESS_NUMBER_RE.test(val)) {
      const n = Number.parseFloat(val);
      return Number.isFinite(n) && n >= 0.5 && n <= 4 ? val : null;
    }
    return validateBoundedCssLength(val, { minPx: 8, maxPx: 64, minEm: 0.5, maxEm: 4, minPct: 50, maxPct: 400 });
  },
  width: (val) => validateForeignObjectWidth(val, false),
  "min-width": (val) => validateForeignObjectWidth(val, false),
  "max-width": (val) => validateForeignObjectWidth(val, true),
  padding: (val) => {
    const parts = val.split(/\s+/).filter(Boolean);
    if (parts.length < 1 || parts.length > 4) return null;
    const clean: string[] = [];
    for (const part of parts) {
      const ok = validateBoundedCssLength(part, { maxPx: 48, maxEm: 3, maxPct: 25 });
      if (!ok) return null;
      clean.push(ok);
    }
    return clean.join(" ");
  },
  "font-size": (val) =>
    validateBoundedCssLength(val, { minPx: 6, maxPx: 48, minEm: 0.5, maxEm: 3, minPct: 50, maxPct: 300 }),
  "font-weight": (val) =>
    /^(?:normal|bold|bolder|lighter|[1-9]00)$/i.test(val) ? val.toLowerCase() : null,
  "font-style": (val) =>
    /^(?:normal|italic|oblique)$/i.test(val) ? val.toLowerCase() : null,
  color: validateSafeCssColor,
  "background-color": validateSafeCssColor,
  border: validateSafeCssBorder,
};

function sanitizeForeignObjectCss(rawStyle: string): string {
  const withoutComments = rawStyle.replace(/\/\*[\s\S]*?(?:\*\/|$)/g, "");
  const kept: string[] = [];
  for (const decl of splitCssDeclarations(withoutComments)) {
    const colonIdx = decl.indexOf(":");
    if (colonIdx <= 0) continue;
    const rawProp = decl.slice(0, colonIdx).trim();
    const rawVal = decl.slice(colonIdx + 1).trim();
    if (!rawProp || !rawVal) continue;

    if (rawProp.includes("\\") || rawVal.includes("\\")) continue;
    const prop = decodeCssEscapes(rawProp).replace(/[\u0000-\u001F\u007F]+/g, "").trim().toLowerCase();
    const validator = Object.prototype.hasOwnProperty.call(FOREIGN_OBJECT_CSS_VALIDATORS, prop)
      ? FOREIGN_OBJECT_CSS_VALIDATORS[prop]
      : undefined;
    if (!validator) continue;

    const decodedVal = decodeCssEscapes(rawVal)
      .replace(/[\u0000-\u001F\u007F]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();
    const importantMatch = /\s*!\s*important\s*$/i.exec(decodedVal);
    const isImportant = Boolean(importantMatch);
    const coreVal = (importantMatch ? decodedVal.slice(0, importantMatch.index) : decodedVal).trim();
    if (!coreVal || coreVal.length > 128 || /[\\;{}@<>'"]/.test(coreVal)) continue;

    const validated = validator(coreVal);
    if (!validated) continue;
    kept.push(`${prop}: ${validated}${isImportant ? " !important" : ""}`);
  }
  return kept.join("; ");
}

function hasUnsafeCssFunctionOrScheme(decodedVal: string): boolean {
  const compactVal = decodedVal.replace(/\s+/g, "").toLowerCase();
  return (
    /@import\b/i.test(decodedVal) ||
    /expression\s*\(/i.test(decodedVal) ||
    compactVal.includes("expression(") ||
    /(?:^|[^a-z0-9_-])var\s*\(/i.test(decodedVal) ||
    /(?:^|[^a-z0-9_-])var\(/.test(compactVal) ||
    /(?:^|[^a-z0-9_-])env\s*\(/i.test(decodedVal) ||
    /(?:^|[^a-z0-9_-])env\(/.test(compactVal) ||
    /(?:-webkit-)?image-set\s*\(/i.test(decodedVal) ||
    compactVal.includes("image-set(") ||
    /(?:^|[^a-z0-9_-])image\s*\(/i.test(decodedVal) ||
    /(?:^|[^a-z0-9_-])image\(/.test(compactVal) ||
    /(?:^|[^a-z0-9_-])cross-fade\s*\(/i.test(decodedVal) ||
    compactVal.includes("cross-fade(") ||
    /(?:^|[^a-z0-9_-])element\s*\(/i.test(decodedVal) ||
    /(?:^|[^a-z0-9_-])element\(/.test(compactVal) ||
    /\bsrc\s*\(/i.test(decodedVal) ||
    /(?:^|[^a-z0-9_-])src\(/.test(compactVal) ||
    /(?:javascript|vbscript|data)\s*:/i.test(decodedVal) ||
    /(?:javascript|vbscript|data):/i.test(compactVal)
  );
}

function hasBalancedCssQuotes(value: string): boolean {
  let quote = "";
  for (let i = 0; i < value.length; i += 1) {
    const ch = value[i];
    if (quote) {
      if (ch === quote) quote = "";
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    }
  }
  return quote === "";
}

function sanitizeSvgCss(rawStyle: string): string {
  const withoutComments = rawStyle.replace(/\/\*[\s\S]*?(?:\*\/|$)/g, "");
  const kept: string[] = [];
  for (const decl of splitCssDeclarations(withoutComments)) {
    const colonIdx = decl.indexOf(":");
    if (colonIdx <= 0) continue;
    const rawProp = decl.slice(0, colonIdx).trim();
    const rawVal = decl.slice(colonIdx + 1).trim();
    if (!rawProp || !rawVal) continue;
    if (rawProp.includes("\\") || rawVal.includes("\\")) continue;

    const prop = decodeCssEscapes(rawProp).replace(/[\u0000-\u001F\u007F]+/g, "").trim().toLowerCase();
    if (!SVG_ALLOWED_CSS_PROPS.has(prop)) continue;

    const decodedVal = decodeCssEscapes(rawVal).replace(/[\u0000-\u001F\u007F]+/g, " ").trim();
    if (!decodedVal || /[\\;{}@<>]/.test(decodedVal) || !hasBalancedCssQuotes(decodedVal)) continue;
    if (hasUnsafeCssFunctionOrScheme(decodedVal) || VIEWPORT_UNIT_RE.test(decodedVal)) {
      continue;
    }

    const compactVal = decodedVal.replace(/\s+/g, "").toLowerCase();
    if (/url\s*\(/i.test(decodedVal) || compactVal.includes("url(")) {
      if (!SVG_LOCAL_URL_PROPS.has(prop) || !hasOnlySafeLocalUrlRefs(decodedVal)) continue;
    }
    kept.push(`${prop}: ${decodedVal}`);
  }
  return kept.join("; ");
}

function stripUnsafeCssAtRules(cssText: string): string {
  let out = "";
  let i = 0;
  const n = cssText.length;
  let outerQuote = "";
  while (i < n) {
    const curCh = cssText[i];
    if (outerQuote) {
      out += curCh;
      if (curCh === "\\" && i + 1 < n) {
        i += 1;
        out += cssText[i];
      } else if (curCh === outerQuote) {
        outerQuote = "";
      }
      i += 1;
      continue;
    }
    if (curCh === '"' || curCh === "'") {
      outerQuote = curCh;
      out += curCh;
      i += 1;
      continue;
    }
    if (curCh === "@") {
      let end = i + 1;
      let quote = "";
      while (end < n) {
        const ch = cssText[end];
        if (quote) {
          if (ch === "\\" && end + 1 < n) {
            end += 2;
            continue;
          }
          if (ch === quote) quote = "";
        } else if (ch === '"' || ch === "'") {
          quote = ch;
        } else if (ch === ";" || ch === "{" || ch === "}") {
          break;
        }
        end += 1;
      }
      const head = decodeCssEscapes(cssText.slice(i, end)).trimStart().toLowerCase();
      if (/^@(?:-webkit-)?keyframes\b/.test(head)) {
        out += curCh;
        i += 1;
        continue;
      }
      if (end < n && cssText[end] === "{") {
        let depth = 1;
        let k = end + 1;
        let bQuote = "";
        while (k < n && depth > 0) {
          const ch = cssText[k];
          if (bQuote) {
            if (ch === "\\" && k + 1 < n) {
              k += 2;
              continue;
            }
            if (ch === bQuote) bQuote = "";
          } else if (ch === '"' || ch === "'") {
            bQuote = ch;
          } else if (ch === "{") {
            depth += 1;
          } else if (ch === "}") {
            depth -= 1;
          }
          k += 1;
        }
        i = k;
        continue;
      }
      i = end < n && cssText[end] === ";" ? end + 1 : end;
      continue;
    }
    out += curCh;
    i += 1;
  }
  return out;
}

function findMatchingCssBrace(cssText: string, openIdx: number): number {
  let depth = 1;
  let i = openIdx + 1;
  let quote = "";
  while (i < cssText.length && depth > 0) {
    const ch = cssText[i];
    if (quote) {
      if (ch === "\\" && i + 1 < cssText.length) {
        i += 2;
        continue;
      }
      if (ch === quote) quote = "";
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === "{") {
      depth += 1;
    } else if (ch === "}") {
      depth -= 1;
      if (depth === 0) return i;
    }
    i += 1;
  }
  return cssText.length;
}

function findNextTopLevelCssChar(cssText: string, start: number, target: string): number {
  let quote = "";
  let parenDepth = 0;
  for (let i = start; i < cssText.length; i += 1) {
    const ch = cssText[i];
    if (quote) {
      if (ch === "\\" && i + 1 < cssText.length) {
        i += 1;
        continue;
      }
      if (ch === quote) quote = "";
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === "(") {
      parenDepth += 1;
    } else if (ch === ")") {
      if (parenDepth > 0) parenDepth -= 1;
    } else if (ch === target && parenDepth === 0) {
      return i;
    }
  }
  return -1;
}

const SAFE_KEYFRAMES_PRELUDE_RE = /^@keyframes\s+[A-Za-z0-9_-]+$/i;
const UNSAFE_CSS_SELECTOR_PSEUDO_RE = /:\s*(?:has|is|where|not|matches|host|host-context)\s*\(/i;
const GLOBAL_DOCUMENT_SELECTOR_RE =
  /(?:^|[\s>+~,(])(?:html|body|head|script|style|iframe|link|meta|:root)(?=$|[\s>+~.,:#[)])/i;

function splitCssSelectorList(rawSelector: string): string[] {
  const parts: string[] = [];
  let cur = "";
  let quote = "";
  let parenDepth = 0;
  let bracketDepth = 0;
  for (let i = 0; i < rawSelector.length; i += 1) {
    const ch = rawSelector[i];
    if (quote) {
      cur += ch;
      if (ch === "\\" && i + 1 < rawSelector.length) {
        i += 1;
        cur += rawSelector[i];
      } else if (ch === quote) {
        quote = "";
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      cur += ch;
    } else if (ch === "(") {
      parenDepth += 1;
      cur += ch;
    } else if (ch === ")") {
      parenDepth = Math.max(0, parenDepth - 1);
      cur += ch;
    } else if (ch === "[") {
      bracketDepth += 1;
      cur += ch;
    } else if (ch === "]") {
      bracketDepth = Math.max(0, bracketDepth - 1);
      cur += ch;
    } else if (ch === "," && parenDepth === 0 && bracketDepth === 0) {
      if (cur.trim()) parts.push(cur.trim());
      cur = "";
    } else {
      cur += ch;
    }
  }
  if (cur.trim()) parts.push(cur.trim());
  return parts;
}

function isSafeCssSelectorItem(sel: string): boolean {
  if (!sel || sel.includes("\\")) return false;
  const decoded = decodeCssEscapes(sel).replace(/[\u0000-\u001F\u007F]+/g, " ").trim();
  if (!decoded || /[\\;{}@<>]/.test(decoded) || !hasBalancedCssQuotes(decoded)) return false;
  if (hasUnsafeCssFunctionOrScheme(decoded)) return false;
  if (UNSAFE_CSS_SELECTOR_PSEUDO_RE.test(decoded) || GLOBAL_DOCUMENT_SELECTOR_RE.test(decoded)) {
    return false;
  }
  return true;
}

function startsWithScopeId(sel: string, scopeId: string): boolean {
  const prefix = `#${scopeId}`;
  if (!sel.startsWith(prefix)) return false;
  if (sel.length === prefix.length) return true;
  return /[\s>+~.:[,]/.test(sel[prefix.length]);
}

function sanitizeTopLevelCssSelector(rawSelector: string, scopeId?: string): string | null {
  const trimmed = rawSelector.trim();
  if (!trimmed || trimmed.includes("\\")) return null;
  if (trimmed.startsWith("@")) {
    return SAFE_KEYFRAMES_PRELUDE_RE.test(trimmed) ? trimmed : null;
  }
  const kept: string[] = [];
  for (const item of splitCssSelectorList(trimmed)) {
    if (!isSafeCssSelectorItem(item)) continue;
    if (scopeId && !startsWithScopeId(item, scopeId)) {
      kept.push(`#${scopeId} ${item}`);
    } else {
      kept.push(item);
    }
  }
  return kept.length > 0 ? kept.join(", ") : null;
}

function sanitizeNestedCssSelector(rawSelector: string, inKeyframes: boolean): string | null {
  const trimmed = rawSelector.trim();
  if (!trimmed || trimmed.includes("\\")) return null;
  if (inKeyframes) {
    const stops = splitCssSelectorList(trimmed);
    const valid = stops.filter((s) => /^(?:from|to|\d+(?:\.\d+)?%)$/i.test(s));
    return valid.length > 0 ? valid.join(", ") : null;
  }
  const kept = splitCssSelectorList(trimmed).filter(isSafeCssSelectorItem);
  return kept.length > 0 ? kept.join(", ") : null;
}

function sanitizeCssBlockBody(body: string, depth = 0, inKeyframes = false): string {
  if (depth > 8) return "";
  const firstOpen = findNextTopLevelCssChar(body, 0, "{");
  if (firstOpen < 0) {
    return sanitizeSvgCss(body);
  }

  let out = "";
  let pos = 0;
  while (pos < body.length) {
    const openIdx = findNextTopLevelCssChar(body, pos, "{");
    if (openIdx < 0) {
      const cleanTail = sanitizeSvgCss(body.slice(pos));
      if (cleanTail) {
        out += out ? ` ${cleanTail}` : cleanTail;
      }
      break;
    }
    const closeIdx = findMatchingCssBrace(body, openIdx);
    const prelude = body.slice(pos, openIdx);

    // Split prelude at the last top-level semicolon: anything before it is bare CSS Nesting
    // declarations (sanitized via sanitizeSvgCss); only the remainder is the nested selector.
    let lastSemi = -1;
    let searchFrom = 0;
    while (searchFrom < prelude.length) {
      const semi = findNextTopLevelCssChar(prelude, searchFrom, ";");
      if (semi < 0) break;
      lastSemi = semi;
      searchFrom = semi + 1;
    }
    if (lastSemi >= 0) {
      const cleanDecls = sanitizeSvgCss(prelude.slice(0, lastSemi));
      if (cleanDecls) {
        out += `${cleanDecls}; `;
      }
    }
    const rawNestedSelector = lastSemi >= 0 ? prelude.slice(lastSemi + 1) : prelude;
    const inner = body.slice(openIdx + 1, closeIdx);
    const cleanInner = sanitizeCssBlockBody(inner, depth + 1, false);
    const safeNestedSelector = sanitizeNestedCssSelector(rawNestedSelector, inKeyframes);
    if (safeNestedSelector && cleanInner) {
      out += `${safeNestedSelector}{${cleanInner}}`;
    }
    pos = closeIdx < body.length ? closeIdx + 1 : body.length;
  }
  return out;
}

function sanitizeSvgStyleSheet(cssText: string, scopeId?: string): string {
  const stripped = stripUnsafeCssAtRules(cssText.replace(/\/\*[\s\S]*?(?:\*\/|$)/g, ""));
  let out = "";
  let i = 0;
  const n = stripped.length;
  while (i < n) {
    const openIdx = findNextTopLevelCssChar(stripped, i, "{");
    if (openIdx < 0) {
      break;
    }
    const closeIdx = findMatchingCssBrace(stripped, openIdx);
    const rawSelector = stripped.slice(i, openIdx);
    const safeSelector = sanitizeTopLevelCssSelector(rawSelector, scopeId);
    if (safeSelector) {
      const isKeyframes = safeSelector.toLowerCase().startsWith("@keyframes");
      const cleanBody = sanitizeCssBlockBody(stripped.slice(openIdx + 1, closeIdx), 0, isKeyframes);
      if (cleanBody) {
        out += `${safeSelector}{${cleanBody}}`;
      }
    }
    i = closeIdx < n ? closeIdx + 1 : n;
  }
  return out;
}

let domPurifyStyleHookRegistered = false;

function ensureDomPurifyStyleHook(): void {
  if (domPurifyStyleHookRegistered || typeof DOMPurify?.addHook !== "function") return;
  domPurifyStyleHookRegistered = true;
  DOMPurify.addHook("uponSanitizeAttribute", (node, data) => {
    if (data.attrName.toLowerCase() !== "style" || !data.attrValue) return;
    const isSvgNode =
      node.namespaceURI === "http://www.w3.org/2000/svg" &&
      node.localName.toLowerCase() !== "foreignobject";
    const cleaned = isSvgNode ? sanitizeSvgCss(data.attrValue) : sanitizeForeignObjectCss(data.attrValue);
    if (cleaned) {
      data.attrValue = cleaned;
    } else {
      data.keepAttr = false;
    }
  });
}

function isExternalNavigationHref(rawHref: string): boolean {
  const trimmed = rawHref.replace(/[\u0000-\u001F\u007F]+/g, "").trim();
  return /^(?:https?:)?[\/\\]{2}/i.test(trimmed) || trimmed.startsWith("\\");
}

function sanitizeForeignObjectElementAttrs(el: Element, isForeignObjectRoot: boolean): void {
  for (const attr of Array.from(el.attributes)) {
    const attrName = attr.name.toLowerCase();
    const attrVal = attr.value;

    if (attrName === "xmlns") {
      if (!isForeignObjectRoot || attrVal.trim() !== "http://www.w3.org/1999/xhtml") {
        el.removeAttribute(attr.name);
      }
      continue;
    }

    if (attrName === "class") {
      const safeTokens = attrVal
        .split(/\s+/)
        .filter((cls) => Boolean(cls) && FOREIGN_OBJECT_ALLOWED_CLASSES.has(cls));
      if (safeTokens.length > 0) {
        el.setAttribute(attr.name, safeTokens.join(" "));
      } else {
        el.removeAttribute(attr.name);
      }
      continue;
    }

    if (attrName === "style") {
      const cleanedCss = sanitizeForeignObjectCss(attrVal);
      if (cleanedCss) {
        el.setAttribute(attr.name, cleanedCss);
      } else {
        el.removeAttribute(attr.name);
      }
      continue;
    }

    // Strict allowlist: every other attribute (`id`, `name`, `href`, `src`, `popover`,
    // `tabindex`, `data-*`, `on*`, `aria-*`, etc.) is dropped unconditionally.
    el.removeAttribute(attr.name);
  }
}

function sanitizeForeignObjectSubtree(parent: Element, isForeignObjectRoot: boolean): void {
  for (const child of Array.from(parent.children)) {
    const tag = child.localName.toLowerCase();
    if (MERMAID_SVG_FORBIDDEN_TAGS.has(tag) || FOREIGN_OBJECT_DROP_SUBTREE_TAGS.has(tag)) {
      child.remove();
      continue;
    }
    if (!FOREIGN_OBJECT_ALLOWED_TAGS.has(tag)) {
      sanitizeForeignObjectSubtree(child, false);
      const frag = document.createDocumentFragment();
      while (child.firstChild) {
        frag.appendChild(child.firstChild);
      }
      child.replaceWith(frag);
      continue;
    }
    sanitizeForeignObjectElementAttrs(child, isForeignObjectRoot);
    sanitizeForeignObjectSubtree(child, false);
  }
}

function sanitizeSvgElementAttrs(el: Element): void {
  const tag = el.localName.toLowerCase();
  for (const attr of Array.from(el.attributes)) {
    const attrName = attr.name.toLowerCase();
    const attrVal = attr.value;

    if (attrName.startsWith("on") || ALWAYS_FORBIDDEN_ATTRS.has(attrName)) {
      el.removeAttribute(attr.name);
      continue;
    }

    if (attrName === "id" && (RESERVED_PORTAL_IDS.has(attrVal) || /^spec-/i.test(attrVal))) {
      el.removeAttribute(attr.name);
      continue;
    }

    if (attrName === "style") {
      const cleanedCss = sanitizeSvgCss(attrVal);
      if (cleanedCss) {
        el.setAttribute(attr.name, cleanedCss);
      } else {
        el.removeAttribute(attr.name);
      }
      continue;
    }

    if (attrName === "class") {
      const tokens = attrVal.split(/\s+/).filter(Boolean);
      const safeTokens = tokens.filter(
        (cls) => !/^md-/i.test(cls) && !RESERVED_PORTAL_CLASSES.has(cls)
      );
      if (safeTokens.length !== tokens.length) {
        if (safeTokens.length > 0) {
          el.setAttribute(attr.name, safeTokens.join(" "));
        } else {
          el.removeAttribute(attr.name);
        }
      }
      continue;
    }

    if (attrName === "href" || attrName === "xlink:href" || attrName.endsWith(":href")) {
      const trimmed = attrVal.trim();
      if (tag !== "a") {
        if (!LOCAL_FRAGMENT_REF_RE.test(trimmed)) {
          el.removeAttribute(attr.name);
        }
        continue;
      }
      if (isUnsafeMermaidUrl(trimmed)) {
        el.removeAttribute(attr.name);
      } else if (isExternalNavigationHref(trimmed)) {
        el.setAttribute("rel", "noopener noreferrer");
        el.setAttribute("target", "_blank");
      }
      continue;
    }

    if (SVG_URL_PRESENTATION_ATTRS.has(attrName)) {
      const decoded = decodeCssEscapes(attrVal);
      if (
        hasUnsafeCssFunctionOrScheme(decoded) ||
        (/url\s*\(/i.test(decoded) && !hasOnlySafeLocalUrlRefs(decoded))
      ) {
        el.removeAttribute(attr.name);
      }
    }
  }
}

function sanitizeSvgSubtree(parent: Element, scopeId?: string): void {
  for (const el of Array.from(parent.children)) {
    const tag = el.localName.toLowerCase();
    if (MERMAID_SVG_FORBIDDEN_TAGS.has(tag)) {
      el.remove();
      continue;
    }
    if (tag === "style") {
      el.textContent = sanitizeSvgStyleSheet(el.textContent || "", scopeId);
      for (const attr of Array.from(el.attributes)) {
        if (attr.name.toLowerCase() !== "type" || attr.value.trim().toLowerCase() !== "text/css") {
          el.removeAttribute(attr.name);
        }
      }
      continue;
    }
    sanitizeSvgElementAttrs(el);
    if (tag === "foreignobject") {
      sanitizeForeignObjectSubtree(el, true);
      continue;
    }
    sanitizeSvgSubtree(el, scopeId);
  }
}

/**
 * Deterministic post-sanitizer for rendered Mermaid SVGs and `<foreignObject>` HTML subtrees.
 * Enforces Option A strict allowlists inside `<foreignObject>` (tiny phrasing/layout HTML tag
 * allowlist, `{xmlns, class, style}` attribute allowlist, Mermaid-only label class allowlist,
 * and bounded literal CSS property/value allowlist) plus strict allowlist-based `#scopeId`-scoped
 * SVG `<style>` sanitization while preserving benign Mermaid layout, `<br/>` breaks, and C4 SVG metadata.
 */
function sanitizeMermaidSvg(rawSvg: string, scopeId?: string): string {
  if (!rawSvg || typeof document === "undefined") {
    return "";
  }
  const tpl = document.createElement("template");
  tpl.innerHTML = rawSvg;
  const svgEl = Array.from(tpl.content.children).find(
    (el) => el.localName.toLowerCase() === "svg"
  );
  if (!svgEl) {
    return "";
  }

  sanitizeSvgElementAttrs(svgEl);
  const effScopeId = scopeId || svgEl.getAttribute("id") || undefined;
  sanitizeSvgSubtree(svgEl, effScopeId);

  const wrap = document.createElement("div");
  wrap.appendChild(svgEl);
  return wrap.innerHTML;
}

export function buildMermaidConfig(dark: boolean): MermaidConfig {
  return {
    startOnLoad: false,
    // Mermaid 12 defaults to the ELK layout engine, which the air-gapped bundle does not ship (size budget,
    // see vite.config.ts). dagre is what the C4 click handlers and the portal's diagrams are designed around.
    layout: "dagre",
    theme: dark ? "dark" : "default",
    securityLevel: "strict",
    htmlLabels: true,
    dompurifyConfig: {
      FORBID_TAGS: [...MERMAID_FORBIDDEN_DOMPURIFY_TAGS],
      FORBID_ATTR: [...MERMAID_FORBIDDEN_LABEL_ATTRS],
      ALLOW_DATA_ATTR: false,
      SANITIZE_DOM: true,
    },
    fontFamily: "Geist, Inter, system-ui, sans-serif",
    themeVariables: dark
      ? {
          darkMode: true,
          background: "transparent",
          mainBkg: "#22272f",
          nodeBorder: "#4b89f0",
          lineColor: "#7cb3ff",
          textColor: "#e6edf3",
        }
      : {
          darkMode: false,
          background: "transparent",
          mainBkg: "#ffffff",
          nodeBorder: "#1d5fd1",
          lineColor: "#1d5fd1",
          textColor: "#1f2328",
        },
  };
}

/** Load Mermaid and (re)initialize it for the requested color scheme. */
export function getConfiguredMermaid(dark: boolean): Promise<MermaidApi> {
  return enqueueMermaidRender(async () => {
    ensureDomPurifyStyleHook();
    const mermaid = await loadMermaid();
    mermaid.initialize(buildMermaidConfig(dark));
    lastInitializedDark = dark;
    return mermaid;
  });
}

/**
 * Serialize Mermaid v12 SVG rendering through a single module-level queue shared by
 * ArchitectureView C4 diagrams, standalone MermaidDiagram views, and embedded Markdown diagrams.
 *
 * Enforces `sanitizeMermaidCode()`, `securityLevel: "strict"`, hardened `dompurifyConfig`,
 * deterministic SVG post-sanitization (`sanitizeMermaidSvg()`), empty-input rejection,
 * theme-change-aware initialization, collision-safe monotonic SVG IDs, and orphan `#d<id>`
 * temporary DOM node cleanup on failure.
 */
export function renderMermaidSvg(
  id: string,
  rawCode: string,
  dark: boolean,
): Promise<{ svg: string }> {
  const safeCode = sanitizeMermaidCode(rawCode);
  if (!safeCode) {
    return Promise.reject(new Error("Empty Mermaid diagram source."));
  }

  return enqueueMermaidRender(async () => {
    ensureDomPurifyStyleHook();
    const mermaid = await loadMermaid();
    if (lastInitializedDark !== dark) {
      mermaid.initialize(buildMermaidConfig(dark));
      lastInitializedDark = dark;
    }
    svgIdSequence += 1;
    const uniqueId = `eidos-mermaid-${sanitizeSvgIdPrefix(id)}-${svgIdSequence}`;
    try {
      const result = await mermaid.render(uniqueId, safeCode);
      if (typeof document !== "undefined") {
        document.getElementById(`d${uniqueId}`)?.remove();
      }
      return { svg: sanitizeMermaidSvg(result.svg, uniqueId) };
    } catch (err) {
      cleanupOrphanMermaidErrorNodes(uniqueId);
      throw err;
    }
  });
}
