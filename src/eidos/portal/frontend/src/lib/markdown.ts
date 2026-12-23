import MarkdownIt from "markdown-it";
import DOMPurify from "dompurify";
import { isSpecDocumentPath, looksLikeSpecId } from "@/lib/specNav";
import { safeDecodeURIComponent } from "@/lib/utils";

/**
 * markdown-it-backed rendering pipeline for Eidos Markdown living specification bodies.
 *
 *  - Mirrors the Python CLI parser (`markdown-it-py` CommonMark + GFM tables + strikethrough,
 *    `html: false`, zero raw HTML execution).
 *  - Pure `<!-- ... -->` HTML comments outside fenced/inline code are stripped before parsing so
 *    comments stay invisible just as on GitHub, GitLab, and VS Code.
 *  - Supports the 5 canonical GitHub/GitLab alerts (`> [!NOTE]`, `TIP`, `IMPORTANT`, `WARNING`,
 *    `CAUTION`) at top level, plus CSPRNG-nonced embedded Mermaid blocks (` ```mermaid `).
 *  - HTML output is sanitized via DOMPurify and decorated with `spec-` heading anchors,
 *    code-block copy bars, horizontal table wrappers, external-link hardening, and in-portal
 *    specification navigation for relative `.md` links and `#SPEC-ID` references.
 */

export interface MarkdownOutlineItem {
  id: string;
  text: string;
  level: 2 | 3;
}

export interface MarkdownMermaidBlock {
  index: number;
  code: string;
  title?: string;
}

export interface RenderedMarkdown {
  html: string;
  outline: MarkdownOutlineItem[];
  mermaidBlocks: MarkdownMermaidBlock[];
  title?: string;
}

export function slugify(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^\w\s-]/g, "")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .trim();
}

const SANITIZE_CONFIG = {
  FORBID_TAGS: [
    "style",
    "link",
    "meta",
    "iframe",
    "frame",
    "frameset",
    "object",
    "embed",
    "form",
    "input",
    "button",
    "svg",
    "math",
    "base",
  ],
  FORBID_ATTR: ["style", "srcset"],
  SANITIZE_DOM: true,
};

const MERMAID_ROLE_CLASS_PREFIX = "md-mermaid-";
const CANONICAL_ALERTS = new Set(["NOTE", "TIP", "IMPORTANT", "WARNING", "CAUTION"]);
const ALERT_MARKER_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*(?:\r?\n|$)/;
const FRONTMATTER_RE = /^(?:\uFEFF)?---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*(?:\r?\n|$)/;

let fallbackNonceCounter = 0;

function generateMermaidSlotNonce(): string {
  const cryptoObj = typeof globalThis !== "undefined" ? globalThis.crypto : undefined;
  if (cryptoObj?.getRandomValues) {
    const bytes = new Uint8Array(12);
    cryptoObj.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }
  if (cryptoObj?.randomUUID) {
    return cryptoObj.randomUUID().replace(/-/g, "");
  }
  fallbackNonceCounter += 1;
  return `${Date.now().toString(36)}${fallbackNonceCounter.toString(36)}${Math.random().toString(36).slice(2, 10)}`;
}

function escapeHtmlAttr(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll('"', "&quot;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function escapeHtmlText(value: string): string {
  return value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}

/**
 * Strip YAML frontmatter and pure `<!-- ... -->` HTML comments outside fenced code blocks and
 * inline backtick code spans so comments never render as literal escaped text under `html: false`.
 */
function preprocessMarkdown(raw: string): string {
  const normalized = raw.replace(/\r\n?/g, "\n").replace(FRONTMATTER_RE, "");
  const lines = normalized.split("\n");
  const out: string[] = [];

  let inFenceChar = "";
  let inFenceLen = 0;
  let inHtmlComment = false;

  for (const rawLine of lines) {
    let line = rawLine;
    if (inFenceChar) {
      out.push(line);
      const closeRe = new RegExp(`^(?: {0,3}>)* {0,3}${inFenceChar}{${inFenceLen},}[ \\t]*$`);
      if (closeRe.test(line)) {
        inFenceChar = "";
        inFenceLen = 0;
      }
      continue;
    }

    if (!inHtmlComment) {
      const fenceMatch = /^(?: {0,3}>)* {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
      if (fenceMatch) {
        const ch = fenceMatch[1][0];
        const rest = fenceMatch[2];
        const isInlineBacktick = ch === "`" && rest.includes("`");
        const isInlineTilde = ch === "~" && rest.includes(fenceMatch[1]);
        if (!isInlineBacktick && !isInlineTilde) {
          inFenceChar = ch;
          inFenceLen = fenceMatch[1].length;
          out.push(line);
          continue;
        }
        if (isInlineTilde) {
          const tildePos = line.indexOf("~");
          line = `${line.slice(0, tildePos)}\\${line.slice(tildePos)}`;
        }
      }
    }

    if (!inHtmlComment && !line.includes("<!--")) {
      out.push(line);
      continue;
    }

    // Line-level scanner skipping inline backtick code spans
    let i = 0;
    const n = line.length;
    let buf = "";
    let sawComment = false;
    while (i < n) {
      if (inHtmlComment) {
        const endIdx = line.indexOf("-->", i);
        if (endIdx < 0) {
          sawComment = true;
          i = n;
          break;
        }
        sawComment = true;
        inHtmlComment = false;
        i = endIdx + 3;
        continue;
      }
      if (line[i] === "`") {
        let ticks = 1;
        while (i + ticks < n && line[i + ticks] === "`") ticks += 1;
        const delim = "`".repeat(ticks);
        const closePos = line.indexOf(delim, i + ticks);
        if (closePos >= 0) {
          buf += line.slice(i, closePos + ticks);
          i = closePos + ticks;
          continue;
        }
        buf += delim;
        i += ticks;
        continue;
      }
      if (line.startsWith("<!--", i)) {
        sawComment = true;
        const endIdx = line.indexOf("-->", i + 4);
        if (endIdx >= 0) {
          i = endIdx + 3;
          continue;
        }
        inHtmlComment = true;
        i = n;
        break;
      }
      buf += line[i];
      i += 1;
    }

    if (sawComment && buf.trim() === "") {
      continue;
    }
    out.push(buf);
  }

  return out.join("\n");
}

type MdToken = ReturnType<MarkdownIt["parse"]>[number];

interface RenderEnv {
  mermaidRolePrefix: string;
  mermaidBlocks: MarkdownMermaidBlock[];
}

function createMarkdownParser(): MarkdownIt {
  const md = new MarkdownIt("commonmark", {
    html: false,
    linkify: false,
    typographer: false,
  }).enable(["table", "strikethrough"]);

  md.renderer.rules.fence = (tokens, idx, _options, env: RenderEnv) => {
    const token = tokens[idx];
    const info = (token.info || "").trim();
    const lang = info ? info.split(/\s+/)[0].toLowerCase() : "";

    if (lang === "mermaid") {
      const blockIdx = env.mermaidBlocks.length;
      env.mermaidBlocks.push({ index: blockIdx, code: token.content.replace(/\r?\n$/, "") });
      return `<div class="${env.mermaidRolePrefix}${blockIdx}"></div>\n`;
    }

    const langAttr = lang ? ` data-lang="${escapeHtmlAttr(lang)}"` : "";
    return `<div class="md-code-block"><pre><code${langAttr}>${escapeHtmlText(token.content)}</code></pre></div>\n`;
  };

  md.renderer.rules.md_alert_open = (tokens, idx) => {
    const kind = tokens[idx].meta?.alertKind || "NOTE";
    const kindLower = String(kind).toLowerCase();
    return `<div class="md-alert md-alert-${escapeHtmlAttr(kindLower)}" data-alert-type="${escapeHtmlAttr(kind)}"><div class="md-alert-title">${escapeHtmlText(String(kind))}</div><div class="md-alert-content">\n`;
  };

  md.renderer.rules.md_alert_close = () => `</div></div>\n`;

  return md;
}

const mdParser = createMarkdownParser();

function plainTextFromInline(token: MdToken | undefined): string {
  if (!token) return "";
  if (!token.children || token.children.length === 0) {
    return (token.content || "").replace(/\s+/g, " ").trim();
  }
  const parts: string[] = [];
  for (const child of token.children) {
    if (child.type === "text" || child.type === "code_inline") {
      parts.push(child.content);
    } else if (child.type === "softbreak" || child.type === "hardbreak") {
      parts.push(" ");
    } else if (child.type === "image") {
      parts.push(child.content || "");
    }
  }
  return parts.join("").replace(/\s+/g, " ").trim();
}

function transformTokens(tokens: MdToken[]): {
  outline: MarkdownOutlineItem[];
  title?: string;
} {
  const outline: MarkdownOutlineItem[] = [];
  let title: string | undefined;
  const usedIds = new Set<string>();

  // 1. Assign deduplicated `spec-*` IDs to headings and collect H2/H3 outline + leading H1 title.
  for (let i = 0; i < tokens.length; i += 1) {
    const tok = tokens[i];
    if (tok.type !== "heading_open") continue;
    const inlineTok = tokens[i + 1];
    const headingText = plainTextFromInline(inlineTok);
    const level = Number.parseInt(tok.tag.slice(1), 10);

    if (level === 1 && title === undefined && headingText) {
      title = headingText;
    }

    const baseSlug = slugify(headingText) || (level === 1 ? "document-title" : "section");
    let candidate = `spec-${baseSlug}`;
    if (usedIds.has(candidate)) {
      let suffix = 2;
      while (usedIds.has(`${candidate}-${suffix}`)) {
        suffix += 1;
      }
      candidate = `${candidate}-${suffix}`;
    }
    usedIds.add(candidate);
    tok.attrSet("id", candidate);

    if ((level === 2 || level === 3) && headingText) {
      outline.push({ id: candidate, text: headingText, level });
    }
  }

  // 2. Transform top-level GitHub/GitLab 5 canonical alerts (`> [!NOTE]` .. `> [!CAUTION]`).
  let bqDepth = 0;
  for (let i = 0; i < tokens.length; i += 1) {
    const tok = tokens[i];
    if (tok.type === "blockquote_open") {
      const isTopLevel = bqDepth === 0 && tok.level === 0;
      bqDepth += 1;
      if (!isTopLevel) continue;

      // Find matching blockquote_close
      let closeIdx = -1;
      let innerDepth = 1;
      for (let j = i + 1; j < tokens.length; j += 1) {
        if (tokens[j].type === "blockquote_open") innerDepth += 1;
        else if (tokens[j].type === "blockquote_close") {
          innerDepth -= 1;
          if (innerDepth === 0) {
            closeIdx = j;
            break;
          }
        }
      }
      if (closeIdx < 0) continue;

      const pOpen = tokens[i + 1];
      const inlineTok = tokens[i + 2];
      const pClose = tokens[i + 3];
      if (
        pOpen?.type !== "paragraph_open" ||
        inlineTok?.type !== "inline" ||
        pClose?.type !== "paragraph_close"
      ) {
        continue;
      }

      const rawFirst = (inlineTok.content || "").trimStart();
      const m = ALERT_MARKER_RE.exec(rawFirst);
      if (!m || !CANONICAL_ALERTS.has(m[1])) continue;

      const alertKind = m[1];
      tok.type = "md_alert_open";
      tok.tag = "div";
      tok.meta = { alertKind };
      tokens[closeIdx].type = "md_alert_close";
      tokens[closeIdx].tag = "div";

      // Strip the `[!TYPE]` marker (and optional following break) from inline children.
      const children = inlineTok.children || [];
      let remainingMarker = `[!${alertKind}]`;
      let cutIdx = 0;
      let acc = "";
      for (let c = 0; c < children.length; c += 1) {
        const ch = children[c];
        if (ch.type === "text") {
          acc += ch.content;
          if (acc.trimStart().startsWith(remainingMarker)) {
            const leadPos = ch.content.indexOf(remainingMarker);
            const afterText =
              leadPos >= 0
                ? ch.content.slice(leadPos + remainingMarker.length)
                : acc.trimStart().slice(remainingMarker.length);
            if (afterText.trim()) {
              ch.content = afterText.replace(/^\s+/, "");
              cutIdx = c;
            } else {
              cutIdx = c + 1;
              if (
                cutIdx < children.length &&
                (children[cutIdx].type === "softbreak" || children[cutIdx].type === "hardbreak")
              ) {
                cutIdx += 1;
              }
            }
            break;
          }
        } else {
          break;
        }
      }

      const trimmedChildren = children.slice(cutIdx);
      if (trimmedChildren.length === 0) {
        // Marker was its own standalone paragraph (`> [!NOTE]\n>\n> Body...`); hide empty paragraph.
        pOpen.hidden = true;
        inlineTok.hidden = true;
        inlineTok.children = [];
        pClose.hidden = true;
      } else {
        inlineTok.children = trimmedChildren;
      }
    } else if (tok.type === "blockquote_close" || tok.type === "md_alert_close") {
      bqDepth = Math.max(0, bqDepth - 1);
    }
  }

  return { outline, title };
}

const RESERVED_PORTAL_CLASSES = [
  "heading-anchor-link",
  "md-spec-link",
  "md-external-link",
  "md-copy-btn",
  "md-code-bar",
  "md-code-lang",
  "md-table-scroll",
  "spec-heading",
] as const;

function isolateSanitizedDom(root: HTMLElement): void {
  const allEls = Array.from(root.querySelectorAll<HTMLElement>("*"));
  const usedIds = new Set<string>();
  for (const el of allEls) {
    for (const cls of RESERVED_PORTAL_CLASSES) {
      el.classList.remove(cls);
    }
    if (el.getAttribute("class") === "") {
      el.removeAttribute("class");
    }
    el.removeAttribute("data-spec-ref");
    if (el.id && el.id.startsWith("spec-")) {
      usedIds.add(el.id);
    }
  }
  for (const el of allEls) {
    if (!el.id || el.id.startsWith("spec-")) continue;
    const base = `spec-${el.id}`;
    const isHeading = /^H[1-6]$/.test(el.tagName);
    let candidate = base;
    if (
      !isHeading &&
      (usedIds.has(candidate) ||
        candidate === "spec-verified-rules" ||
        candidate === "spec-frontmatter-verified-rules")
    ) {
      let suffix = 2;
      while (usedIds.has(`${base}-${suffix}`)) {
        suffix += 1;
      }
      candidate = `${base}-${suffix}`;
    } else if (usedIds.has(candidate)) {
      let suffix = 2;
      while (usedIds.has(`${base}-${suffix}`)) {
        suffix += 1;
      }
      candidate = `${base}-${suffix}`;
    }
    el.id = candidate;
    usedIds.add(candidate);
  }
}

function stripAndReplaceMermaidSlots(
  root: HTMLElement,
  rolePrefix: string,
  mermaidBlockCount: number
): void {
  const verifiedBlocks: Array<{ element: HTMLElement; index: number }> = [];
  const claimedIndices = new Set<number>();

  root
    .querySelectorAll<HTMLElement>(
      ".md-mermaid-slot, [data-mermaid-index], [class*='md-mermaid-']"
    )
    .forEach((el) => {
      if (mermaidBlockCount > 0) {
        for (const cls of Array.from(el.classList)) {
          if (!cls.startsWith(rolePrefix)) continue;
          const suffix = cls.slice(rolePrefix.length);
          if (!/^\d+$/.test(suffix)) continue;
          const idx = Number.parseInt(suffix, 10);
          if (idx >= 0 && idx < mermaidBlockCount && !claimedIndices.has(idx)) {
            claimedIndices.add(idx);
            verifiedBlocks.push({ element: el, index: idx });
            break;
          }
        }
      }

      el.classList.remove("md-mermaid-slot");
      el.removeAttribute("data-mermaid-index");
      for (const cls of Array.from(el.classList)) {
        if (cls.startsWith(MERMAID_ROLE_CLASS_PREFIX)) {
          el.classList.remove(cls);
        }
      }
      if (el.getAttribute("class") === "") {
        el.removeAttribute("class");
      }
    });

  for (const { element, index } of verifiedBlocks) {
    if (!element.isConnected && element.parentNode === null) continue;
    const slot = document.createElement("div");
    slot.className = "md-mermaid-slot";
    slot.setAttribute("data-mermaid-index", String(index));
    if (element.id) {
      slot.id = element.id;
    }
    element.replaceWith(slot);
  }
}

function markSpecLink(a: HTMLAnchorElement, target: string): void {
  a.setAttribute("data-spec-ref", target);
  a.setAttribute("href", `#spec/${encodeURIComponent(target)}`);
  a.classList.add("md-spec-link");
  a.removeAttribute("target");
}

function decorate(root: HTMLElement, mermaidRolePrefix: string, mermaidBlockCount: number): void {
  isolateSanitizedDom(root);
  stripAndReplaceMermaidSlots(root, mermaidRolePrefix, mermaidBlockCount);

  // Headings: scroll margin and copyable anchor links
  root.querySelectorAll<HTMLElement>("h1, h2, h3, h4").forEach((h) => {
    h.classList.add("spec-heading");
    if (!h.id && h.tagName === "H1") {
      const slug = slugify(h.textContent || "");
      h.id = slug ? `spec-${slug}` : "spec-document-title";
    }
    if (h.id && (h.tagName === "H2" || h.tagName === "H3")) {
      const a = document.createElement("a");
      a.className = "heading-anchor-link";
      a.href = `#${h.id}`;
      a.title = h.tagName === "H2" ? "Copy link to section" : "Copy link to subsection";
      a.setAttribute("aria-label", a.title);
      a.textContent = "#";
      h.appendChild(a);
    }
  });

  // Code blocks: language label + copy button
  root.querySelectorAll<HTMLElement>(".md-code-block").forEach((block) => {
    const pre = block.querySelector("pre");
    if (!pre || pre.closest(".md-code-block") !== block) return;
    const parent = pre.parentNode;
    if (!parent || pre.previousElementSibling?.classList.contains("md-code-bar")) return;
    const lang = pre.querySelector("code")?.getAttribute("data-lang") || "";
    const bar = document.createElement("div");
    bar.className = "md-code-bar";
    const label = document.createElement("span");
    label.className = "md-code-lang";
    label.textContent = lang && lang !== "text" ? lang : "code";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "md-copy-btn";
    btn.title = "Copy code to clipboard";
    btn.textContent = "Copy";
    bar.append(label, btn);
    parent.insertBefore(bar, pre);
  });

  // Tables scroll horizontally inside a bordered wrapper
  root.querySelectorAll<HTMLTableElement>("table").forEach((table) => {
    if (table.parentElement?.classList.contains("md-table-scroll")) return;
    const wrap = document.createElement("div");
    wrap.className = "md-table-scroll";
    table.replaceWith(wrap);
    wrap.appendChild(table);
  });

  // Links: in-portal spec navigation, in-page anchors, external hardening
  const elById = new Map<string, HTMLElement>();
  root.querySelectorAll<HTMLElement>("[id]").forEach((el) => elById.set(el.id, el));

  root.querySelectorAll<HTMLAnchorElement>("a[href]").forEach((a) => {
    if (a.classList.contains("heading-anchor-link")) return;
    const rawHref = a.getAttribute("href") || "";
    const normalizedHref = rawHref.replace(/[\u0000-\u001F]+/g, "").trim();

    if (normalizedHref.startsWith("#")) {
      const frag = safeDecodeURIComponent(normalizedHref.slice(1));
      if (elById.has(frag)) return;
      const prefixedFrag = `spec-${frag}`;
      const prefixedEl = elById.get(prefixedFrag);
      if (prefixedEl) {
        a.setAttribute("href", `#${encodeURIComponent(prefixedFrag)}`);
        return;
      }
      if (looksLikeSpecId(frag)) {
        markSpecLink(a, frag);
      }
      return;
    }

    if (isSpecDocumentPath(normalizedHref)) {
      markSpecLink(a, normalizedHref);
      return;
    }

    const decodedHref = safeDecodeURIComponent(normalizedHref).replace(/[\u0000-\u001F]+/g, "").trim();
    if (
      /^(?:https?:)?[\/\\]{2}/i.test(normalizedHref) ||
      normalizedHref.startsWith("\\") ||
      /^(?:https?:)?[\/\\]{2}/i.test(decodedHref) ||
      decodedHref.startsWith("\\")
    ) {
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.classList.add("md-external-link");
    }
  });
}

/** Convert an Eidos Markdown specification body to sanitized, decorated HTML plus outline and Mermaid blocks. */
export async function renderMarkdown(content: string): Promise<RenderedMarkdown> {
  const preprocessed = preprocessMarkdown(content);
  const mermaidNonce = generateMermaidSlotNonce();
  const mermaidRolePrefix = `${MERMAID_ROLE_CLASS_PREFIX}m${mermaidNonce}-`;
  const env: RenderEnv = {
    mermaidRolePrefix,
    mermaidBlocks: [],
  };

  const tokens = mdParser.parse(preprocessed, env);
  const { outline, title } = transformTokens(tokens);
  const rawHtml = mdParser.renderer.render(tokens, mdParser.options, env);
  const clean = DOMPurify.sanitize(String(rawHtml), SANITIZE_CONFIG);

  const tpl = document.createElement("template");
  tpl.innerHTML = clean;
  const wrapper = document.createElement("div");
  wrapper.append(tpl.content);
  decorate(wrapper, mermaidRolePrefix, env.mermaidBlocks.length);

  return { html: wrapper.innerHTML, outline, mermaidBlocks: env.mermaidBlocks, title };
}

const CACHE_LIMIT = 64;
const renderCache = new Map<string, Promise<RenderedMarkdown>>();

/** Memoized {@link renderMarkdown}; the reader and its outline share one parse per body. */
export function renderMarkdownCached(content: string): Promise<RenderedMarkdown> {
  let pending = renderCache.get(content);
  if (!pending) {
    pending = renderMarkdown(content);
    pending.catch(() => renderCache.delete(content));
    renderCache.set(content, pending);
    if (renderCache.size > CACHE_LIMIT) {
      const oldest = renderCache.keys().next().value;
      if (oldest !== undefined) renderCache.delete(oldest);
    }
  }
  return pending;
}

/**
 * Hierarchical table of contents (`##` -> level 2, `###` -> level 3). IDs match the rendered HTML
 * because both derive from the same markdown-it token pass.
 */
export async function extractMarkdownOutline(content: string): Promise<MarkdownOutlineItem[]> {
  if (!content) return [];
  return (await renderMarkdownCached(content)).outline;
}
