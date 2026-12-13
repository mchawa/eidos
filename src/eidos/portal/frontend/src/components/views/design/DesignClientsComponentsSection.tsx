import * as React from "react";
import { Laptop, Box, Sliders, FileText, Workflow } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { MermaidDiagram } from "@/components/ui/MermaidDiagram";
import { getSpecPathById, hasSpecBodyOrChunk } from "@/lib/specChunks";
import {
  formatDisplayTitle,
  hasRealTestBinding,
  humanizeToken,
  resolveEntityTitle,
} from "@/lib/presentation";
import { cn } from "@/lib/utils";
import type {
  SpecClient,
  SpecItem,
  SpecScreen,
  SpecUIComponent,
} from "@/types";
import { formatSlotValue, normalizeNamedItem } from "./designHelpers";

export interface DesignClientsSectionProps {
  clients: SpecClient[];
  screens: SpecScreen[];
  activeClient: SpecClient | undefined;
  activeDSTitle: string;
  labelIndex: Map<string, string>;
  onSelectClient: (id: string) => void;
  onInspectClient: (id: string) => void;
}

export function DesignClientsSection({
  clients,
  screens,
  activeClient,
  activeDSTitle,
  labelIndex,
  onSelectClient,
  onInspectClient,
}: DesignClientsSectionProps) {
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-bold text-foreground tracking-tight flex items-center gap-2">
          <Laptop className="h-4 w-4 text-indigo-400" />
          Client Applications
        </h3>
        <div className="flex items-center gap-2">
          <label
            htmlFor="designClientSelect"
            className="text-xs text-muted-foreground font-medium"
          >
            Select Client:
          </label>
          <select
            id="designClientSelect"
            value={activeClient?.id || ""}
            onChange={(e) => onSelectClient(e.target.value)}
            className="bg-card border border-border text-xs rounded-xl px-3 py-1.5 text-foreground focus:outline-none focus:ring-1 focus:ring-primary cursor-pointer"
          >
            {clients.map((c) => (
              <option key={c.id} value={c.id}>
                {formatDisplayTitle(c.title, c.id)}
              </option>
            ))}
          </select>
        </div>
      </div>

      {activeClient && (
        <Card id="activeClientDetails" className="p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5 flex-wrap">
              <h4 className="text-sm font-bold text-foreground">
                {formatDisplayTitle(activeClient.title, activeClient.id)}
              </h4>
              <Badge variant="outline" className="text-xs font-medium">
                {humanizeToken(activeClient.platform || activeClient.client_type || "Web")}
              </Badge>
              {activeClient.container && activeClient.container !== "N/A" && (
                <Badge variant="secondary" className="text-[11px]">
                  {resolveEntityTitle(activeClient.container, labelIndex)}
                </Badge>
              )}
            </div>
            <div className="flex items-center gap-2 text-xs">
              <span className="text-muted-foreground">Design System:</span>
              <span className="font-semibold text-primary">
                {activeClient.design_system
                  ? resolveEntityTitle(activeClient.design_system, labelIndex)
                  : activeDSTitle || "—"}
              </span>
            </div>
          </div>

          <p className="text-xs text-muted-foreground leading-relaxed">
            {activeClient.description || "Responsive client application surface."}
          </p>

          {/* Supported Screens & Capabilities */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-3 border-t border-border/60 text-xs">
            {(() => {
              const displayedClientScreens =
                activeClient.screens && activeClient.screens.length > 0
                  ? activeClient.screens
                  : screens.filter((s) => s.client === activeClient.id).map((s) => s.id);
              return (
                <div className="space-y-1.5">
                  <span className="text-[11px] font-bold text-foreground uppercase tracking-wider block">
                    Supported Screens ({displayedClientScreens.length})
                  </span>
                  <div className="flex flex-wrap gap-1.5">
                    {displayedClientScreens.map((scr, idx) => (
                      <span
                        key={idx}
                        className="px-2.5 py-0.5 rounded-lg bg-muted/40 border border-border/60 text-[11px] text-foreground"
                      >
                        {resolveEntityTitle(String(scr), labelIndex)}
                      </span>
                    ))}
                  </div>
                </div>
              );
            })()}

            <div className="space-y-1.5">
              <span className="text-[11px] font-bold text-foreground uppercase tracking-wider block">
                Capabilities ({activeClient.capabilities?.length || 0})
              </span>
              <div className="flex flex-wrap gap-1.5">
                {(activeClient.capabilities || []).map((cap, idx) => (
                  <span
                    key={idx}
                    className="px-2.5 py-0.5 rounded-lg bg-primary/10 border border-primary/20 text-[11px] text-primary font-medium"
                  >
                    {resolveEntityTitle(cap, labelIndex)}
                  </span>
                ))}
              </div>
            </div>
          </div>

          {hasSpecBodyOrChunk(activeClient.id, activeClient.body) && (
            <div className="pt-2 flex justify-end">
              <button
                type="button"
                onClick={() => onInspectClient(activeClient.id)}
                className="inline-flex items-center gap-1.5 text-xs text-primary hover:underline cursor-pointer font-medium"
              >
                <FileText className="h-3.5 w-3.5" />
                <span>Read Client Details</span>
              </button>
            </div>
          )}
        </Card>
      )}
    </div>
  );
}

export interface DesignComponentsSectionProps {
  uiComponents: SpecUIComponent[];
  specs: SpecItem[] | undefined;
  activeDSTitle: string;
  selectedVariantByComp: Record<string, string>;
  onSelectVariant: (compId: string, variantName: string) => void;
  onInspectComponent: (compId: string) => void;
  labelIndex: Map<string, string>;
}

export function DesignComponentsSection({
  uiComponents,
  specs,
  activeDSTitle,
  selectedVariantByComp,
  onSelectVariant,
  onInspectComponent,
  labelIndex,
}: DesignComponentsSectionProps) {
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-bold text-foreground tracking-tight flex items-center gap-2">
          <Box className="h-4 w-4 text-primary" />
          UI Components
        </h3>
        <span className="text-xs text-muted-foreground">
          {uiComponents.length} {uiComponents.length === 1 ? "component" : "components"}
          {activeDSTitle ? ` in ${activeDSTitle}` : ""}
        </span>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {uiComponents.map((comp) => {
          const normalizedVariants = (Array.isArray(comp.variants) ? comp.variants : []).map(normalizeNamedItem);
          const normalizedStates = (Array.isArray(comp.states) ? comp.states : []).map(normalizeNamedItem);
          const currentVariant =
            selectedVariantByComp[comp.id] ||
            normalizedVariants[0]?.name ||
            "default";
          const activeVariantObj = normalizedVariants.find((v) => v.name === currentVariant);
          const compTitle = formatDisplayTitle(comp.title, comp.id);

          return (
            <Card key={comp.id} className="p-4 space-y-3 flex flex-col justify-between">
              <div className="space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <h4 className="text-xs font-bold text-foreground">
                    {compTitle}
                  </h4>
                  <div className="flex items-center gap-1 shrink-0">
                    <Badge variant="outline" className="text-[10px]">
                      {humanizeToken(comp.category || comp.component_type || "Component")}
                    </Badge>
                    {Array.isArray(comp.invariants) && comp.invariants.length > 0 && (
                      <Badge variant="secondary" className="text-[10px]">
                        {comp.invariants.length} {comp.invariants.length === 1 ? "rule" : "rules"}
                      </Badge>
                    )}
                  </div>
                </div>

                <p className="text-[11px] text-muted-foreground line-clamp-2">
                  {comp.description || activeVariantObj?.description || "Reusable UI component."}
                </p>

                {/* Interactive Variants Selector */}
                {normalizedVariants.length > 0 && (
                  <div className="space-y-1.5 pt-2 border-t border-border/60">
                    <span className="text-[10px] font-bold text-foreground uppercase tracking-wider block">
                      Variants ({normalizedVariants.length})
                    </span>
                    <div className="flex flex-wrap gap-1">
                      {normalizedVariants.map((v, vIdx) => {
                        const isSelected = currentVariant === v.name;
                        return (
                          <button
                            key={`${v.name}-${vIdx}`}
                            type="button"
                            aria-pressed={isSelected}
                            onClick={() => onSelectVariant(comp.id, v.name)}
                            className={cn(
                              "px-2 py-0.5 rounded-lg text-[10px] transition-colors cursor-pointer",
                              isSelected
                                ? "bg-primary text-primary-foreground font-semibold"
                                : "bg-muted/40 text-muted-foreground hover:text-foreground"
                            )}
                          >
                            {humanizeToken(v.name)}
                          </button>
                        );
                      })}
                    </div>
                    {activeVariantObj?.description && (
                      <p className="text-[10px] text-muted-foreground italic bg-muted/20 p-1.5 rounded-md">
                        {activeVariantObj.description}
                      </p>
                    )}
                  </div>
                )}

                {/* States List */}
                {normalizedStates.length > 0 && (
                  <div className="space-y-1">
                    <span className="text-[10px] font-bold text-foreground uppercase tracking-wider block">
                      States
                    </span>
                    <div className="flex flex-wrap gap-1">
                      {normalizedStates.map((st, idx) => (
                        <div
                          key={`${st.name}-${idx}`}
                          className="px-2 py-0.5 rounded-md bg-muted/30 border border-border/60 text-[10px] text-muted-foreground max-w-full"
                        >
                          <span className="text-foreground font-semibold">
                            {humanizeToken(st.name)}
                          </span>
                          {st.description && (
                            <span className="ml-1 text-muted-foreground">
                              — {st.description}
                            </span>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>

              {/* Verification Footer */}
              <div className="pt-2 border-t border-border/60 flex items-center justify-between text-[10px]">
                {Array.isArray(comp.invariants) &&
                comp.invariants.some(
                  (inv) => typeof inv?.test_binding === "string" && hasRealTestBinding(inv.test_binding)
                ) ? (
                  <span className="text-emerald-500 font-medium">
                    Test Verified
                  </span>
                ) : (
                  <span className="text-muted-foreground">
                    {comp.design_system
                      ? resolveEntityTitle(
                          comp.design_system,
                          labelIndex,
                          undefined,
                          getSpecPathById(comp.id, specs)
                        )
                      : activeDSTitle || "—"}
                  </span>
                )}

                {hasSpecBodyOrChunk(comp.id, comp.body) && (
                  <button
                    type="button"
                    onClick={() => onInspectComponent(comp.id)}
                    className="text-primary hover:underline font-medium cursor-pointer"
                  >
                    Read Details →
                  </button>
                )}
              </div>
            </Card>
          );
        })}
      </div>
    </div>
  );
}

export interface DesignScreensSectionProps {
  screens: SpecScreen[];
  activeScreen: SpecScreen | undefined;
  darkMode?: boolean;
  initialSelectedNonce?: number;
  labelIndex: Map<string, string>;
  onSelectScreen: (id: string) => void;
  onInspectScreen: (id: string) => void;
}

export function DesignScreensSection({
  screens,
  activeScreen,
  darkMode,
  initialSelectedNonce,
  labelIndex,
  onSelectScreen,
  onInspectScreen,
}: DesignScreensSectionProps) {
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-bold text-foreground tracking-tight flex items-center gap-2">
          <Sliders className="h-4 w-4 text-emerald-400" />
          Screens &amp; States
        </h3>
        <span className="text-xs text-muted-foreground">
          {screens.length} {screens.length === 1 ? "screen" : "screens"}
        </span>
      </div>

      {/* Screen Pills Selector */}
      <div className="flex items-center gap-2 overflow-x-auto no-scrollbar pb-1">
        {screens.map((scr) => {
          const isSelected = scr.id === activeScreen?.id;
          return (
            <button
              key={scr.id}
              type="button"
              aria-pressed={isSelected}
              onClick={() => onSelectScreen(scr.id)}
              className={cn(
                "flex items-center gap-2 px-3 py-1.5 rounded-xl text-xs transition-all cursor-pointer whitespace-nowrap",
                isSelected
                  ? "bg-primary text-primary-foreground md-elevation-1 font-bold"
                  : "bg-card border border-border/70 text-muted-foreground hover:text-foreground"
              )}
            >
              <span>{formatDisplayTitle(scr.title, scr.id)}</span>
              <span
                className={cn(
                  "text-[10px] px-1.5 py-0.2 rounded-md",
                  isSelected
                    ? "bg-primary-foreground/15 text-primary-foreground"
                    : "bg-muted text-muted-foreground"
                )}
              >
                {scr.route || "/"}
              </span>
            </button>
          );
        })}
      </div>

      {/* Active Screen Details & State Flow */}
      {activeScreen && (
        <Card className="p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="space-y-1">
              <div className="flex items-center gap-2 flex-wrap">
                <h4 className="text-sm font-bold text-foreground">
                  {formatDisplayTitle(activeScreen.title, activeScreen.id)}
                </h4>
                <Badge variant="outline" className="text-xs text-emerald-400 border-emerald-400/30">
                  Route: {activeScreen.route || "/"}
                </Badge>
              </div>
            </div>
            <div className="flex items-center gap-2">
              {hasSpecBodyOrChunk(activeScreen.id, activeScreen.body) && (
                <button
                  type="button"
                  onClick={() => onInspectScreen(activeScreen.id)}
                  className="px-2.5 py-1 rounded-lg bg-muted/40 border border-border text-xs text-primary hover:underline cursor-pointer flex items-center gap-1 font-medium"
                >
                  <FileText className="h-3.5 w-3.5" />
                  <span>Inspect Screen Spec</span>
                </button>
              )}
            </div>
          </div>

          {/* Layout Regions & Components */}
          {activeScreen.slots &&
            typeof activeScreen.slots === "object" &&
            !Array.isArray(activeScreen.slots) &&
            Object.keys(activeScreen.slots).length > 0 && (
              <div className="space-y-2 pt-2 border-t border-border/60">
                <span className="text-[11px] font-bold text-foreground uppercase tracking-wider block">
                  Layout Regions &amp; Components
                </span>
                <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
                  {Object.entries(activeScreen.slots).map(([slot, compId]) => (
                    <div
                      key={slot}
                      className="p-2 rounded-lg bg-muted/20 border border-border/60 text-xs space-y-0.5"
                    >
                      <span className="text-[10px] text-muted-foreground block truncate">
                        {humanizeToken(slot)}
                      </span>
                      <span className="text-[11px] font-semibold text-primary block truncate">
                        {formatSlotValue(compId, labelIndex)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}

          {/* Screen States */}
          {Array.isArray(activeScreen.states) && activeScreen.states.length > 0 && (
            <div className="space-y-2 pt-2 border-t border-border/60">
              <span className="text-[11px] font-bold text-foreground uppercase tracking-wider block">
                Screen States ({activeScreen.states.length})
              </span>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2">
                {activeScreen.states.map((rawSt: any, idx) => {
                  const st = normalizeNamedItem(rawSt);
                  return (
                    <div
                      key={idx}
                      className="p-2.5 rounded-lg bg-muted/20 border border-border/60 text-xs space-y-0.5"
                    >
                      <span className="font-semibold text-foreground">
                        {humanizeToken(st.name)}
                      </span>
                      {st.description && (
                        <p className="text-[11px] text-muted-foreground line-clamp-2">
                          {st.description}
                        </p>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* State Flow Diagram */}
          {activeScreen.mermaid && (
            <div className="space-y-2 pt-2 border-t border-border/60">
              <div className="flex items-center justify-between">
                <span className="text-[11px] font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                  <Workflow className="h-3.5 w-3.5 text-primary" />
                  State Flow Diagram
                </span>
                <span className="text-[10px] text-muted-foreground">
                  Drag to pan • Scroll to zoom
                </span>
              </div>
              <MermaidDiagram
                id={`screen-${activeScreen.id}`}
                title={`${formatDisplayTitle(activeScreen.title, activeScreen.id)} — State Flow`}
                code={activeScreen.mermaid}
                darkMode={darkMode}
                minHeight="320px"
                expandedHeight="560px"
                resetFullscreenSignal={initialSelectedNonce}
              />
            </div>
          )}
        </Card>
      )}
    </div>
  );
}
