import * as React from "react";
import { Maximize, Maximize2, Minimize2, Move } from "lucide-react";
import { Card } from "@/components/ui/card";
import type { C4ConnectionHighlightResult } from "@/lib/c4Highlight";
import { humanizeToken } from "@/lib/presentation";
import { cn } from "@/lib/utils";
import type { HighlightOption } from "./c4NodeResolver";

export interface C4DiagramCanvasProps {
  containerRef: React.RefObject<HTMLDivElement | null>;
  diagramRef: React.RefObject<HTMLDivElement | null>;
  stageHandlers: React.HTMLAttributes<HTMLDivElement>;
  pan: { x: number; y: number };
  zoom: number;
  isFullPage: boolean;
  isExpanded: boolean;
  focusClickMode: boolean;
  highlightedNodeId: string;
  selectedHighlightOption: HighlightOption | null;
  connectionSummary: C4ConnectionHighlightResult | null;
  diagramError: string | null;
  onDiagramClick: (e: React.MouseEvent<HTMLDivElement>) => void;
  onInspectHighlightedEntity: () => void;
  onClearHighlight: () => void;
  onAutoFit: () => void;
  onEnterFullPage: () => void;
  onExitFullPage: () => void;
}

export function C4DiagramCanvas({
  containerRef,
  diagramRef,
  stageHandlers,
  pan,
  zoom,
  isFullPage,
  isExpanded,
  focusClickMode,
  highlightedNodeId,
  selectedHighlightOption,
  connectionSummary,
  diagramError,
  onDiagramClick,
  onInspectHighlightedEntity,
  onClearHighlight,
  onAutoFit,
  onEnterFullPage,
  onExitFullPage,
}: C4DiagramCanvasProps) {
  return (
    <Card
      id="c4DiagramContainer"
      ref={containerRef}
      {...stageHandlers}
      className={cn(
        "p-4 sm:p-6 flex items-center justify-center overflow-hidden overscroll-contain bg-card/60 relative select-none transition-all duration-200",
        isFullPage ? "flex-1 min-h-0" : isExpanded ? "h-[800px]" : "h-[580px]"
      )}
    >
      {/* Floating Connection Summary Pill */}
      {highlightedNodeId && connectionSummary && (
        <div
          data-c4-connection-pill="true"
          className="absolute top-3 left-3 z-20 flex flex-wrap items-center gap-2 px-3 py-1.5 rounded-xl bg-background/90 backdrop-blur-md border border-primary/35 shadow-sm text-xs"
          onMouseDown={(e) => e.stopPropagation()}
        >
          <span className="font-semibold text-foreground">
            {selectedHighlightOption?.label ||
              humanizeToken(highlightedNodeId.replace(/^(?:CNT|CMP|CTR|PER|EXT|mod|peer|ctr)_/i, ""))}
          </span>
          <span className="text-muted-foreground">•</span>
          <span className="text-emerald-500 font-medium">
            {connectionSummary.incomingCount} incoming
          </span>
          <span className="text-muted-foreground">•</span>
          <span className="text-indigo-400 font-medium">
            {connectionSummary.outgoingCount} outgoing
          </span>
          {selectedHighlightOption?.entityId && (
            <button
              type="button"
              onClick={onInspectHighlightedEntity}
              className="ml-1 px-2 py-0.5 rounded-md bg-primary/10 hover:bg-primary/20 text-primary font-medium text-[11px] cursor-pointer transition-colors"
            >
              Inspect
            </button>
          )}
          <button
            type="button"
            onClick={onClearHighlight}
            className="px-2 py-0.5 rounded-md bg-muted hover:bg-muted/80 text-muted-foreground hover:text-foreground font-medium text-[11px] cursor-pointer transition-colors"
          >
            Clear
          </button>
        </div>
      )}

      <div className="absolute bottom-3 left-3 z-20 pointer-events-none flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-background/80 backdrop-blur-md border border-border/80 text-[10px] text-muted-foreground">
        <Move className="h-3 w-3 text-primary" />
        <span>
          {focusClickMode
            ? "Click a node to highlight connections • Drag to pan • Scroll to zoom"
            : "Drag to pan • Scroll to zoom • Shift+Click node to focus connections"}
        </span>
      </div>

      <div
        className="absolute bottom-3 right-3 z-20 flex items-center gap-1.5"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <button
          type="button"
          onClick={onAutoFit}
          className="px-2.5 py-1 rounded-lg bg-background/80 hover:bg-background backdrop-blur-md border border-border/80 text-[11px] text-foreground font-medium flex items-center gap-1 cursor-pointer transition-colors shadow-xs"
          title={isFullPage ? "Fit All" : "Fit to View"}
        >
          <Maximize2 className="h-3 w-3 text-primary" />
          <span>{isFullPage ? "Fit All" : "Fit to View"}</span>
        </button>
        {isFullPage ? (
          <button
            type="button"
            onClick={onExitFullPage}
            className="px-2.5 py-1 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 text-[11px] font-medium flex items-center gap-1 cursor-pointer transition-colors shadow-xs"
            title="Exit Full Page"
          >
            <Minimize2 className="h-3 w-3" />
            <span>Exit Full Page</span>
          </button>
        ) : (
          <button
            type="button"
            data-c4-fullpage-trigger="true"
            onClick={onEnterFullPage}
            className="px-2.5 py-1 rounded-lg bg-background/80 hover:bg-background backdrop-blur-md border border-primary/30 text-[11px] text-primary font-medium flex items-center gap-1 cursor-pointer transition-colors shadow-xs"
            title="Open Full Page Diagram"
          >
            <Maximize className="h-3 w-3" />
            <span>Full Page</span>
          </button>
        )}
      </div>

      {diagramError && (
        <div
          role="alert"
          className="absolute inset-x-4 top-4 z-30 rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-400"
        >
          {diagramError}
        </div>
      )}

      <div
        id="c4ActiveDiagram"
        ref={diagramRef}
        onClick={onDiagramClick}
        style={{
          transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
          transformOrigin: "center center",
        }}
        className="transition-transform duration-75 ease-out flex items-center justify-center shrink-0"
      />
    </Card>
  );
}
