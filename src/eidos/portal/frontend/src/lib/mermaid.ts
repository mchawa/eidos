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

const FOREIGN_OBJECT_FORBIDDEN_TAGS = new Set<string>(["style", "svg", "math", "foreignobject"]);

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

const FORBIDDEN_CSS_PROPS = new Set<string>([
  "z-index",
  "behavior",
  "-moz-binding",
  "inset",
  "inset-block",
  "inset-inline",
  "inset-block-start",
  "inset-block-end",
  "inset-inline-start",
  "inset-inline-end",
]);

const SVG_URL_PRESENTATION_ATTRS = new Set<string>([
  "fill",
  "stroke",
  "filter",
  "clip-path",
  "mask",
  "marker-start",
  "marker-mid",
  "marker-end",
  "cursor",
]);

const LOCAL_FRAGMENT_REF_RE = /^#[A-Za-z0-9_.:-]+$/;
const SAFE_CSS_PROP_RE = /^(?:--|-?[a-z])[a-z0-9-]*$/;

function decodeCssEscapes(raw: string): string {
  return raw
    .replace(/\/\*[\s\S]*?(?:\*\/|$)/g, "")
    .replace(/\\([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?/g, (_, hex: string) => {
      const cp = Number.parseInt(hex, 16);
      return Number.isFinite(cp) && cp > 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : "";
    })
    .replace(/\\([^\r\n\f])/g, "$1");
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

function sanitizeInlineCss(rawStyle: string, options: { allowLocalUrl: boolean }): string {
  const withoutComments = rawStyle.replace(/\/\*[\s\S]*?(?:\*\/|$)/g, "");
  const kept: string[] = [];
  for (const decl of splitCssDeclarations(withoutComments)) {
    const colonIdx = decl.indexOf(":");
    if (colonIdx <= 0) continue;
    const rawProp = decl.slice(0, colonIdx).trim();
    const rawVal = decl.slice(colonIdx + 1).trim();
    if (!rawProp || !rawVal) continue;

    const prop = decodeCssEscapes(rawProp).replace(/[\u0000-\u001F\u007F]+/g, "").trim().toLowerCase();
    if (!SAFE_CSS_PROP_RE.test(prop)) continue;
    if (FORBIDDEN_CSS_PROPS.has(prop)) continue;
    if (!options.allowLocalUrl && prop.startsWith("--")) continue;

    const decodedVal = decodeCssEscapes(rawVal).replace(/[\u0000-\u001F\u007F]+/g, " ").trim();
    const compactVal = decodedVal.replace(/\s+/g, "").toLowerCase();
    if (
      /@import\b/i.test(decodedVal) ||
      /expression\s*\(/i.test(decodedVal) ||
      compactVal.includes("expression(") ||
      /(?:-webkit-)?image-set\s*\(/i.test(decodedVal) ||
      compactVal.includes("image-set(") ||
      /(?:^|[^a-z0-9_-])image\s*\(/i.test(decodedVal) ||
      /(?:^|[^a-z0-9_-])image\(/.test(compactVal) ||
      /\bsrc\s*\(/i.test(decodedVal) ||
      /(?:^|[^a-z0-9_-])src\(/.test(compactVal) ||
      /(?:javascript|vbscript|data)\s*:/i.test(decodedVal) ||
      /(?:javascript|vbscript|data):/i.test(compactVal)
    ) {
      continue;
    }
    if (prop === "position") {
      const normPos = decodedVal.replace(/!important/gi, "").trim().toLowerCase();
      if (
        /\b(?:fixed|sticky|absolute)\b/i.test(normPos) ||
        /\bvar\s*\(/i.test(normPos) ||
        compactVal.includes("var(")
      ) {
        continue;
      }
    }
    if (/url\s*\(/i.test(decodedVal) || compactVal.includes("url(")) {
      if (!options.allowLocalUrl || !hasOnlySafeLocalUrlRefs(decodedVal)) continue;
    }
    kept.push(`${prop}: ${rawVal}`);
  }
  return kept.join("; ");
}

function stripCssImportAtRules(cssText: string): string {
  let out = "";
  let i = 0;
  const n = cssText.length;
  while (i < n) {
    if (cssText[i] === "@") {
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
      if (head.startsWith("@import")) {
        i = end < n && cssText[end] === ";" ? end + 1 : end;
        continue;
      }
    }
    out += cssText[i];
    i += 1;
  }
  return out;
}

function sanitizeSvgStyleSheet(cssText: string): string {
  const stripped = stripCssImportAtRules(cssText.replace(/\/\*[\s\S]*?(?:\*\/|$)/g, ""));
  let out = "";
  let i = 0;
  const n = stripped.length;
  while (i < n) {
    const ch = stripped[i];
    if (ch !== "{") {
      out += ch;
      i += 1;
      continue;
    }
    // Find matching closing brace; only sanitize leaf declaration blocks (no nested `{`).
    let j = i + 1;
    let quote = "";
    let hasNestedOpen = false;
    while (j < n) {
      const c = stripped[j];
      if (quote) {
        if (c === "\\" && j + 1 < n) {
          j += 2;
          continue;
        }
        if (c === quote) quote = "";
      } else if (c === '"' || c === "'") {
        quote = c;
      } else if (c === "{") {
        hasNestedOpen = true;
        break;
      } else if (c === "}") {
        break;
      }
      j += 1;
    }
    if (hasNestedOpen || j >= n) {
      out += ch;
      i += 1;
      continue;
    }
    const cleanBody = sanitizeInlineCss(stripped.slice(i + 1, j), { allowLocalUrl: true });
    out += `{${cleanBody}}`;
    i = j + 1;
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
    const cleaned = sanitizeInlineCss(data.attrValue, { allowLocalUrl: isSvgNode });
    if (cleaned) {
      data.attrValue = cleaned;
    } else {
      data.keepAttr = false;
    }
  });
}

function isInsideForeignObject(el: Element, svgRoot: Element): boolean {
  let cur = el.parentElement;
  while (cur && cur !== svgRoot) {
    if (cur.localName.toLowerCase() === "foreignobject") {
      return true;
    }
    cur = cur.parentElement;
  }
  return false;
}

function isExternalNavigationHref(rawHref: string): boolean {
  const trimmed = rawHref.replace(/[\u0000-\u001F\u007F]+/g, "").trim();
  return /^(?:https?:)?[\/\\]{2}/i.test(trimmed) || trimmed.startsWith("\\");
}

function sanitizeElementAttrs(el: Element, inForeignObject: boolean): void {
  const tag = el.localName.toLowerCase();
  for (const attr of Array.from(el.attributes)) {
    const attrName = attr.name.toLowerCase();
    const attrVal = attr.value;

    if (attrName.startsWith("on") || ALWAYS_FORBIDDEN_ATTRS.has(attrName)) {
      el.removeAttribute(attr.name);
      continue;
    }

    if (inForeignObject) {
      if (
        attrName === "id" ||
        attrName === "name" ||
        attrName.startsWith("data-") ||
        attrName === "xlink:href" ||
        attrName.endsWith(":href")
      ) {
        el.removeAttribute(attr.name);
        continue;
      }
    } else if (attrName === "id" && (RESERVED_PORTAL_IDS.has(attrVal) || /^spec-/i.test(attrVal))) {
      el.removeAttribute(attr.name);
      continue;
    }

    if (attrName === "style") {
      const cleanedCss = sanitizeInlineCss(attrVal, { allowLocalUrl: !inForeignObject });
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
      if (/url\s*\(/i.test(decoded) && !hasOnlySafeLocalUrlRefs(decoded)) {
        el.removeAttribute(attr.name);
      }
    }
  }
}

/**
 * Deterministic post-sanitizer for rendered Mermaid SVGs and `<foreignObject>` HTML subtrees.
 * Strips forbidden interactive/media/active elements, dangerous CSS declarations, external
 * subresource URLs, dangerous URI schemes, reserved portal hooks (`data-spec-ref`, `md-*`),
 * and clobbering `id`/`name` attributes inside `<foreignObject>` while preserving benign
 * Mermaid layout and C4 SVG metadata.
 */
function sanitizeMermaidSvg(rawSvg: string): string {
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

  sanitizeElementAttrs(svgEl, false);

  for (const el of Array.from(svgEl.querySelectorAll("*"))) {
    if (!svgEl.contains(el)) continue;
    const tag = el.localName.toLowerCase();
    const inForeignObject = isInsideForeignObject(el, svgEl);

    if (MERMAID_SVG_FORBIDDEN_TAGS.has(tag)) {
      el.remove();
      continue;
    }
    if (inForeignObject && FOREIGN_OBJECT_FORBIDDEN_TAGS.has(tag)) {
      el.remove();
      continue;
    }
    if (!inForeignObject && tag === "style") {
      el.textContent = sanitizeSvgStyleSheet(el.textContent || "");
      for (const attr of Array.from(el.attributes)) {
        if (attr.name.toLowerCase() !== "type" || attr.value.trim().toLowerCase() !== "text/css") {
          el.removeAttribute(attr.name);
        }
      }
      continue;
    }
    sanitizeElementAttrs(el, inForeignObject);
  }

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
      return { svg: sanitizeMermaidSvg(result.svg) };
    } catch (err) {
      cleanupOrphanMermaidErrorNodes(uniqueId);
      throw err;
    }
  });
}
