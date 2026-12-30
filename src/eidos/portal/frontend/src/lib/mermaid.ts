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
 * Enforces `securityLevel: "strict"`, hardened `dompurifyConfig`, `secure` directive lockdown,
 * render timeout protection, empty-input rejection, theme-change-aware initialization,
 * collision-safe monotonic SVG IDs, and orphan `#d<id>` temporary DOM node cleanup on failure.
 */
export function renderMermaidSvg(
  id: string,
  rawCode: string,
  dark: boolean,
  options?: { timeoutMs?: number },
): Promise<{ svg: string }> {
  const code = (rawCode || "").trim();
  if (!code) {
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
    const timeoutMs =
      typeof options?.timeoutMs === "number" &&
      Number.isFinite(options.timeoutMs) &&
      options.timeoutMs > 0
        ? options.timeoutMs
        : MERMAID_RENDER_TIMEOUT_MS;
    let timeoutHandle: ReturnType<typeof setTimeout> | undefined;
    try {
      const renderPromise = mermaid.render(uniqueId, code);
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
      return { svg: result.svg || "" };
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
