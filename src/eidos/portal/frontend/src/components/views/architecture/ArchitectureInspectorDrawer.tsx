import * as React from "react";
import {
  ChevronDown,
  ChevronRight,
  FileCode,
  GitFork,
  Layers,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { AsciiDocRenderer } from "@/components/ui/AsciiDocRenderer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EntityMemoriesStrip } from "@/components/ui/EntityMemoriesStrip";
import { Sheet } from "@/components/ui/sheet";
import { DrawerSpecDocumentSection, OpenInReaderButton } from "@/components/ui/SpecDrawerParts";
import {
  formatContainerType,
  formatDisplayTitle,
  formatProtocol,
  hasRealTestBinding,
  humanizeInvariantTitle,
  resolveEntityTitle,
} from "@/lib/presentation";
import { getSpecPathById, hasSpecBodyOrChunk } from "@/lib/specChunks";
import { cn } from "@/lib/utils";
import type { PortalData, SpecComponent, SpecContract, SpecInvariant } from "@/types";
import { ContractPillList } from "./ArchitectureCatalogCards";
import { extractContainerDepIds, sanitizeNodeSlug } from "./c4NodeResolver";

export interface ArchitectureInspectorDrawerProps {
  data: PortalData;
  labelIndex: Map<string, string>;
  inspectorOpen: boolean;
  inspectedComponent: SpecComponent | null;
  focusedSubComponentId: string | null;
  expandedSubSpecIds: Record<string, boolean>;
  inspectedContract: SpecContract | null;
  onInspectorOpenChange: (open: boolean) => void;
  onCloseInspector: () => void;
  onOpenInspector: (comp: SpecComponent, subCompId?: string | null) => void;
  onToggleSubSpecExpanded: (subKey: string) => void;
  onHighlightOnDiagram: (targetLevel: 2 | 3, mermaidNodeId: string, containerId?: string) => void;
  onDrillDownToContainer: (containerId: string) => void;
  onInspectContract: (ctr: SpecContract | null) => void;
  onClearSelectedComponent?: () => void;
}

export function ArchitectureInspectorDrawer({
  data,
  labelIndex,
  inspectorOpen,
  inspectedComponent,
  focusedSubComponentId,
  expandedSubSpecIds,
  inspectedContract,
  onInspectorOpenChange,
  onCloseInspector,
  onOpenInspector,
  onToggleSubSpecExpanded,
  onHighlightOnDiagram,
  onDrillDownToContainer,
  onInspectContract,
  onClearSelectedComponent,
}: ArchitectureInspectorDrawerProps) {
  return (
    <>
      {/* Container Inspector Sheet Drawer (id="c4InspectorDrawer") */}
      <Sheet
        open={inspectorOpen}
        onOpenChange={onInspectorOpenChange}
        title={
          inspectedComponent
            ? formatDisplayTitle(inspectedComponent.title, inspectedComponent.id)
            : "Container Details"
        }
        subtitle={
          inspectedComponent
            ? `${formatContainerType(inspectedComponent.container_type)}${
                inspectedComponent.tier_name ? ` • ${inspectedComponent.tier_name}` : ""
              }`
            : undefined
        }
      >
        <div id="c4InspectorDrawer" className="space-y-5">
          {inspectedComponent && (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap gap-2">
                  <Badge variant="primary">
                    {formatContainerType(inspectedComponent.container_type)}
                  </Badge>
                  {inspectedComponent.runtime && inspectedComponent.runtime !== "N/A" && (
                    <Badge variant="default">{inspectedComponent.runtime}</Badge>
                  )}
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    onHighlightOnDiagram(2, sanitizeNodeSlug(inspectedComponent.id))
                  }
                  className="h-7 text-[11px] gap-1.5"
                >
                  <GitFork className="h-3 w-3 text-primary" />
                  <span>Highlight on Diagram</span>
                </Button>
              </div>

              {(inspectedComponent.responsibility || inspectedComponent.summary) && (
                <div className="p-3.5 rounded-2xl bg-muted/20 border border-border/60 text-xs space-y-1">
                  <span className="text-[10px] font-bold text-muted-foreground uppercase tracking-wider block">
                    Responsibility
                  </span>
                  <p className="text-muted-foreground leading-relaxed">
                    {inspectedComponent.responsibility || inspectedComponent.summary}
                  </p>
                </div>
              )}

              {/* Focused Internal Component Full Specification */}
              {(() => {
                if (!focusedSubComponentId) return null;
                const focusedSub = (inspectedComponent.internal_components || []).find(
                  (sub) => sub.id === focusedSubComponentId
                );
                if (!focusedSub) return null;
                const focusedTitle = formatDisplayTitle(focusedSub.title, focusedSub.id);
                return (
                  <div
                    data-focused-component-section="true"
                    className="space-y-3 pt-1 pb-3 border-b border-border/60"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="space-y-0.5">
                        <span className="text-[10px] font-bold text-primary uppercase tracking-wider block">
                          Selected Component
                        </span>
                        <h3 className="text-sm font-bold text-foreground">{focusedTitle}</h3>
                      </div>
                      {focusedSub.id && (
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() =>
                              onHighlightOnDiagram(
                                3,
                                `mod_${sanitizeNodeSlug(focusedSub.id!)}`,
                                inspectedComponent.id
                              )
                            }
                            className="h-7 text-[11px] gap-1.5"
                          >
                            <GitFork className="h-3 w-3 text-primary" />
                            <span>Highlight on Diagram</span>
                          </Button>
                          <OpenInReaderButton
                            specId={focusedSub.id}
                            onBeforeNavigate={onCloseInspector}
                          />
                        </div>
                      )}
                    </div>
                    {focusedSub.responsibility && (
                      <p className="text-xs text-muted-foreground leading-relaxed">
                        {focusedSub.responsibility}
                      </p>
                    )}
                    <EntityMemoriesStrip
                      entityId={focusedSub.id}
                      memories={data.memories}
                      onBeforeNavigate={onCloseInspector}
                    />
                    <DrawerSpecDocumentSection
                      specId={focusedSub.id}
                      sourcePath={
                        focusedSub.spec_path ||
                        focusedSub.file_path ||
                        getSpecPathById(focusedSub.id, data.specs)
                      }
                      content={focusedSub.description}
                      title={focusedTitle}
                      heading="Full Specification"
                      iconClassName="text-purple-400"
                    />
                  </div>
                );
              })()}

              {/* Internal Components */}
              <div className="space-y-2">
                <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                  <Layers className="h-4 w-4 text-primary" />
                  Internal Components ({inspectedComponent.internal_components?.length || 0})
                </h4>
                <div className="space-y-2">
                  {(inspectedComponent.internal_components || []).map((sub, i) => {
                    const subKey = sub.id || String(i);
                    const subHasBody = hasSpecBodyOrChunk(sub.id, sub.description);
                    const isSubExpanded = Boolean(expandedSubSpecIds[subKey]);
                    return (
                      <div
                        key={subKey}
                        className={cn(
                          "p-3 rounded-xl border bg-muted/20 space-y-2 text-xs transition-all",
                          focusedSubComponentId && sub.id === focusedSubComponentId
                            ? "border-primary ring-2 ring-primary/30 bg-primary/5"
                            : "border-border/70"
                        )}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-bold text-foreground">
                            {formatDisplayTitle(sub.title, sub.id)}
                          </span>
                          <div className="flex items-center gap-1.5">
                            {subHasBody && sub.id !== focusedSubComponentId && (
                              <button
                                type="button"
                                onClick={() => onToggleSubSpecExpanded(subKey)}
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-muted hover:bg-muted/80 text-foreground border border-border/60 cursor-pointer transition-colors"
                              >
                                <ChevronDown
                                  className={cn(
                                    "h-3 w-3 transition-transform",
                                    isSubExpanded && "rotate-180"
                                  )}
                                />
                                <span>
                                  {isSubExpanded ? "Hide Specification" : "Full Specification"}
                                </span>
                              </button>
                            )}
                            {sub.id && (
                              <>
                                <button
                                  type="button"
                                  onClick={() =>
                                    onHighlightOnDiagram(
                                      3,
                                      `mod_${sanitizeNodeSlug(sub.id!)}`,
                                      inspectedComponent.id
                                    )
                                  }
                                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-muted hover:bg-muted/80 text-foreground border border-border/60 cursor-pointer transition-colors"
                                >
                                  <GitFork className="h-3 w-3 text-primary" />
                                  <span>Highlight on Diagram</span>
                                </button>
                                <OpenInReaderButton
                                  specId={sub.id}
                                  onBeforeNavigate={onCloseInspector}
                                  compact
                                />
                              </>
                            )}
                          </div>
                        </div>
                        <p className="text-muted-foreground">{sub.responsibility}</p>
                        {subHasBody && isSubExpanded && sub.id !== focusedSubComponentId && (
                          <div className="pt-2">
                            <AsciiDocRenderer
                              measure="full"
                              hideLeadingTitle={true}
                              specId={sub.id}
                              sourcePath={
                                sub.spec_path ||
                                sub.file_path ||
                                getSpecPathById(sub.id, data.specs)
                              }
                              content={sub.description || ""}
                            />
                          </div>
                        )}
                        {Array.isArray(sub.invariants) && sub.invariants.length > 0 && (
                          <div className="pt-1.5 border-t border-border/50 space-y-1">
                            <span className="text-[10px] font-bold text-emerald-400 uppercase tracking-wider flex items-center gap-1">
                              <ShieldCheck className="h-3 w-3" />
                              Verified Rules ({sub.invariants.length})
                            </span>
                            {sub.invariants.map((inv, idx) => (
                              <div
                                key={inv.id || idx}
                                className="p-2 rounded-lg bg-emerald-500/5 border border-emerald-500/20 text-[11px] space-y-0.5"
                              >
                                <div className="flex items-center justify-between gap-2">
                                  <span className="font-semibold text-emerald-400">
                                    {humanizeInvariantTitle(inv as SpecInvariant)}
                                  </span>
                                  {hasRealTestBinding(inv.test_binding) && (
                                    <span className="text-[10px] text-emerald-500 shrink-0">
                                      Test Verified
                                    </span>
                                  )}
                                </div>
                                <p className="text-muted-foreground">{inv.rule}</p>
                              </div>
                            ))}
                          </div>
                        )}
                        {Array.isArray(sub.decisions) && sub.decisions.length > 0 && (
                          <div className="pt-1.5 border-t border-border/50 space-y-1">
                            <span className="text-[10px] font-bold text-amber-500 uppercase tracking-wider flex items-center gap-1">
                              <Sparkles className="h-3 w-3" />
                              Design Decisions ({sub.decisions.length})
                            </span>
                            {sub.decisions.map((dec, idx) => (
                              <div
                                key={dec.id || idx}
                                className="p-2 rounded-lg bg-amber-500/5 border border-amber-500/20 text-[11px] space-y-0.5"
                              >
                                <span className="font-semibold text-foreground block">
                                  {formatDisplayTitle(dec.title, dec.id)}
                                </span>
                                <p className="text-muted-foreground">{dec.decision}</p>
                              </div>
                            ))}
                          </div>
                        )}
                        <EntityMemoriesStrip
                          entityId={sub.id}
                          memories={data.memories}
                          onBeforeNavigate={onCloseInspector}
                          compact
                          headingLevel="h5"
                        />
                      </div>
                    );
                  })}
                </div>
              </div>

              {/* Container Team Memories */}
              <EntityMemoriesStrip
                entityId={inspectedComponent.id}
                memories={data.memories}
                onBeforeNavigate={onCloseInspector}
              />

              {/* Container Rules */}
              {Array.isArray(inspectedComponent.invariants) && inspectedComponent.invariants.length > 0 && (
                <div className="space-y-2">
                  <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                    <ShieldCheck className="h-4 w-4 text-emerald-400" />
                    Container Rules ({inspectedComponent.invariants.length})
                  </h4>
                  <div className="space-y-2">
                    {inspectedComponent.invariants.map((inv, idx) => (
                      <div
                        key={inv.id || idx}
                        className="p-3 rounded-xl border border-emerald-500/30 bg-emerald-500/5 text-xs space-y-1"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold text-emerald-400">
                            {humanizeInvariantTitle(inv as SpecInvariant)}
                          </span>
                          {hasRealTestBinding(inv.test_binding) && (
                            <span className="text-[10px] text-emerald-500 shrink-0">
                              Test Verified
                            </span>
                          )}
                        </div>
                        <p className="text-muted-foreground leading-relaxed">{inv.rule}</p>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Dependencies & Contracts */}
              <div className="space-y-3">
                <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                  <FileCode className="h-4 w-4 text-indigo-400" />
                  Dependencies &amp; Interfaces
                </h4>
                <div className="p-3 rounded-xl border border-border/60 bg-muted/20 space-y-1.5 text-xs">
                  {(() => {
                    const outboundDepIds = extractContainerDepIds(
                      inspectedComponent.dependencies?.internal_containers as any
                    );
                    return (
                      <>
                        <div className="flex items-center justify-between">
                          <p className="font-semibold text-foreground">Depends On</p>
                          <span className="text-[10px] text-muted-foreground">
                            {outboundDepIds.length} containers
                          </span>
                        </div>
                        {outboundDepIds.length > 0 ? (
                          <div className="flex flex-wrap gap-1.5 pt-1">
                            {outboundDepIds.map((depId, idx) => {
                              const targetComp = data.components.find((c) => c.id === depId);
                              const depTitle = targetComp
                                ? formatDisplayTitle(targetComp.title, targetComp.id)
                                : resolveEntityTitle(depId, labelIndex);
                              return (
                                <button
                                  key={`${depId}-${idx}`}
                                  onClick={() => {
                                    if (targetComp) onOpenInspector(targetComp);
                                  }}
                                  className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md text-[11px] font-medium bg-primary/10 text-primary hover:bg-primary/20 transition-colors cursor-pointer"
                                  title={depTitle}
                                >
                                  <span>{depTitle}</span>
                                  <ChevronRight className="h-3 w-3" />
                                </button>
                              );
                            })}
                          </div>
                        ) : (
                          <p className="text-muted-foreground text-[11px] italic">
                            None (foundational container)
                          </p>
                        )}
                      </>
                    );
                  })()}
                </div>

                {/* Used By */}
                <div className="p-3 rounded-xl border border-border/60 bg-muted/20 space-y-1.5 text-xs">
                  {(() => {
                    const dependents = data.components.filter((c) =>
                      extractContainerDepIds(c.dependencies?.internal_containers as any).includes(
                        inspectedComponent.id
                      )
                    );
                    return (
                      <>
                        <div className="flex items-center justify-between">
                          <p className="font-semibold text-foreground">Used By</p>
                          <span className="text-[10px] text-muted-foreground">
                            {dependents.length} {dependents.length === 1 ? "consumer" : "consumers"}
                          </span>
                        </div>
                        {dependents.length > 0 ? (
                          <div className="flex flex-wrap gap-1.5 pt-1">
                            {dependents.map((dep) => {
                              const depTitle = formatDisplayTitle(dep.title, dep.id);
                              return (
                                <button
                                  key={dep.id}
                                  onClick={() => onOpenInspector(dep)}
                                  className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md text-[11px] font-medium bg-muted hover:bg-muted/80 text-foreground transition-colors cursor-pointer"
                                  title={depTitle}
                                >
                                  <span>{depTitle}</span>
                                  <ChevronRight className="h-3 w-3" />
                                </button>
                              );
                            })}
                          </div>
                        ) : (
                          <p className="text-muted-foreground text-[11px] italic">
                            No other containers depend on this one
                          </p>
                        )}
                      </>
                    );
                  })()}
                </div>

                {/* External Services */}
                {inspectedComponent.dependencies?.external_services &&
                  inspectedComponent.dependencies.external_services.length > 0 && (
                    <div className="p-3 rounded-xl border border-border/60 bg-muted/20 space-y-1.5 text-xs">
                      <p className="font-semibold text-foreground">External Services</p>
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        {(
                          inspectedComponent.dependencies.external_services as Array<
                            string | { name?: string; service?: string; relationship?: string }
                          >
                        ).map((ext, idx) => {
                          const extLabel =
                            typeof ext === "string"
                              ? ext
                              : ext?.relationship
                              ? `${ext?.name || ext?.service || ""} (${ext.relationship})`
                              : ext?.name || ext?.service || "";
                          return (
                            <span
                              key={idx}
                              className="px-2 py-0.5 rounded-md text-[11px] bg-muted text-muted-foreground border border-border/40"
                            >
                              {extLabel}
                            </span>
                          );
                        })}
                      </div>
                    </div>
                  )}

                {/* Interface Contracts */}
                <div className="grid grid-cols-2 gap-2 text-xs">
                  <ContractPillList
                    heading="Provides Interfaces"
                    contractRefs={inspectedComponent.contracts?.provides}
                    contracts={data.contracts}
                    labelIndex={labelIndex}
                    tone="emerald"
                    onInspectContract={(ctrObj) => {
                      onInspectContract(ctrObj);
                    }}
                  />
                  <ContractPillList
                    heading="Uses Interfaces"
                    contractRefs={inspectedComponent.contracts?.consumes}
                    contracts={data.contracts}
                    labelIndex={labelIndex}
                    tone="blue"
                    onInspectContract={(ctrObj) => {
                      onInspectContract(ctrObj);
                    }}
                  />
                </div>
              </div>

              {/* Architectural Decisions */}
              {Array.isArray(inspectedComponent.decisions) && inspectedComponent.decisions.length > 0 && (
                <div className="space-y-2">
                  <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                    <Sparkles className="h-4 w-4 text-amber-500" />
                    Architectural Decisions ({inspectedComponent.decisions.length})
                  </h4>
                  <div className="space-y-2">
                    {inspectedComponent.decisions.map((dec, i) => (
                      <div
                        key={i}
                        className="p-3 rounded-xl border border-border/70 bg-card text-xs space-y-1.5"
                      >
                        <span className="font-semibold text-foreground block">
                          {formatDisplayTitle(dec.title, dec.id)}
                        </span>
                        <p className="text-muted-foreground text-xs leading-relaxed">
                          {dec.decision}
                        </p>
                        {dec.rationale && (
                          <p className="text-[11px] text-muted-foreground/80 italic">
                            Why: {dec.rationale}
                          </p>
                        )}
                        {Array.isArray(dec.rejected_alternatives) && dec.rejected_alternatives.length > 0 && (
                          <div className="pt-1 text-[10px] text-muted-foreground">
                            <span className="font-semibold text-rose-400">
                              Alternatives Considered:{" "}
                            </span>
                            {dec.rejected_alternatives
                              .map((ra) => (typeof ra === "string" ? ra : ra?.option))
                              .filter(Boolean)
                              .join(", ")}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Full Documentation (escalates via OpenInReaderButton with { mode: "reader" }) */}
              <DrawerSpecDocumentSection
                specId={inspectedComponent.id}
                sourcePath={getSpecPathById(inspectedComponent.id, data.specs)}
                content={inspectedComponent.description}
                title={formatDisplayTitle(inspectedComponent.title, inspectedComponent.id)}
                heading="Full Specification"
                iconClassName="text-purple-400"
                className="pt-3 border-t border-border/60"
                headerAction={
                  <OpenInReaderButton
                    specId={inspectedComponent.id}
                    label="Open in Full Reader"
                    onBeforeNavigate={onCloseInspector}
                  />
                }
              />

              <div className="pt-2">
                <Button
                  variant="primary"
                  size="sm"
                  onClick={() => {
                    onCloseInspector();
                    onDrillDownToContainer(inspectedComponent.id);
                  }}
                  className="w-full"
                >
                  Explore Internal Components
                </Button>
              </div>
            </>
          )}
        </div>
      </Sheet>

      {/* Interface Contract Inspector Sheet */}
      <Sheet
        open={Boolean(inspectedContract)}
        onOpenChange={(open) => {
          if (!open) {
            onInspectContract(null);
            onClearSelectedComponent?.();
          }
        }}
        title={
          inspectedContract
            ? formatDisplayTitle(inspectedContract.title, inspectedContract.id)
            : "Interface Contract"
        }
        subtitle={
          inspectedContract
            ? formatProtocol(inspectedContract.protocol, inspectedContract.custom_protocol)
            : undefined
        }
        maxWidth="4xl"
      >
        {inspectedContract && (
          <div className="space-y-4 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="primary">
                {formatProtocol(inspectedContract.protocol, inspectedContract.custom_protocol)}
              </Badge>
              {inspectedContract.container && inspectedContract.container !== "N/A" && (
                <button
                  type="button"
                  onClick={() => {
                    const cnt = data.components.find((c) => c.id === inspectedContract.container);
                    onInspectContract(null);
                    if (cnt) onOpenInspector(cnt);
                  }}
                  className="text-xs font-medium px-2.5 py-0.5 rounded-md bg-primary/10 text-primary border border-primary/20 hover:bg-primary/20 cursor-pointer"
                >
                  Provided by {resolveEntityTitle(inspectedContract.container, labelIndex)}
                </button>
              )}
            </div>
            <DrawerSpecDocumentSection
              specId={inspectedContract.id}
              sourcePath={getSpecPathById(inspectedContract.id, data.specs)}
              content={inspectedContract.description}
              title={formatDisplayTitle(inspectedContract.title, inspectedContract.id)}
              heading="Contract Specification"
              headerAction={
                <OpenInReaderButton
                  specId={inspectedContract.id}
                  onBeforeNavigate={() => {
                    onInspectContract(null);
                    onClearSelectedComponent?.();
                  }}
                />
              }
            />
          </div>
        )}
      </Sheet>
    </>
  );
}
