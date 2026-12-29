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

const LABEL_QUOTE_PREFIX_RE = /^[\s\[(/\\>|`]*$/;
const SEQ_MSG_PREFIX_RE = /(?:<<?--?>>?|--?>>?|--?[x)]|->)\s*[^:|\n]*:/;
const STYLE_STMT_HEAD_RE = /^\s*(?:style|classDef|linkStyle)\b/i;
const NEXT_DIRECTIVE_RE = /^\s*(?:click|links?|callback)\b/i;

function splitMermaidStatements(line: string): string[] {
  const parts: string[] = [];
  let cur = "";
  let inQuote: "" | '"' | "'" = "";
  const bracketStack: string[] = [];
  const bracketPosStack: number[] = [];
  let inPipe = false;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (inQuote === "'") {
      cur += ch;
      if (ch === "'") {
        inQuote = "";
      }
      continue;
    }
    if (inQuote === '"') {
      if (ch === ";") {
        const after = line.slice(i + 1);
        if (
          NEXT_DIRECTIVE_RE.test(after) &&
          !NEXT_DIRECTIVE_RE.test(cur) &&
          ((bracketStack.length === 0 && !inPipe) ||
            !hasClosingDelimiterAhead(after, bracketStack, inPipe))
        ) {
          parts.push(cur);
          cur = "";
          inQuote = "";
          bracketStack.length = 0;
          bracketPosStack.length = 0;
          inPipe = false;
          continue;
        }
      }
      cur += ch;
      if (ch === '"') {
        inQuote = "";
      }
      continue;
    }
    if (ch === "'") {
      const prevCh = i > 0 ? line[i - 1] : "";
      const nextSq = line.indexOf("'", i + 1);
      const nextSemi = line.indexOf(";", i + 1);
      if (
        !/[\p{L}\p{N}]/u.test(prevCh) &&
        nextSq !== -1 &&
        (nextSemi === -1 || nextSq < nextSemi)
      ) {
        inQuote = "'";
      }
      cur += ch;
    } else if (ch === '"') {
      const hasCloseDq = line.indexOf('"', i + 1) !== -1;
      const isStyleStmt = STYLE_STMT_HEAD_RE.test(cur);
      const isSeqMsg = SEQ_MSG_PREFIX_RE.test(cur);
      const topBracket =
        bracketStack.length > 0 ? bracketStack[bracketStack.length - 1] : "";
      const inUnquotedLabel =
        (topBracket === "[" || topBracket === "(") &&
        bracketPosStack.length > 0 &&
        !LABEL_QUOTE_PREFIX_RE.test(cur.slice(bracketPosStack[bracketPosStack.length - 1]));
      if (hasCloseDq && !isStyleStmt && !isSeqMsg && !inUnquotedLabel) {
        inQuote = '"';
      }
      cur += ch;
    } else if (ch === "[" || ch === "(" || ch === "{") {
      bracketStack.push(ch);
      cur += ch;
      bracketPosStack.push(cur.length);
    } else if (ch === "]" || ch === ")" || ch === "}") {
      if (bracketStack.length > 0) {
        bracketStack.pop();
        bracketPosStack.pop();
      }
      cur += ch;
    } else if (ch === "|") {
      inPipe = !inPipe;
      cur += ch;
    } else if (ch === ";") {
      const after = line.slice(i + 1);
      const nextIsDirective = NEXT_DIRECTIVE_RE.test(after);
      const isHtmlEntity = /&(?:[A-Za-z][A-Za-z0-9]*|#[0-9]+|#x[0-9a-fA-F]+)$/.test(cur);
      const isMermaidNumEntity =
        /#[0-9]+$/.test(cur) &&
        !STYLE_STMT_HEAD_RE.test(cur) &&
        !/(?:fill|stroke|color|background)\s*:\s*#[0-9]+$/i.test(cur);
      let keepEntity = false;
      if (isHtmlEntity || isMermaidNumEntity) {
        if (!nextIsDirective) {
          keepEntity = true;
        } else if (
          (bracketStack.length > 0 || inPipe) &&
          hasClosingDelimiterAhead(after, bracketStack, inPipe)
        ) {
          keepEntity = true;
        }
      }
      if (keepEntity) {
        cur += ch;
      } else {
        parts.push(cur);
        cur = "";
        bracketStack.length = 0;
        bracketPosStack.length = 0;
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

const MERMAID_SHAPE_YAML_QUOTE_PRECEDERS = new Set([
  "",
  " ",
  "\t",
  "\r",
  "\n",
  ":",
  ",",
  "{",
  "[",
  "?",
  "-",
]);
const MERMAID_SHAPE_IMG_KEY_RE = /(?:^|[\s,{;?])['"]?img['"]?\s*(?::|\n|\r|$)/i;
const MERMAID_SHAPE_IMG_TYPE_RE = /(?:^|[\s,{;?])['"]?shape['"]?\s*:\s*['"]?image/i;
const MERMAID_SHAPE_YAML_EXPLICIT_KEY_RE = /(?:^|[\n,{[])\s*\?(?:\s|$)/;
const MERMAID_SHAPE_YAML_INDIRECTION_RE =
  /(?:^|[\s,{:[?-])(?:[&*][^\s,{}[\]]|!(?:\s|[^\s,{}[\]])|<<\s*:)|:\s*[|>]|(?:^|\n)%/;

const MERMAID_SHAPE_SAFE_ESCAPES: Record<string, string> = {
  '"': '"',
  "\\": "\\",
  "/": "/",
  n: "\n",
  t: "\t",
  r: "\r",
  " ": " ",
};

function scanMermaidShapeYaml(inner: string): {
  unsafe: boolean;
  structural: string;
  normalized: string;
} {
  if (inner.includes("\u2028") || inner.includes("\u2029")) {
    return { unsafe: true, structural: "", normalized: "" };
  }
  let structural = "";
  let normalized = "";
  let i = 0;
  const n = inner.length;
  while (i < n) {
    const ch = inner[i];
    const prev = i > 0 ? inner[i - 1] : "";
    if (ch === "#" && (i === 0 || /\s/.test(prev))) {
      while (i < n && inner[i] !== "\n") {
        i += 1;
      }
      if (i < n) {
        structural += "\n";
        normalized += "\n";
        i += 1;
      } else {
        structural += " ";
        normalized += " ";
      }
      continue;
    }
    if (ch === '"' && MERMAID_SHAPE_YAML_QUOTE_PRECEDERS.has(prev)) {
      let j = i + 1;
      let decoded = "";
      let closed = false;
      while (j < n) {
        const c = inner[j];
        if (c === "\\") {
          if (j + 1 >= n) {
            return { unsafe: true, structural: "", normalized: "" };
          }
          const nxt = inner[j + 1];
          const mapped = MERMAID_SHAPE_SAFE_ESCAPES[nxt];
          if (mapped === undefined) {
            // Fail closed on \u, \U, \x, \0, line-continuation, or any non-trivial YAML escape.
            return { unsafe: true, structural: "", normalized: "" };
          }
          decoded += mapped;
          j += 2;
          continue;
        }
        if (c === '"') {
          closed = true;
          j += 1;
          break;
        }
        decoded += c;
        j += 1;
      }
      if (!closed) {
        return { unsafe: true, structural: "", normalized: "" };
      }
      const trimmedLower = decoded.trim().toLowerCase();
      if (trimmedLower === "img") {
        let k = j;
        while (k < n) {
          if (inner[k] === " " || inner[k] === "\t" || inner[k] === "\r") {
            k += 1;
          } else if (inner[k] === "#") {
            while (k < n && inner[k] !== "\n") k += 1;
          } else {
            break;
          }
        }
        if (k >= n || inner[k] === ":" || inner[k] === "\n") {
          return { unsafe: true, structural: "", normalized: "" };
        }
      }
      structural += " ";
      normalized += `"${decoded.replace(/"/g, " ")}"`;
      i = j;
      continue;
    }
    if (ch === "'" && MERMAID_SHAPE_YAML_QUOTE_PRECEDERS.has(prev)) {
      let j = i + 1;
      let decoded = "";
      let closed = false;
      while (j < n) {
        const c = inner[j];
        if (c === "'") {
          if (j + 1 < n && inner[j + 1] === "'") {
            decoded += "'";
            j += 2;
            continue;
          }
          closed = true;
          j += 1;
          break;
        }
        decoded += c;
        j += 1;
      }
      if (!closed) {
        return { unsafe: true, structural: "", normalized: "" };
      }
      const trimmedLower = decoded.trim().toLowerCase();
      if (trimmedLower === "img") {
        let k = j;
        while (k < n) {
          if (inner[k] === " " || inner[k] === "\t" || inner[k] === "\r") {
            k += 1;
          } else if (inner[k] === "#") {
            while (k < n && inner[k] !== "\n") k += 1;
          } else {
            break;
          }
        }
        if (k >= n || inner[k] === ":" || inner[k] === "\n") {
          return { unsafe: true, structural: "", normalized: "" };
        }
      }
      structural += " ";
      normalized += `"${decoded.replace(/"/g, " ")}"`;
      i = j;
      continue;
    }
    structural += ch;
    normalized += ch;
    i += 1;
  }
  return { unsafe: false, structural, normalized };
}

function isUnsafeMermaidShapeData(inner: string): boolean {
  if (MERMAID_SHAPE_IMG_KEY_RE.test(inner) || MERMAID_SHAPE_IMG_TYPE_RE.test(inner)) {
    return true;
  }
  const scanned = scanMermaidShapeYaml(inner);
  if (scanned.unsafe) {
    return true;
  }
  return (
    MERMAID_SHAPE_IMG_KEY_RE.test(scanned.normalized) ||
    MERMAID_SHAPE_IMG_TYPE_RE.test(scanned.normalized) ||
    MERMAID_SHAPE_YAML_EXPLICIT_KEY_RE.test(scanned.structural) ||
    MERMAID_SHAPE_YAML_INDIRECTION_RE.test(scanned.structural)
  );
}

function stripUnsafeMermaidImageShapes(code: string): string {
  if (!code.includes("@{")) {
    return code;
  }
  let out = "";
  let i = 0;
  const n = code.length;
  while (i < n) {
    if (code[i] === "@" && i + 1 < n && code[i + 1] === "{") {
      let j = i + 2;
      let inDoubleQuote = false;
      let inSingleQuote = false;
      let braceDepth = 1;
      let firstUnquotedClose = -1;
      while (j < n && braceDepth > 0) {
        const ch = code[j];
        const prev = j === i + 2 ? "" : code[j - 1];
        if (inDoubleQuote) {
          if (ch === "\\" && j + 1 < n) {
            j += 2;
            continue;
          }
          if (ch === '"') inDoubleQuote = false;
        } else if (inSingleQuote) {
          if (ch === "'") {
            if (j + 1 < n && code[j + 1] === "'") {
              j += 2;
              continue;
            }
            inSingleQuote = false;
          }
        } else if (ch === "#" && (j === i + 2 || /\s/.test(prev))) {
          while (j < n && code[j] !== "\n") {
            if (code[j] === "}" && firstUnquotedClose < 0) {
              firstUnquotedClose = j;
            }
            j += 1;
          }
          continue;
        } else if (ch === '"' && MERMAID_SHAPE_YAML_QUOTE_PRECEDERS.has(prev)) {
          inDoubleQuote = true;
        } else if (ch === "'" && MERMAID_SHAPE_YAML_QUOTE_PRECEDERS.has(prev)) {
          inSingleQuote = true;
        } else if (ch === "{") {
          braceDepth += 1;
        } else if (ch === "}") {
          if (firstUnquotedClose < 0) firstUnquotedClose = j;
          braceDepth -= 1;
        }
        j += 1;
      }
      let mj = i + 2;
      let inMermaidDq = false;
      let mermaidClosed = false;
      while (mj < n) {
        const mc = code[mj];
        if (mc === '"') {
          inMermaidDq = !inMermaidDq;
        } else if (mc === "}" && !inMermaidDq) {
          mj += 1;
          mermaidClosed = true;
          break;
        }
        mj += 1;
      }
      const yamlEnd =
        braceDepth === 0 ? j : firstUnquotedClose >= 0 ? firstUnquotedClose + 1 : n;
      const mermaidEnd = mj;
      const yamlInner =
        yamlEnd > i + 2 && code[yamlEnd - 1] === "}"
          ? code.slice(i + 2, yamlEnd - 1)
          : code.slice(i + 2, yamlEnd);
      const mermaidInner =
        mermaidEnd > i + 2 && code[mermaidEnd - 1] === "}"
          ? code.slice(i + 2, mermaidEnd - 1)
          : code.slice(i + 2, mermaidEnd);
      const unsafeYaml = isUnsafeMermaidShapeData(yamlInner);
      const unsafeMermaid =
        mermaidInner !== yamlInner && isUnsafeMermaidShapeData(mermaidInner);
      if (unsafeYaml || unsafeMermaid) {
        i = mermaidClosed || !unsafeYaml ? Math.max(yamlEnd, mermaidEnd) : yamlEnd;
        continue;
      }
      out += code.slice(i, yamlEnd);
      i = yamlEnd;
      continue;
    }
    out += code[i];
    i += 1;
  }
  return out;
}

export function sanitizeMermaidCode(rawCode: string): string {
  // Normalize CR / CRLF line endings first so bare `\r` cannot bypass frontmatter, directive, or click checks.
  // Iteratively strip leading whitespace/BOM, Mermaid v12 YAML frontmatter, `%%}%%...` comment lines that
  // Mermaid's detectDirective deletes before matching `%%{...}%%` (blocking `%%%}%%\n%{init:...}%%` reassembly),
  // closed/unclosed `%%{...` directives, Mermaid v12 `@{ ... img ... }` image shapes, and unsafe click statements.
  let cleaned = (rawCode || "").replace(/\r\n?/g, "\n");
  while (true) {
    const withoutDirectives = stripUnsafeMermaidImageShapes(
      cleaned
        .replace(/^[\s\uFEFF]+/, "")
        .replace(/^---[^\S\n]*\n(?:[\s\S]*?\n)?[^\S\n]*---[^\S\n]*(?:\n|$)/, "")
        .replace(/%%\}%%[^\n]*(?:\n|$)/g, "")
        .replace(/%%\{[\s\S]*?(?:\}%%|$)/g, ""),
    );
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
  "math",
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
  "animation-name",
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

type CssTokenKind =
  | "ws"
  | "string"
  | "bad-string"
  | "escape"
  | "at"
  | "lbrace"
  | "rbrace"
  | "lparen"
  | "rparen"
  | "lbracket"
  | "rbracket"
  | "semi"
  | "colon"
  | "comma"
  | "word"
  | "delim";

interface CssToken {
  kind: CssTokenKind;
  value: string;
}

const CSS_SINGLE_CHAR_TOKENS: Readonly<Record<string, CssTokenKind>> = {
  "{": "lbrace",
  "}": "rbrace",
  "(": "lparen",
  ")": "rparen",
  "[": "lbracket",
  "]": "rbracket",
  ";": "semi",
  ":": "colon",
  ",": "comma",
};

function isCssWordChar(ch: string): boolean {
  const code = ch.charCodeAt(0);
  return (
    (code >= 0x30 && code <= 0x39) ||
    (code >= 0x41 && code <= 0x5a) ||
    (code >= 0x61 && code <= 0x7a) ||
    ch === "_" ||
    ch === "-" ||
    code >= 0x80
  );
}

/**
 * Explicit single-pass character/token CSS tokenizer.
 * Strips CSS comments directly during lexing so comment reassembly across nested
 * comment boundaries is structurally impossible, and preserves exact
 * token boundaries for strings, escapes, at-keywords, brackets, parens, and combinators.
 */
function tokenizeCss(cssText: string): CssToken[] {
  const tokens: CssToken[] = [];
  const n = cssText.length;
  let i = 0;
  const pushWs = (): void => {
    if (tokens.length === 0 || tokens[tokens.length - 1].kind !== "ws") {
      tokens.push({ kind: "ws", value: " " });
    }
  };
  while (i < n) {
    const ch = cssText[i];
    const code = ch.charCodeAt(0);
    if (ch === "/" && i + 1 < n && cssText[i + 1] === "*") {
      i += 2;
      while (i < n && !(cssText[i] === "*" && i + 1 < n && cssText[i + 1] === "/")) {
        i += 1;
      }
      if (i + 1 < n) i += 2;
      continue;
    }
    if (ch === " " || ch === "\t" || ch === "\n" || ch === "\r" || ch === "\f") {
      i += 1;
      while (i < n && " \t\n\r\f".includes(cssText[i])) i += 1;
      pushWs();
      continue;
    }
    if (code < 0x20 || code === 0x7f) {
      i += 1;
      pushWs();
      continue;
    }
    if (ch === "\\") {
      const start = i;
      i += 1;
      if (i < n) i += 1;
      tokens.push({ kind: "escape", value: cssText.slice(start, i) });
      continue;
    }
    if (ch === '"' || ch === "'") {
      const quote = ch;
      const start = i;
      i += 1;
      let closed = false;
      let hasEscape = false;
      while (i < n) {
        const sc = cssText[i];
        if (sc === "\\" && i + 1 < n) {
          hasEscape = true;
          i += 2;
          continue;
        }
        if (sc === "\n" || sc === "\r" || sc === "\f") break;
        if (sc === quote) {
          i += 1;
          closed = true;
          break;
        }
        i += 1;
      }
      tokens.push(
        closed && !hasEscape
          ? { kind: "string", value: cssText.slice(start, i) }
          : { kind: "bad-string", value: "" },
      );
      continue;
    }
    if (ch === "@" && i + 1 < n && isCssWordChar(cssText[i + 1])) {
      const start = i;
      i += 1;
      while (i < n && isCssWordChar(cssText[i])) i += 1;
      tokens.push({ kind: "at", value: cssText.slice(start, i) });
      continue;
    }
    const singleKind = CSS_SINGLE_CHAR_TOKENS[ch];
    if (singleKind) {
      tokens.push({ kind: singleKind, value: ch });
      i += 1;
      continue;
    }
    if (isCssWordChar(ch)) {
      const start = i;
      i += 1;
      while (i < n && isCssWordChar(cssText[i])) i += 1;
      tokens.push({ kind: "word", value: cssText.slice(start, i) });
      continue;
    }
    tokens.push({ kind: "delim", value: ch });
    i += 1;
  }
  return tokens;
}

function trimCssTokens(tokens: CssToken[]): CssToken[] {
  let start = 0;
  let end = tokens.length;
  while (start < end && tokens[start].kind === "ws") start += 1;
  while (end > start && tokens[end - 1].kind === "ws") end -= 1;
  return tokens.slice(start, end);
}

function serializeCssTokens(tokens: CssToken[]): string {
  const trimmed = trimCssTokens(tokens);
  let out = "";
  let prev: CssToken | null = null;
  for (const tok of trimmed) {
    if (prev) {
      const needsGap =
        (prev.kind === "word" && tok.kind === "word") ||
        (prev.kind === "at" && (tok.kind === "word" || tok.kind === "at")) ||
        (prev.kind === "delim" &&
          tok.kind === "delim" &&
          ((prev.value === "/" && tok.value === "*") ||
            (prev.value === "*" && tok.value === "/")));
      if (needsGap) out += " ";
    }
    out += tok.value;
    prev = tok;
  }
  return out;
}

function splitCssTokenList(
  tokens: CssToken[],
  splitKind: "semi" | "comma",
): { items: CssToken[][]; balanced: boolean } {
  const items: CssToken[][] = [];
  let cur: CssToken[] = [];
  let parenDepth = 0;
  let bracketDepth = 0;
  let balanced = true;
  for (const tok of tokens) {
    if (tok.kind === "lparen") {
      parenDepth += 1;
      cur.push(tok);
    } else if (tok.kind === "rparen") {
      if (parenDepth === 0) balanced = false;
      else parenDepth -= 1;
      cur.push(tok);
    } else if (tok.kind === "lbracket") {
      bracketDepth += 1;
      cur.push(tok);
    } else if (tok.kind === "rbracket") {
      if (bracketDepth === 0) balanced = false;
      else bracketDepth -= 1;
      cur.push(tok);
    } else if (tok.kind === splitKind && parenDepth === 0 && bracketDepth === 0) {
      items.push(cur);
      cur = [];
    } else {
      cur.push(tok);
    }
  }
  if (parenDepth !== 0 || bracketDepth !== 0) {
    balanced = false;
  }
  if (cur.length > 0) {
    items.push(cur);
  }
  return { items, balanced };
}

function stripCssCommentsSinglePass(raw: string): string {
  let out = "";
  let i = 0;
  const n = raw.length;
  while (i < n) {
    if (raw[i] === "/" && i + 1 < n && raw[i + 1] === "*") {
      i += 2;
      while (i < n && !(raw[i] === "*" && i + 1 < n && raw[i + 1] === "/")) i += 1;
      if (i + 1 < n) i += 2;
      continue;
    }
    out += raw[i];
    i += 1;
  }
  return out;
}

function decodeCssEscapes(raw: string): string {
  let cur = stripCssCommentsSinglePass(raw);
  for (let pass = 0; pass < 4; pass += 1) {
    const next = stripCssCommentsSinglePass(cur)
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

function findTopLevelColon(tokens: CssToken[]): number {
  let parenDepth = 0;
  let bracketDepth = 0;
  for (let i = 0; i < tokens.length; i += 1) {
    const kind = tokens[i].kind;
    if (kind === "lparen") parenDepth += 1;
    else if (kind === "rparen" && parenDepth > 0) parenDepth -= 1;
    else if (kind === "lbracket") bracketDepth += 1;
    else if (kind === "rbracket" && bracketDepth > 0) bracketDepth -= 1;
    else if (kind === "colon" && parenDepth === 0 && bracketDepth === 0) return i;
  }
  return -1;
}

function hasUnsafeDeclToken(tokens: CssToken[]): boolean {
  let parenDepth = 0;
  let bracketDepth = 0;
  for (const tok of tokens) {
    if (
      tok.kind === "escape" ||
      tok.kind === "bad-string" ||
      tok.kind === "lbrace" ||
      tok.kind === "rbrace" ||
      tok.kind === "at"
    ) {
      return true;
    }
    if (tok.kind === "lparen") parenDepth += 1;
    else if (tok.kind === "rparen") {
      if (parenDepth === 0) return true;
      parenDepth -= 1;
    } else if (tok.kind === "lbracket") bracketDepth += 1;
    else if (tok.kind === "rbracket") {
      if (bracketDepth === 0) return true;
      bracketDepth -= 1;
    }
  }
  return parenDepth !== 0 || bracketDepth !== 0;
}

function sanitizeForeignObjectCss(rawStyle: string): string {
  const tokens = tokenizeCss(rawStyle);
  const { items } = splitCssTokenList(tokens, "semi");
  const kept: string[] = [];
  for (const declTokens of items) {
    const colonIdx = findTopLevelColon(declTokens);
    if (colonIdx <= 0) continue;
    const propTokens = trimCssTokens(declTokens.slice(0, colonIdx));
    const valTokens = trimCssTokens(declTokens.slice(colonIdx + 1));
    if (propTokens.length === 0 || valTokens.length === 0) continue;
    if (hasUnsafeDeclToken(propTokens) || hasUnsafeDeclToken(valTokens)) continue;

    const prop = serializeCssTokens(propTokens).toLowerCase();
    const validator = Object.prototype.hasOwnProperty.call(FOREIGN_OBJECT_CSS_VALIDATORS, prop)
      ? FOREIGN_OBJECT_CSS_VALIDATORS[prop]
      : undefined;
    if (!validator) continue;

    const normalizedVal = serializeCssTokens(valTokens).replace(/\s+/g, " ").trim();
    const importantMatch = /\s*!\s*important\s*$/i.exec(normalizedVal);
    const isImportant = Boolean(importantMatch);
    const coreVal = (importantMatch ? normalizedVal.slice(0, importantMatch.index) : normalizedVal).trim();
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

function rewriteKeyframeAnimationTokens(
  valTokens: CssToken[],
  keyframeMap: ReadonlyMap<string, string>,
): CssToken[] {
  let parenDepth = 0;
  let bracketDepth = 0;
  return valTokens.map((tok) => {
    if (tok.kind === "lparen") parenDepth += 1;
    else if (tok.kind === "rparen" && parenDepth > 0) parenDepth -= 1;
    else if (tok.kind === "lbracket") bracketDepth += 1;
    else if (tok.kind === "rbracket" && bracketDepth > 0) bracketDepth -= 1;
    else if (
      tok.kind === "word" &&
      parenDepth === 0 &&
      bracketDepth === 0 &&
      keyframeMap.has(tok.value)
    ) {
      return { kind: "word", value: keyframeMap.get(tok.value)! };
    }
    return tok;
  });
}

function sanitizeSvgCssTokens(
  tokens: CssToken[],
  keyframeMap?: ReadonlyMap<string, string>,
): string {
  const { items } = splitCssTokenList(tokens, "semi");
  const kept: string[] = [];
  for (const declTokens of items) {
    const colonIdx = findTopLevelColon(declTokens);
    if (colonIdx <= 0) continue;
    const propTokens = trimCssTokens(declTokens.slice(0, colonIdx));
    const rawValTokens = trimCssTokens(declTokens.slice(colonIdx + 1));
    if (propTokens.length === 0 || rawValTokens.length === 0) continue;
    if (hasUnsafeDeclToken(propTokens) || hasUnsafeDeclToken(rawValTokens)) continue;

    const prop = serializeCssTokens(propTokens).toLowerCase();
    if (!SVG_ALLOWED_CSS_PROPS.has(prop)) continue;

    const valTokens =
      (prop === "animation" || prop === "animation-name") && keyframeMap && keyframeMap.size > 0
        ? rewriteKeyframeAnimationTokens(rawValTokens, keyframeMap)
        : rawValTokens;
    const val = serializeCssTokens(valTokens);
    if (!val || /[\\;{}@<>]/.test(val)) continue;
    if (hasUnsafeCssFunctionOrScheme(val) || VIEWPORT_UNIT_RE.test(val)) continue;

    const compactVal = val.replace(/\s+/g, "").toLowerCase();
    if (/url\s*\(/i.test(val) || compactVal.includes("url(")) {
      if (!SVG_LOCAL_URL_PROPS.has(prop) || !hasOnlySafeLocalUrlRefs(val)) continue;
    }
    kept.push(`${prop}: ${val}`);
  }
  return kept.join("; ");
}

function sanitizeSvgCss(rawStyle: string): string {
  return sanitizeSvgCssTokens(tokenizeCss(rawStyle));
}

const RESERVED_KEYFRAME_NAMES = new Set<string>([
  "none",
  "initial",
  "inherit",
  "unset",
  "revert",
  "revert-layer",
  "linear",
  "ease",
  "ease-in",
  "ease-out",
  "ease-in-out",
  "step-start",
  "step-end",
  "infinite",
  "normal",
  "reverse",
  "alternate",
  "alternate-reverse",
  "forwards",
  "backwards",
  "both",
  "running",
  "paused",
]);
const SAFE_KEYFRAME_IDENT_RE = /^[A-Za-z0-9_-]+$/;
const UNSAFE_CSS_SELECTOR_PSEUDO_RE = /:\s*(?:has|is|where|not|matches|host|host-context)\s*\(/i;
const GLOBAL_DOCUMENT_SELECTOR_RE =
  /(?:^|[\s>+~,(])(?:html|body|head|script|style|iframe|link|meta|:root)(?=$|[\s>+~.,:#[)])/i;

const SELECTOR_TOP_DELIMS = new Set<string>(["#", ".", "*", ">", "+", "~", "&"]);
const SELECTOR_ATTR_DELIMS = new Set<string>(["=", "~", "|", "^", "$", "*", "-", "_", ".", "#"]);
const SELECTOR_PAREN_DELIMS = new Set<string>(["+", "-", "*", ".", "#", ">"]);

function isCombinatorDelim(tok: CssToken | undefined): boolean {
  return Boolean(
    tok && tok.kind === "delim" && (tok.value === ">" || tok.value === "+" || tok.value === "~"),
  );
}

/**
 * Return true if the first top-level combinator following a root compound selector
 * (ending at or after `startIdx`) is a sibling combinator (`+` or `~`), which would
 * escape `#scopeId` to style sibling elements in the host document.
 */
function hasRootSiblingCombinator(item: CssToken[], startIdx: number): boolean {
  let parenDepth = 0;
  let bracketDepth = 0;
  let k = startIdx;
  while (k < item.length) {
    const tok = item[k];
    if (tok.kind === "lparen") parenDepth += 1;
    else if (tok.kind === "rparen" && parenDepth > 0) parenDepth -= 1;
    else if (tok.kind === "lbracket") bracketDepth += 1;
    else if (tok.kind === "rbracket" && bracketDepth > 0) bracketDepth -= 1;
    else if (parenDepth === 0 && bracketDepth === 0) {
      if (tok.kind === "ws" || isCombinatorDelim(tok)) {
        while (k < item.length && item[k].kind === "ws") k += 1;
        if (k >= item.length) return false;
        return item[k].kind === "delim" && (item[k].value === "+" || item[k].value === "~");
      }
    }
    k += 1;
  }
  return false;
}

function isValidSelectorItemTokens(item: CssToken[], isNested: boolean): boolean {
  if (item.length === 0) return false;
  let parenDepth = 0;
  let bracketDepth = 0;
  let prevTopCombinator = false;
  for (let i = 0; i < item.length; i += 1) {
    const tok = item[i];
    if (
      tok.kind === "escape" ||
      tok.kind === "bad-string" ||
      tok.kind === "at" ||
      tok.kind === "lbrace" ||
      tok.kind === "rbrace" ||
      tok.kind === "semi"
    ) {
      return false;
    }
    if (tok.kind === "lparen") {
      parenDepth += 1;
      prevTopCombinator = false;
      continue;
    }
    if (tok.kind === "rparen") {
      if (parenDepth === 0) return false;
      parenDepth -= 1;
      continue;
    }
    if (tok.kind === "lbracket") {
      bracketDepth += 1;
      prevTopCombinator = false;
      continue;
    }
    if (tok.kind === "rbracket") {
      if (bracketDepth === 0) return false;
      bracketDepth -= 1;
      continue;
    }
    if (bracketDepth > 0) {
      if (
        tok.kind !== "word" &&
        tok.kind !== "ws" &&
        tok.kind !== "string" &&
        !(tok.kind === "delim" && SELECTOR_ATTR_DELIMS.has(tok.value))
      ) {
        return false;
      }
      continue;
    }
    if (parenDepth > 0) {
      if (
        tok.kind !== "word" &&
        tok.kind !== "ws" &&
        tok.kind !== "string" &&
        tok.kind !== "comma" &&
        !(tok.kind === "delim" && SELECTOR_PAREN_DELIMS.has(tok.value))
      ) {
        return false;
      }
      continue;
    }
    if (tok.kind === "ws") continue;
    if (tok.kind === "delim") {
      if (!SELECTOR_TOP_DELIMS.has(tok.value)) return false;
      if (tok.value === "&") {
        if (!isNested || i !== 0 || hasRootSiblingCombinator(item, 1)) return false;
        prevTopCombinator = false;
        continue;
      }
      if (tok.value === ">" || tok.value === "+" || tok.value === "~") {
        if (prevTopCombinator) return false;
        prevTopCombinator = true;
        continue;
      }
      prevTopCombinator = false;
      continue;
    }
    if (tok.kind === "word" || tok.kind === "colon") {
      prevTopCombinator = false;
      continue;
    }
    return false;
  }
  return parenDepth === 0 && bracketDepth === 0 && !prevTopCombinator;
}

function sanitizeSelectorTokens(
  preludeTokens: CssToken[],
  options: { scopeId?: string; isNested: boolean; inKeyframes?: boolean },
): string | null {
  const trimmed = trimCssTokens(preludeTokens);
  if (trimmed.length === 0) return null;
  const { items, balanced } = splitCssTokenList(trimmed, "comma");
  if (!balanced) return null;

  if (options.inKeyframes) {
    const validStops: string[] = [];
    for (const rawStop of items) {
      const stopToks = trimCssTokens(rawStop);
      if (stopToks.some((t) => t.kind === "escape" || t.kind === "bad-string")) continue;
      const stopStr = serializeCssTokens(stopToks);
      if (/^(?:from|to|\d+(?:\.\d+)?%)$/i.test(stopStr)) {
        validStops.push(stopStr);
      }
    }
    return validStops.length > 0 ? validStops.join(", ") : null;
  }

  const kept: string[] = [];
  for (const rawItem of items) {
    const item = trimCssTokens(rawItem);
    if (!isValidSelectorItemTokens(item, options.isNested)) continue;
    // Reject leading sibling combinators (`+` / `~`) at both top-level and nested scope roots.
    if (item[0].kind === "delim" && (item[0].value === "+" || item[0].value === "~")) {
      continue;
    }
    const alreadyScoped = Boolean(
      !options.isNested &&
        options.scopeId &&
        item.length >= 2 &&
        item[0].kind === "delim" &&
        item[0].value === "#" &&
        item[1].kind === "word" &&
        item[1].value === options.scopeId,
    );
    if (alreadyScoped && hasRootSiblingCombinator(item, 2)) {
      continue;
    }

    const normalized = serializeCssTokens(item);
    if (
      !normalized ||
      hasUnsafeCssFunctionOrScheme(normalized) ||
      UNSAFE_CSS_SELECTOR_PSEUDO_RE.test(normalized) ||
      GLOBAL_DOCUMENT_SELECTOR_RE.test(normalized)
    ) {
      continue;
    }
    if (!options.isNested && options.scopeId && !alreadyScoped) {
      kept.push(`#${options.scopeId} ${normalized}`);
    } else {
      kept.push(normalized);
    }
  }
  return kept.length > 0 ? kept.join(", ") : null;
}

function findMatchingTokenBrace(tokens: CssToken[], openIdx: number): number {
  let depth = 1;
  for (let i = openIdx + 1; i < tokens.length; i += 1) {
    if (tokens[i].kind === "lbrace") depth += 1;
    else if (tokens[i].kind === "rbrace") {
      depth -= 1;
      if (depth === 0) return i;
    }
  }
  return tokens.length;
}

function sanitizeCssBlockTokens(
  tokens: CssToken[],
  depth: number,
  inKeyframes: boolean,
  keyframeMap: ReadonlyMap<string, string>,
): string {
  if (depth > 8) return "";
  const firstOpen = tokens.findIndex((t) => t.kind === "lbrace");
  if (firstOpen < 0) {
    return inKeyframes ? "" : sanitizeSvgCssTokens(tokens, keyframeMap);
  }

  let out = "";
  let pos = 0;
  while (pos < tokens.length) {
    let openIdx = -1;
    for (let k = pos; k < tokens.length; k += 1) {
      if (tokens[k].kind === "lbrace") {
        openIdx = k;
        break;
      }
    }
    if (openIdx < 0) {
      if (!inKeyframes) {
        const cleanTail = sanitizeSvgCssTokens(tokens.slice(pos), keyframeMap);
        if (cleanTail) out += out ? ` ${cleanTail}` : cleanTail;
      }
      break;
    }
    const closeIdx = findMatchingTokenBrace(tokens, openIdx);
    const prelude = tokens.slice(pos, openIdx);

    let lastSemi = -1;
    let parenDepth = 0;
    let bracketDepth = 0;
    for (let k = 0; k < prelude.length; k += 1) {
      const kind = prelude[k].kind;
      if (kind === "lparen") parenDepth += 1;
      else if (kind === "rparen" && parenDepth > 0) parenDepth -= 1;
      else if (kind === "lbracket") bracketDepth += 1;
      else if (kind === "rbracket" && bracketDepth > 0) bracketDepth -= 1;
      else if (kind === "semi" && parenDepth === 0 && bracketDepth === 0) lastSemi = k;
    }
    if (!inKeyframes && lastSemi >= 0) {
      const cleanDecls = sanitizeSvgCssTokens(prelude.slice(0, lastSemi), keyframeMap);
      if (cleanDecls) out += `${cleanDecls}; `;
    }
    const nestedSelTokens = lastSemi >= 0 ? prelude.slice(lastSemi + 1) : prelude;
    const innerTokens = tokens.slice(openIdx + 1, closeIdx);
    const safeNestedSel = sanitizeSelectorTokens(nestedSelTokens, {
      isNested: true,
      inKeyframes,
    });
    if (safeNestedSel) {
      const cleanInner = sanitizeCssBlockTokens(innerTokens, depth + 1, false, keyframeMap);
      if (cleanInner) {
        out += `${safeNestedSel}{${cleanInner}}`;
      }
    }
    pos = closeIdx < tokens.length ? closeIdx + 1 : tokens.length;
  }
  return out;
}

type ParsedTopLevelCssRule =
  | { kind: "keyframes"; scopedName: string; bodyTokens: CssToken[] }
  | { kind: "style"; preludeTokens: CssToken[]; bodyTokens: CssToken[] };

function sanitizeSvgStyleSheet(cssText: string, scopeId?: string): string {
  const tokens = tokenizeCss(cssText);
  const rules: ParsedTopLevelCssRule[] = [];
  const keyframeMap = new Map<string, string>();
  const n = tokens.length;
  let i = 0;

  while (i < n) {
    while (i < n && (tokens[i].kind === "ws" || tokens[i].kind === "semi")) i += 1;
    if (i >= n) break;

    if (tokens[i].kind === "at") {
      const atWord = tokens[i].value.toLowerCase();
      let j = i + 1;
      let parenDepth = 0;
      let bracketDepth = 0;
      while (j < n) {
        const kind = tokens[j].kind;
        if (kind === "lparen") parenDepth += 1;
        else if (kind === "rparen" && parenDepth > 0) parenDepth -= 1;
        else if (kind === "lbracket") bracketDepth += 1;
        else if (kind === "rbracket" && bracketDepth > 0) bracketDepth -= 1;
        else if (kind === "lbrace" || (kind === "semi" && parenDepth === 0 && bracketDepth === 0)) {
          break;
        }
        j += 1;
      }
      if (j >= n || tokens[j].kind === "semi") {
        i = j < n ? j + 1 : n;
        continue;
      }
      const closeIdx = findMatchingTokenBrace(tokens, j);
      if (atWord === "@keyframes" && scopeId) {
        const nameTokens = tokens.slice(i + 1, j).filter((t) => t.kind !== "ws");
        if (
          nameTokens.length === 1 &&
          nameTokens[0].kind === "word" &&
          SAFE_KEYFRAME_IDENT_RE.test(nameTokens[0].value) &&
          !RESERVED_KEYFRAME_NAMES.has(nameTokens[0].value.toLowerCase())
        ) {
          const rawName = nameTokens[0].value;
          const scopedName = rawName.startsWith(`${scopeId}-`) ? rawName : `${scopeId}-${rawName}`;
          keyframeMap.set(rawName, scopedName);
          rules.push({
            kind: "keyframes",
            scopedName,
            bodyTokens: tokens.slice(j + 1, closeIdx),
          });
        }
      }
      i = closeIdx < n ? closeIdx + 1 : n;
      continue;
    }

    let j = i;
    while (j < n && tokens[j].kind !== "lbrace") j += 1;
    if (j >= n) break;
    const closeIdx = findMatchingTokenBrace(tokens, j);
    rules.push({
      kind: "style",
      preludeTokens: tokens.slice(i, j),
      bodyTokens: tokens.slice(j + 1, closeIdx),
    });
    i = closeIdx < n ? closeIdx + 1 : n;
  }

  let out = "";
  for (const rule of rules) {
    if (rule.kind === "keyframes") {
      const cleanBody = sanitizeCssBlockTokens(rule.bodyTokens, 0, true, keyframeMap);
      if (cleanBody) {
        out += `@keyframes ${rule.scopedName}{${cleanBody}}`;
      }
    } else {
      const safeSelector = sanitizeSelectorTokens(rule.preludeTokens, {
        scopeId,
        isNested: false,
      });
      if (safeSelector) {
        const cleanBody = sanitizeCssBlockTokens(rule.bodyTokens, 0, false, keyframeMap);
        if (cleanBody) {
          out += `${safeSelector}{${cleanBody}}`;
        }
      }
    }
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

function sanitizeSvgTextOnlyMetadata(el: Element): void {
  for (const child of Array.from(el.querySelectorAll("*"))) {
    const childTag = child.localName.toLowerCase();
    if (MERMAID_SVG_FORBIDDEN_TAGS.has(childTag) || FOREIGN_OBJECT_DROP_SUBTREE_TAGS.has(childTag)) {
      child.remove();
    }
  }
  for (const attr of Array.from(el.attributes)) {
    if (attr.name.toLowerCase() !== "id") {
      el.removeAttribute(attr.name);
    }
  }
  el.textContent = el.textContent || "";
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
    if (tag === "desc" || tag === "title") {
      sanitizeSvgTextOnlyMetadata(el);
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

const MERMAID_RENDER_TIMEOUT_MS = 10_000;

export function buildMermaidConfig(dark: boolean): MermaidConfig {
  return {
    startOnLoad: false,
    // Mermaid 12 defaults to the ELK layout engine, which the air-gapped bundle does not ship (size budget,
    // see vite.config.ts). dagre is what the C4 click handlers and the portal's diagrams are designed around.
    layout: "dagre",
    theme: dark ? "dark" : "default",
    securityLevel: "strict",
    htmlLabels: true,
    secure: [
      "secure",
      "securityLevel",
      "startOnLoad",
      "maxTextSize",
      "suppressErrorRendering",
      "maxEdges",
      "themeCSS",
      "fontFamily",
      "altFontFamily",
      "theme",
      "themeVariables",
      "htmlLabels",
      "flowchart",
      "dompurifyConfig",
    ],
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
 * `secure` directive lockdown, deterministic SVG post-sanitization (`sanitizeMermaidSvg()`),
 * render timeout protection, empty-input rejection, theme-change-aware initialization,
 * collision-safe monotonic SVG IDs, and orphan `#d<id>` temporary DOM node cleanup on failure.
 */
export function renderMermaidSvg(
  id: string,
  rawCode: string,
  dark: boolean,
  options?: { timeoutMs?: number },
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
    const timeoutMs =
      typeof options?.timeoutMs === "number" &&
      Number.isFinite(options.timeoutMs) &&
      options.timeoutMs > 0
        ? options.timeoutMs
        : MERMAID_RENDER_TIMEOUT_MS;
    let timeoutHandle: ReturnType<typeof setTimeout> | undefined;
    try {
      const renderPromise = mermaid.render(uniqueId, safeCode);
      renderPromise.catch(() => undefined);
      const timeoutPromise = new Promise<never>((_, reject) => {
        timeoutHandle = setTimeout(() => {
          reject(new Error(`Mermaid diagram rendering timed out after ${timeoutMs}ms.`));
        }, timeoutMs);
      });
      const result = await Promise.race([renderPromise, timeoutPromise]);
      if (typeof document !== "undefined") {
        document.getElementById(`d${uniqueId}`)?.remove();
      }
      return { svg: sanitizeMermaidSvg(result.svg, uniqueId) };
    } catch (err) {
      cleanupOrphanMermaidErrorNodes(uniqueId);
      throw err;
    } finally {
      if (timeoutHandle !== undefined) {
        clearTimeout(timeoutHandle);
      }
    }
  });
}
