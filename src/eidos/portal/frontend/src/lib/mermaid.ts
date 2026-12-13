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

function decodeMermaidEntities(raw: string): string {
  let cur = raw;
  for (let pass = 0; pass < 5; pass++) {
    const afterHtml = cur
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

export function buildMermaidConfig(dark: boolean): MermaidConfig {
  return {
    startOnLoad: false,
    // Mermaid 12 defaults to the ELK layout engine, which the air-gapped bundle does not ship (size budget,
    // see vite.config.ts). dagre is what the C4 click handlers and the portal's diagrams are designed around.
    layout: "dagre",
    theme: dark ? "dark" : "default",
    securityLevel: "strict",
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
    const mermaid = await loadMermaid();
    mermaid.initialize(buildMermaidConfig(dark));
    lastInitializedDark = dark;
    return mermaid;
  });
}

/**
 * Serialize Mermaid v12 SVG rendering through a single module-level queue shared by
 * ArchitectureView C4 diagrams, standalone MermaidDiagram views, and embedded AsciiDoc diagrams.
 *
 * Enforces `sanitizeMermaidCode()`, `securityLevel: "strict"`, empty-input rejection,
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
      return { svg: result.svg };
    } catch (err) {
      cleanupOrphanMermaidErrorNodes(uniqueId);
      throw err;
    }
  });
}
