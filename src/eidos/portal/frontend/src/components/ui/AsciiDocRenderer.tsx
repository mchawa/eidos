import * as React from "react";
import { createPortal } from "react-dom";
import { cn, safeDecodeURIComponent } from "@/lib/utils";
import {
  renderAsciiDocCached,
  slugify,
  extractAsciiDocOutline,
  type AsciiDocMermaidBlock,
  type AsciiDocOutlineItem,
  type RenderedAsciiDoc,
} from "@/lib/asciidoc";
import { DocumentMermaidBlock } from "@/components/ui/DocumentMermaidBlock";
import { requestSpecNavigation } from "@/lib/specNav";
import { getSpecPathById, useResolvedSpecBody } from "@/lib/specChunks";
import {
  looksLikeRawEntityId,
  resolveEntityTitle,
  useEntityLabels,
} from "@/lib/presentation";

export { slugify, extractAsciiDocOutline };
export type { AsciiDocMermaidBlock, AsciiDocOutlineItem };

export interface AsciiDocRendererProps {
  content: string;
  specId?: string;
  /** Optional repo-relative path of the rendered specification, used to resolve relative `.adoc`/`.html` links. */
  sourcePath?: string;
  bodyChunk?: string;
  className?: string;
  title?: string;
  fontSize?: "compact" | "comfortable" | "large";
  measure?: "prose" | "full";
  variant?: "document" | "card";
  hideLeadingTitle?: boolean;
  hideControls?: boolean;
  /**
   * Invoked when the reader clicks an `xref:` / `<<SPEC-ID>>` / `link:*.adoc[]` reference to another
   * living specification. Defaults to broadcasting on the portal's spec-navigation event bus.
   */
  onNavigateSpec?: (target: string, sourcePath?: string) => void;
}

type RenderState =
  | { status: "loading" }
  | { status: "ready"; result: RenderedAsciiDoc }
  | { status: "error"; message: string };

/** Hook form of {@link extractAsciiDocOutline} for components that need the TOC outline. */
export function useAsciiDocOutline(content: string | undefined): AsciiDocOutlineItem[] {
  const [outline, setOutline] = React.useState<AsciiDocOutlineItem[]>([]);
  React.useEffect(() => {
    let cancelled = false;
    if (!content) {
      setOutline([]);
      return;
    }
    extractAsciiDocOutline(content)
      .then((items) => {
        if (!cancelled) setOutline(items);
      })
      .catch(() => {
        if (!cancelled) setOutline([]);
      });
    return () => {
      cancelled = true;
    };
  }, [content]);
  return outline;
}

const copyResetTimers = new WeakMap<HTMLElement, ReturnType<typeof setTimeout>>();

function copyCodeFrom(button: HTMLElement) {
  const block = button.closest(".listingblock, .literalblock");
  const pre = block?.querySelector("pre");
  if (!pre) return;
  const clone = pre.cloneNode(true) as HTMLElement;
  clone.querySelectorAll(".conum").forEach((el) => el.remove());
  const text = (clone.textContent || "")
    .split("\n")
    .map((line) => line.trimEnd())
    .join("\n");
  const markCopied = () => {
    if (!button.dataset.copyLabel) {
      button.dataset.copyLabel = button.textContent?.trim() || "Copy";
    }
    const existingTimer = copyResetTimers.get(button);
    if (existingTimer !== undefined) {
      clearTimeout(existingTimer);
    }
    button.textContent = "Copied";
    button.classList.add("is-copied");
    const timer = setTimeout(() => {
      button.textContent = button.dataset.copyLabel || "Copy";
      button.classList.remove("is-copied");
      copyResetTimers.delete(button);
    }, 2000);
    copyResetTimers.set(button, timer);
  };
  try {
    const writeResult = navigator.clipboard?.writeText(text);
    if (!writeResult || typeof writeResult.then !== "function") {
      return;
    }
    writeResult.then(
      () => {
        markCopied();
      },
      () => undefined
    );
  } catch {
    // Ignore clipboard write denial in restricted or non-HTTPS contexts
  }
}

export function AsciiDocRenderer({
  content,
  specId,
  sourcePath,
  bodyChunk,
  className,
  measure = "prose",
  variant = "document",
  hideLeadingTitle = false,
  onNavigateSpec,
}: AsciiDocRendererProps) {
  const { body: resolvedContent, loading: chunkLoading } = useResolvedSpecBody(
    specId,
    content,
    bodyChunk
  );
  const effectiveSourcePath = sourcePath || getSpecPathById(specId);
  const labelIndex = useEntityLabels();
  const bodyRef = React.useRef<HTMLDivElement>(null);
  const [state, setState] = React.useState<RenderState>({ status: "loading" });
  const [mermaidSlotState, setMermaidSlotState] = React.useState<{
    html: string;
    slots: Array<{ index: number; container: HTMLDivElement }>;
  }>({ html: "", slots: [] });

  React.useEffect(() => {
    let cancelled = false;
    if (chunkLoading) {
      setState({ status: "loading" });
      return;
    }
    if (!resolvedContent) {
      setState({ status: "ready", result: { html: "", outline: [], mermaidBlocks: [] } });
      return;
    }
    setState((prev) => (prev.status === "ready" ? prev : { status: "loading" }));
    renderAsciiDocCached(resolvedContent)
      .then((result) => {
        if (!cancelled) setState({ status: "ready", result });
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          console.error("AsciiDoc render error:", err);
          setState({ status: "error", message: String((err as Error)?.message || err) });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [resolvedContent, chunkLoading]);

  const renderedHtml = React.useMemo(() => {
    if (state.status !== "ready" || !state.result.html) return "";
    if (typeof document === "undefined" || labelIndex.size === 0) {
      return state.result.html;
    }
    const tpl = document.createElement("template");
    tpl.innerHTML = state.result.html;
    tpl.content.querySelectorAll<HTMLAnchorElement>("a[data-spec-ref]").forEach((a) => {
      const ref = (a.getAttribute("data-spec-ref") || "").trim();
      const refBase = ref.split("#")[0];
      const txt = (a.textContent || "").trim();
      const txtBase = txt.split("#")[0];
      if (
        looksLikeRawEntityId(txt) ||
        /\.(?:adoc|html)$/i.test(txtBase) ||
        txt === ref ||
        (Boolean(refBase) && txt === refBase)
      ) {
        const resolved = resolveEntityTitle(ref, labelIndex, undefined, effectiveSourcePath);
        if (resolved) a.textContent = resolved;
      }
    });
    return tpl.innerHTML;
  }, [state, labelIndex, effectiveSourcePath]);

  const htmlMarkup = React.useMemo(() => ({ __html: renderedHtml }), [renderedHtml]);
  const isEmpty = state.status === "ready" && !state.result.html;
  const isReady = state.status === "ready" && !isEmpty;
  const mermaidBlocks = React.useMemo(
    () => (state.status === "ready" ? state.result.mermaidBlocks : []),
    [state]
  );

  React.useEffect(() => {
    if (!isReady || !bodyRef.current || mermaidBlocks.length === 0) {
      setMermaidSlotState({ html: "", slots: [] });
      return;
    }

    const slots: Array<{ index: number; container: HTMLDivElement }> = [];
    bodyRef.current
      .querySelectorAll<HTMLDivElement>(".adoc-mermaid-slot[data-mermaid-index]")
      .forEach((container) => {
        const rawIdx = container.getAttribute("data-mermaid-index");
        if (rawIdx === null || !/^\d+$/.test(rawIdx)) return;
        const idx = Number.parseInt(rawIdx, 10);
        if (idx >= 0 && idx < mermaidBlocks.length) {
          slots.push({ index: idx, container });
        }
      });

    setMermaidSlotState({ html: renderedHtml, slots });

    return () => {
      setMermaidSlotState({ html: "", slots: [] });
    };
  }, [isReady, renderedHtml, mermaidBlocks]);

  const handleClick = (event: React.MouseEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement;

    const copyBtn = target.closest<HTMLElement>(".adoc-copy-btn");
    if (copyBtn) {
      event.preventDefault();
      copyCodeFrom(copyBtn);
      return;
    }

    const anchor = target.closest<HTMLAnchorElement>("a[href]");
    if (!anchor) return;

    const specRef = anchor.getAttribute("data-spec-ref");
    if (specRef) {
      event.preventDefault();
      if (onNavigateSpec) {
        if (effectiveSourcePath) {
          onNavigateSpec(specRef, effectiveSourcePath);
        } else {
          onNavigateSpec(specRef);
        }
      } else {
        requestSpecNavigation(
          specRef,
          effectiveSourcePath ? { sourcePath: effectiveSourcePath } : undefined
        );
      }
      return;
    }

    const href = anchor.getAttribute("href") || "";
    if (href.startsWith("#") && href.length > 1) {
      const targetId = safeDecodeURIComponent(href.slice(1));
      const localEl = bodyRef.current
        ? Array.from(bodyRef.current.querySelectorAll<HTMLElement>("[id]")).find(
            (node) => node.id === targetId
          ) || null
        : null;
      const el = localEl || document.getElementById(targetId);
      if (el) {
        event.preventDefault();
        el.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
  };

  // Optimal reading typography & responsive measure (INV-PORTAL-READING-ERGONOMICS, DEC-PORTAL-UNCRAMPED-INSPECTOR-PROSE)
  const measureClass = measure === "full" ? "w-full" : "w-full max-w-4xl xl:max-w-5xl mx-auto";
  const surfaceClass =
    variant === "card"
      ? "p-5 sm:p-7 rounded-2xl bg-card border border-border/80 md-elevation-1 space-y-4 text-foreground/90 overflow-x-hidden"
      : "py-1 space-y-4 text-foreground/90 overflow-x-hidden";

  return (
    <div className={cn("space-y-3.5", className)}>
      <div className={surfaceClass}>
        <div className={cn("transition-all duration-200", measureClass)}>
          {state.status === "loading" && (
            <p className="text-muted-foreground italic text-center py-8">Loading document…</p>
          )}
          {state.status === "error" && (
            <div role="alert" className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-400">
              <strong className="font-semibold">Unable to render document.</strong>
            </div>
          )}
          {isEmpty && (
            <p className="text-muted-foreground italic text-center py-8">No content available.</p>
          )}
          {isReady && (
            <>
              <div
                ref={bodyRef}
                className={cn(
                  "adoc-body prose-reading",
                  measure !== "full" && "prose-measure-narrative",
                  hideLeadingTitle && "adoc-hide-leading-h1"
                )}
                onClick={handleClick}
                dangerouslySetInnerHTML={htmlMarkup}
              />
              {mermaidSlotState.html === renderedHtml &&
                mermaidSlotState.slots.map((slot) => {
                  const block = mermaidBlocks[slot.index];
                  if (!block || !slot.container.parentNode) return null;
                  const portalKey = `${specId ?? "doc"}-${slot.index}`;
                  return createPortal(
                    <DocumentMermaidBlock
                      key={portalKey}
                      code={block.code}
                      title={block.title}
                      index={block.index}
                      specId={specId}
                    />,
                    slot.container,
                    portalKey
                  );
                })}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
