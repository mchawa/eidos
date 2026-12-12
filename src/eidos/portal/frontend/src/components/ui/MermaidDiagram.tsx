import * as React from "react";
import { ZoomIn, ZoomOut, RotateCcw, Maximize2, Maximize, Move, Expand, Shrink } from "lucide-react";
import { cn } from "@/lib/utils";
import { renderMermaidSvg, sanitizeMermaidCode } from "@/lib/mermaid";
import { useDiagramPanZoom } from "@/lib/mermaidStage";
import { useDarkMode } from "@/lib/theme";
import { FullscreenDialog } from "@/components/ui/FullscreenDialog";

export interface MermaidDiagramProps {
  code: string;
  id?: string;
  title?: string;
  className?: string;
  darkMode?: boolean;
  minHeight?: string;
  expandedHeight?: string;
  showControls?: boolean;
  allowFullscreen?: boolean;
  wheelZoom?: "always" | "modifier";
  emptyBehavior?: "fallback" | "error";
  hideErrorFallback?: boolean;
  resetFullscreenSignal?: number;
  onRenderError?: (message: string | null) => void;
}

const FALLBACK_DIAGRAM_SOURCE = "flowchart LR\n  Start --> End";
const DEFAULT_SVG_FALLBACK = { width: 800, height: 300 };

/**
 * Interactive Mermaid diagram stage delegating ResizeObserver auto-fit and
 * modifier wheel zoom (e.ctrlKey || e.metaKey) to useDiagramPanZoom and
 * native <dialog> showModal expansion to FullscreenDialog.
 */
export function MermaidDiagram({
  code,
  id,
  title,
  className,
  darkMode,
  minHeight = "300px",
  expandedHeight = "540px",
  showControls = true,
  allowFullscreen = true,
  wheelZoom = "always",
  emptyBehavior = "fallback",
  hideErrorFallback = false,
  resetFullscreenSignal,
  onRenderError,
}: MermaidDiagramProps) {
  const {
    containerRef,
    diagramRef,
    zoom,
    pan,
    userInteractedRef,
    autoFitRef,
    fitToScreen,
    resetZoom,
    zoomBy,
    stageHandlers,
  } = useDiagramPanZoom({
    padding: 48,
    minZoom: 0.35,
    maxZoom: 3.5,
    autoFitMinZoom: 0.35,
    autoFitMaxZoom: 1.0,
    emptySvgZoom: 1.0,
    wheelStep: 0.12,
    wheelZoom,
    moveThresholdPx: 2,
    observeResize: true,
    setMinSvgDimensions: true,
    svgFallbackDimensions: DEFAULT_SVG_FALLBACK,
  });

  const expandTimerRef = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  const [isExpanded, setIsExpanded] = React.useState<boolean>(false);
  const [isFullscreen, setIsFullscreen] = React.useState<boolean>(false);
  const [error, setError] = React.useState<string | null>(null);

  const isDark = useDarkMode(darkMode);
  const onRenderErrorRef = React.useRef(onRenderError);
  onRenderErrorRef.current = onRenderError;

  React.useEffect(() => {
    setIsFullscreen(false);
  }, [id, resetFullscreenSignal]);

  React.useEffect(() => {
    return () => {
      if (expandTimerRef.current !== null) {
        clearTimeout(expandTimerRef.current);
      }
    };
  }, []);

  // Render diagram through the unified serialized Mermaid queue when code, theme, or mode changes
  React.useEffect(() => {
    let isCancelled = false;
    userInteractedRef.current = false;

    const safeCode = sanitizeMermaidCode(code);
    if (!safeCode) {
      if (emptyBehavior === "error") {
        diagramRef.current?.replaceChildren();
        const message = "Unable to render diagram.";
        setError(message);
        onRenderErrorRef.current?.(message);
        return;
      }
      if (!code || !code.trim()) {
        diagramRef.current?.replaceChildren();
        setError(null);
        onRenderErrorRef.current?.(null);
        return;
      }
    }

    const sourceToRender = safeCode || FALLBACK_DIAGRAM_SOURCE;

    const renderCode = async () => {
      try {
        setError(null);
        onRenderErrorRef.current?.(null);
        const { svg } = await renderMermaidSvg(id || "dia", sourceToRender, isDark);
        if (!isCancelled && diagramRef.current) {
          diagramRef.current.innerHTML = svg;
          const svgEl = diagramRef.current.querySelector("svg");
          if (svgEl) {
            svgEl.style.maxWidth = "none";
          }
          requestAnimationFrame(() => {
            if (!isCancelled) {
              autoFitRef.current();
            }
          });
        }
      } catch (err: unknown) {
        if (!isCancelled) {
          diagramRef.current?.replaceChildren();
          const message = String((err as Error)?.message || err || "Unable to render diagram.");
          console.warn("Mermaid render error:", err);
          setError(message);
          onRenderErrorRef.current?.(message);
        }
      }
    };

    renderCode();

    return () => {
      isCancelled = true;
    };
  }, [code, isDark, id, emptyBehavior, autoFitRef, diagramRef, userInteractedRef]);

  const wheelHintText =
    wheelZoom === "modifier"
      ? "Drag to pan • Ctrl/⌘ + scroll to zoom"
      : "Drag to pan • Scroll to zoom";

  const viewportHeight = isExpanded ? expandedHeight : minHeight;

  return (
    <>
      <div
        ref={containerRef}
        {...stageHandlers}
        style={{
          height: error ? undefined : viewportHeight,
          minHeight: viewportHeight,
        }}
        className={cn(
          "relative rounded-xl border border-border/70 bg-card/60 overflow-hidden flex items-center justify-center p-4 select-none transition-all duration-200",
          !error && "cursor-grab active:cursor-grabbing",
          wheelZoom === "always" && "overscroll-contain",
          className
        )}
      >
        {/* Zoom / Pan Controls Toolbar */}
        {showControls && !error && (
          <div
            onMouseDown={(e) => e.stopPropagation()}
            className="absolute top-2.5 right-2.5 z-20 flex items-center gap-1 bg-background/90 backdrop-blur-md border border-border/80 rounded-xl p-1 shadow-xs"
          >
            <button
              type="button"
              aria-label="Zoom out"
              onClick={(e) => {
                e.stopPropagation();
                zoomBy(-0.15);
              }}
              className="min-h-6 min-w-6 inline-flex items-center justify-center p-1 rounded-lg hover:bg-muted text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
              title="Zoom Out (-15%)"
            >
              <ZoomOut className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
            <span className="text-[10px] font-mono text-foreground font-semibold px-1 select-none min-w-[36px] text-center">
              {Math.round(zoom * 100)}%
            </span>
            <button
              type="button"
              aria-label="Zoom in"
              onClick={(e) => {
                e.stopPropagation();
                zoomBy(0.15);
              }}
              className="min-h-6 min-w-6 inline-flex items-center justify-center p-1 rounded-lg hover:bg-muted text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
              title="Zoom In (+15%)"
            >
              <ZoomIn className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
            <button
              type="button"
              aria-label="Fit entire diagram to screen"
              onClick={(e) => {
                e.stopPropagation();
                fitToScreen(2.5);
              }}
              className="min-h-6 min-w-6 inline-flex items-center justify-center p-1 rounded-lg hover:bg-muted text-muted-foreground hover:text-primary transition-colors cursor-pointer"
              title="Fit Entire Diagram to Screen"
            >
              <Maximize2 className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
            <button
              type="button"
              aria-label="Reset zoom to 100%"
              onClick={(e) => {
                e.stopPropagation();
                resetZoom(1.0, true);
              }}
              className="min-h-6 min-w-6 inline-flex items-center justify-center p-1 rounded-lg hover:bg-muted text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
              title="Reset to 100% (1:1 Natural Size)"
            >
              <RotateCcw className="h-3 w-3" aria-hidden="true" />
            </button>
            {minHeight !== expandedHeight && (
              <button
                type="button"
                aria-label={isExpanded ? "Collapse viewport height" : "Expand viewport height"}
                onClick={(e) => {
                  e.stopPropagation();
                  userInteractedRef.current = false;
                  setIsExpanded((prev) => !prev);
                  if (expandTimerRef.current !== null) {
                    clearTimeout(expandTimerRef.current);
                  }
                  expandTimerRef.current = setTimeout(() => {
                    expandTimerRef.current = null;
                    autoFitRef.current();
                  }, 220);
                }}
                className="min-h-6 min-w-6 inline-flex items-center justify-center p-1 rounded-lg hover:bg-muted text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                title={isExpanded ? "Collapse Viewport Height" : "Expand Viewport Height"}
              >
                {isExpanded ? (
                  <Shrink className="h-3.5 w-3.5" aria-hidden="true" />
                ) : (
                  <Expand className="h-3.5 w-3.5" aria-hidden="true" />
                )}
              </button>
            )}
            {allowFullscreen && (
              <button
                type="button"
                aria-label="Expand diagram to full screen"
                onClick={(e) => {
                  e.stopPropagation();
                  setIsFullscreen(true);
                }}
                className="min-h-6 min-w-6 inline-flex items-center justify-center p-1 rounded-lg hover:bg-muted text-muted-foreground hover:text-primary transition-colors cursor-pointer"
                title="Open Full Screen"
              >
                <Maximize className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            )}
          </div>
        )}

        {/* Floating Pan & Wheel Zoom Hint */}
        {!error && (
          <div className="absolute bottom-2 left-2 z-10 pointer-events-none flex items-center gap-1.5 px-2 py-0.5 rounded-md bg-background/80 backdrop-blur-xs border border-border/60 text-[9px] text-muted-foreground font-mono">
            <Move className="h-2.5 w-2.5 text-primary" aria-hidden="true" />
            <span>{wheelHintText}</span>
          </div>
        )}

        {/* Inline error notice (suppressed when parent card renders its own error fallback) */}
        {error && !hideErrorFallback && (
          <div role="alert" className="w-full p-4 text-center">
            <p className="text-xs text-destructive font-semibold">Unable to render diagram.</p>
          </div>
        )}

        {/* Always-mounted Diagram Canvas to prevent error-to-valid unmount races */}
        <div
          ref={diagramRef}
          className={cn(
            "transition-transform duration-75 ease-out flex items-center justify-center shrink-0",
            error && "hidden"
          )}
          style={{
            transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
            transformOrigin: "center center",
          }}
        />
      </div>

      {/* Native Top-Layer Full-Screen Diagram Modal (<dialog>) as sibling to avoid event bubbling */}
      {allowFullscreen && (
        <FullscreenDialog
          open={isFullscreen}
          onClose={() => setIsFullscreen(false)}
          title={title || "Diagram"}
        >
          <div className="flex-1 min-h-0 p-3 flex flex-col">
            <MermaidDiagram
              id={`${id || "dia"}-fullscreen`}
              code={code}
              darkMode={isDark}
              minHeight="100%"
              expandedHeight="100%"
              wheelZoom="always"
              allowFullscreen={false}
              className="flex-1 h-full border-0 bg-transparent rounded-none"
            />
          </div>
        </FullscreenDialog>
      )}
    </>
  );
}
