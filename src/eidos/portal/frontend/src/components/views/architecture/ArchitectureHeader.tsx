import * as React from "react";
import {
  ArrowUp,
  ChevronRight,
  Crosshair,
  Expand,
  GitFork,
  Maximize,
  Maximize2,
  Minimize2,
  RotateCcw,
  Shrink,
  Sparkles,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import type { HighlightDirection } from "@/lib/c4Highlight";
import { formatDisplayTitle, resolvePrecomputedTitle } from "@/lib/presentation";
import { cn } from "@/lib/utils";
import type { ShadowBoundaryViolation, SpecComponent } from "@/types";
import { getTierStyle, type HighlightOption } from "./c4NodeResolver";

export interface ArchitectureHeaderProps {
  level: 1 | 2 | 3;
  components: SpecComponent[];
  selectedContainerId: string;
  selectedContainerTitle: string;
  activeTiers: Array<{ id: string; name: string }>;
  labelIndex: Map<string, string>;
  onSelectLevel: (level: 1 | 2 | 3) => void;
  onSelectContainer: (containerId: string) => void;
  highlight: {
    options: HighlightOption[];
    selectedNodeId: string;
    direction: HighlightDirection;
    focusClickMode: boolean;
    onSelectNode: (nodeId: string) => void;
    onChangeDirection: (direction: HighlightDirection) => void;
    onToggleFocusClickMode: () => void;
  };
  heatmap: {
    enabled: boolean;
    hasMetrics: boolean;
    shadowBoundaryViolations: ShadowBoundaryViolation[];
    onToggle: () => void;
  };
  viewport: {
    zoom: number;
    isExpanded: boolean;
    isFullPage: boolean;
    onZoomOut: () => void;
    onZoomIn: () => void;
    onAutoFit: () => void;
    onResetZoom: () => void;
    onToggleExpand: () => void;
    onEnterFullPage: () => void;
    onExitFullPage: () => void;
  };
}

export function ArchitectureHeader({
  level,
  components,
  selectedContainerId,
  selectedContainerTitle,
  activeTiers,
  labelIndex,
  onSelectLevel,
  onSelectContainer,
  highlight,
  heatmap,
  viewport,
}: ArchitectureHeaderProps) {
  return (
    <>
      {/* Top Toolbar / Controls */}
      <div className="flex flex-wrap items-center justify-between gap-2.5 p-3 sm:p-4 rounded-2xl bg-card border border-border md-elevation-1 shrink-0">
        {/* Architecture Zoom Level Switcher */}
        <div
          id="c4LevelSwitcher"
          className="flex items-center gap-1.5 bg-muted/60 p-1 rounded-full border border-border/60"
        >
          <button
            id="btnC4Level1"
            onClick={() => onSelectLevel(1)}
            className={`px-3 py-1 text-xs font-medium rounded-full transition-all cursor-pointer ${
              level === 1
                ? "bg-primary text-primary-foreground md-elevation-1 font-semibold"
                : "text-muted-foreground hover:text-foreground"
            }`}
          >
            System Context
          </button>
          <button
            id="btnC4Level2"
            onClick={() => onSelectLevel(2)}
            className={`px-3 py-1 text-xs font-medium rounded-full transition-all cursor-pointer ${
              level === 2
                ? "bg-primary text-primary-foreground md-elevation-1 font-semibold"
                : "text-muted-foreground hover:text-foreground"
            }`}
          >
            Containers
          </button>
          <button
            id="btnC4Level3"
            onClick={() => onSelectLevel(3)}
            className={`px-3 py-1 text-xs font-medium rounded-full transition-all cursor-pointer ${
              level === 3
                ? "bg-primary text-primary-foreground md-elevation-1 font-semibold"
                : "text-muted-foreground hover:text-foreground"
            }`}
          >
            Components
          </button>
        </div>

        {/* Containers Breadcrumbs */}
        {level === 2 && (
          <div id="c4Breadcrumbs" className="flex items-center gap-2 text-xs">
            <button
              onClick={() => onSelectLevel(1)}
              className="p-1 rounded-lg bg-muted/60 text-muted-foreground hover:text-foreground flex items-center gap-1 px-2 cursor-pointer transition-colors"
              title="Return to System Context"
            >
              <ArrowUp className="h-3 w-3" />
              <span>System Context</span>
            </button>
            <ChevronRight className="h-3.5 w-3.5 text-muted-foreground" />
            <span className="font-semibold text-primary text-xs">Containers</span>
          </div>
        )}

        {/* Components Breadcrumbs and selector */}
        {level === 3 && (
          <div id="c4Breadcrumbs" className="flex items-center gap-2 text-xs min-w-0">
            <button
              onClick={() => onSelectLevel(1)}
              className="p-1 rounded-lg bg-muted/60 text-muted-foreground hover:text-foreground flex items-center gap-1 px-2 cursor-pointer transition-colors shrink-0"
              title="Return to System Context"
            >
              <span>System Context</span>
            </button>
            <ChevronRight className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
            <button
              id="btnC4LevelUp"
              onClick={() => onSelectLevel(2)}
              className="p-1 rounded-lg bg-muted/60 text-muted-foreground hover:text-foreground flex items-center gap-1 px-2 cursor-pointer transition-colors shrink-0"
              title="Return to Containers"
            >
              <ArrowUp className="h-3 w-3" />
              <span>Containers</span>
            </button>
            <ChevronRight className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
            <select
              id="c4ContainerSelect"
              value={selectedContainerId}
              onChange={(e) => onSelectContainer(e.target.value)}
              className="bg-card border border-border text-xs rounded-lg px-2.5 py-1 text-foreground focus:outline-none focus:ring-1 focus:ring-primary max-w-[200px] sm:max-w-[280px] md:max-w-[340px] truncate"
            >
              {components.map((c) => (
                <option key={c.id} value={c.id}>
                  {formatDisplayTitle(c.title, c.id)}
                </option>
              ))}
            </select>
          </div>
        )}

        {/* Component & Connection Highlight Controls */}
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="flex items-center gap-1 bg-muted/50 px-2 py-1 rounded-xl border border-border/60">
            <GitFork className="h-3.5 w-3.5 text-primary shrink-0" />
            <select
              id="c4HighlightSelect"
              aria-label="Highlight component connections"
              value={highlight.selectedNodeId}
              onChange={(e) => highlight.onSelectNode(e.target.value)}
              className="bg-transparent text-xs text-foreground focus:outline-none max-w-[190px] truncate cursor-pointer"
            >
              <option value="">Highlight connections...</option>
              {highlight.options.map((opt) => (
                <option key={opt.nodeId} value={opt.nodeId}>
                  {opt.label}
                </option>
              ))}
            </select>
            {highlight.selectedNodeId && (
              <button
                type="button"
                onClick={() => highlight.onSelectNode("")}
                className="p-0.5 rounded hover:bg-card text-muted-foreground hover:text-foreground cursor-pointer"
                title="Clear connection highlight"
                aria-label="Clear connection highlight"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          {highlight.selectedNodeId && (
            <div
              className="flex items-center gap-0.5 bg-muted/60 p-0.5 rounded-full border border-border/60"
              role="group"
              aria-label="Connection direction filter"
            >
              {(
                [
                  { key: "all", label: "All" },
                  { key: "incoming", label: "Incoming" },
                  { key: "outgoing", label: "Outgoing" },
                ] as const
              ).map((dir) => (
                <button
                  key={dir.key}
                  type="button"
                  onClick={() => highlight.onChangeDirection(dir.key)}
                  className={cn(
                    "px-2 py-0.5 text-[11px] font-medium rounded-full transition-colors cursor-pointer",
                    highlight.direction === dir.key
                      ? "bg-primary text-primary-foreground font-semibold"
                      : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  {dir.label}
                </button>
              ))}
            </div>
          )}

          <button
            id="btnC4FocusMode"
            type="button"
            aria-pressed={highlight.focusClickMode}
            onClick={highlight.onToggleFocusClickMode}
            className={cn(
              "px-2.5 py-1 rounded-xl text-xs font-medium border flex items-center gap-1.5 transition-colors cursor-pointer",
              highlight.focusClickMode
                ? "bg-primary/15 text-primary border-primary/40 font-semibold"
                : "bg-muted/50 text-muted-foreground hover:text-foreground border-border/60"
            )}
            title="Click any diagram node to highlight its incoming and outgoing connections (or Shift+Click anytime)"
          >
            <Crosshair className="h-3.5 w-3.5" />
            <span>Focus Connections</span>
          </button>

          {level > 1 && (
            <button
              id="c4HeatmapToggle"
              type="button"
              aria-pressed={heatmap.enabled}
              disabled={!heatmap.hasMetrics}
              onClick={heatmap.onToggle}
              className={cn(
                "px-2.5 py-1 rounded-xl text-xs font-medium border flex items-center gap-1.5 transition-colors",
                !heatmap.hasMetrics
                  ? "bg-muted/30 text-muted-foreground/60 border-border/40 cursor-not-allowed"
                  : heatmap.enabled
                  ? "bg-rose-500/15 text-rose-500 border-rose-500/40 font-semibold cursor-pointer"
                  : "bg-muted/50 text-muted-foreground hover:text-foreground border-border/60 cursor-pointer"
              )}
              title={
                !heatmap.hasMetrics
                  ? "Risk heatmap requires indexed component metrics"
                  : "Overlay advisory governance risk heatmap onto diagram nodes"
              }
            >
              <Sparkles className="h-3.5 w-3.5" />
              <span>Risk Heatmap</span>
            </button>
          )}
        </div>

        {/* Zoom, Fit & Full Page Controls */}
        <div className="flex items-center gap-1.5">
          <div className="flex items-center gap-1 bg-muted/60 p-1 rounded-full border border-border/60">
            <button
              type="button"
              onClick={viewport.onZoomOut}
              className="p-1.5 rounded-full hover:bg-card text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
              title="Zoom Out"
            >
              <ZoomOut className="h-4 w-4" />
            </button>
            <span className="text-[11px] font-mono px-2 text-muted-foreground select-none font-semibold min-w-[42px] text-center">
              {Math.round(viewport.zoom * 100)}%
            </span>
            <button
              type="button"
              onClick={viewport.onZoomIn}
              className="p-1.5 rounded-full hover:bg-card text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
              title="Zoom In"
            >
              <ZoomIn className="h-4 w-4" />
            </button>
            <button
              type="button"
              onClick={viewport.onAutoFit}
              className="p-1.5 rounded-full hover:bg-card text-muted-foreground hover:text-primary transition-colors cursor-pointer"
              title={viewport.isFullPage ? "Fit All" : "Fit Diagram to Screen"}
            >
              <Maximize2 className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={viewport.onResetZoom}
              className="px-2 py-1 rounded-full hover:bg-card text-[11px] font-medium text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
              title="Reset Zoom to 100%"
            >
              {viewport.isFullPage ? "100%" : <RotateCcw className="h-3.5 w-3.5" />}
            </button>
            {!viewport.isFullPage && (
              <button
                type="button"
                onClick={viewport.onToggleExpand}
                className="p-1.5 rounded-full hover:bg-card text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                title={viewport.isExpanded ? "Collapse Diagram Height" : "Expand Diagram Height"}
              >
                {viewport.isExpanded ? <Shrink className="h-3.5 w-3.5" /> : <Expand className="h-3.5 w-3.5" />}
              </button>
            )}
          </div>

          {viewport.isFullPage ? (
            <button
              id="btnC4ExitFullPage"
              type="button"
              onClick={viewport.onExitFullPage}
              className="px-3 py-1.5 rounded-xl bg-primary text-primary-foreground hover:bg-primary/90 text-xs font-semibold flex items-center gap-1.5 cursor-pointer transition-colors shadow-xs"
              aria-label="Exit Full Page diagram view"
            >
              <Minimize2 className="h-3.5 w-3.5" />
              <span>Exit Full Page</span>
            </button>
          ) : (
            <button
              id="btnC4FullPage"
              type="button"
              aria-expanded={viewport.isFullPage}
              aria-label="Open diagram in Full Page view"
              onClick={viewport.onEnterFullPage}
              className="px-3 py-1.5 rounded-xl bg-primary/10 hover:bg-primary/20 text-primary border border-primary/25 text-xs font-semibold flex items-center gap-1.5 cursor-pointer transition-colors"
              title="Open enlarged Full Page diagram view"
            >
              <Maximize className="h-3.5 w-3.5" />
              <span>Full Page</span>
            </button>
          )}
        </div>
      </div>

      {/* View Level Indicator & Tier Legend */}
      <div className="flex flex-wrap items-center justify-between gap-3 px-1 shrink-0">
        {level === 2 && activeTiers.length > 0 && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-semibold text-muted-foreground uppercase tracking-wider">
              Layers:
            </span>
            {activeTiers.map((tier) => {
              const style = getTierStyle(tier.id);
              return (
                <span
                  key={tier.id}
                  className={cn(
                    "inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium border",
                    style.bg,
                    style.text,
                    style.border
                  )}
                >
                  <span className={cn("w-1.5 h-1.5 rounded-full", style.dot)} />
                  {tier.name}
                </span>
              );
            })}
          </div>
        )}
        <div className="ml-auto flex flex-wrap items-center gap-3">
          {heatmap.enabled && level > 1 && heatmap.hasMetrics && (
            <div
              id="c4HeatmapLegend"
              role="note"
              aria-label="Governance risk heatmap legend"
              className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground"
            >
              <span className="font-semibold uppercase tracking-wider">Risk:</span>
              <span className="inline-flex items-center gap-1">
                <span className="w-2 h-2 rounded-full bg-emerald-500" />
                Low (&lt;35)
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="w-2 h-2 rounded-full bg-amber-500" />
                Medium (35–64)
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="w-2 h-2 rounded-full bg-rose-500" />
                High (65+)
              </span>
            </div>
          )}
          <span className="text-xs text-muted-foreground hidden sm:inline">
            {level === 1
              ? "System Context"
              : level === 2
              ? "Container Overview"
              : `Inside ${selectedContainerTitle}`}
          </span>
        </div>
      </div>

      {/* Advisory Shadow Boundary Violations Banner (human-readable titles only) */}
      {heatmap.shadowBoundaryViolations.length > 0 && level > 1 && (
        <div
          id="c4ShadowBoundariesPanel"
          role="region"
          aria-label="Advisory Shadow Boundary Violations"
          className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs space-y-1.5 shrink-0"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-foreground">
              Advisory Shadow Boundary Coupling ({heatmap.shadowBoundaryViolations.length})
            </span>
            <span className="text-[11px] text-muted-foreground">
              Mutually isolated areas changing together without static imports
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            {heatmap.shadowBoundaryViolations.slice(0, 4).map((sv, idx) => {
              const titleA = resolvePrecomputedTitle(
                sv.container_a_title,
                sv.container_a,
                labelIndex,
                "Area"
              );
              const titleB = resolvePrecomputedTitle(
                sv.container_b_title,
                sv.container_b,
                labelIndex,
                "Area"
              );
              return (
                <span
                  key={`${sv.container_a}-${sv.container_b}-${idx}`}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-background/80 border border-amber-500/25 text-foreground"
                >
                  <span className="font-medium">{titleA}</span>
                  <span className="text-muted-foreground">↔</span>
                  <span className="font-medium">{titleB}</span>
                  <span className="text-[11px] text-muted-foreground">
                    ({sv.support}× • {Math.round(sv.confidence * 100)}%)
                  </span>
                </span>
              );
            })}
          </div>
        </div>
      )}
    </>
  );
}
