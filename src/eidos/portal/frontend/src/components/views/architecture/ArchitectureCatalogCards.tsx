import * as React from "react";
import { Box, ChevronRight, Crosshair, FileCode, Sparkles } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import {
  formatContainerType,
  formatDisplayTitle,
  formatProtocol,
  resolveEntityTitle,
} from "@/lib/presentation";
import { requestSpecNavigation } from "@/lib/specNav";
import { cn } from "@/lib/utils";
import type { PortalData, SpecComponent, SpecContract } from "@/types";
import {
  extractContainerDepIds,
  getTierStyle,
  type BlastRadiusReport,
} from "./c4NodeResolver";

export interface ContractPillListProps {
  heading: string;
  contractRefs?: string[];
  contracts?: SpecContract[];
  labelIndex: Map<string, string>;
  tone: "emerald" | "blue";
  onInspectContract: (ctr: SpecContract) => void;
}

export function ContractPillList({
  heading,
  contractRefs,
  contracts,
  labelIndex,
  tone,
  onInspectContract,
}: ContractPillListProps) {
  const list = Array.isArray(contractRefs) ? contractRefs : [];
  return (
    <div className="p-3 rounded-xl border border-border/60 bg-muted/20 space-y-1">
      <p className="font-semibold text-foreground">{heading}</p>
      <div className="flex flex-wrap gap-1">
        {list.length > 0 ? (
          list.map((cid, idx) => {
            const ctrId = String(cid).split("(")[0].trim();
            const ctrObj = (contracts || []).find((ct) => ct.id === ctrId);
            const ctrTitle = ctrObj
              ? formatDisplayTitle(ctrObj.title, ctrObj.id)
              : resolveEntityTitle(ctrId, labelIndex);
            return (
              <button
                key={idx}
                type="button"
                onClick={() => {
                  if (ctrObj) {
                    onInspectContract(ctrObj);
                  } else {
                    requestSpecNavigation(ctrId);
                  }
                }}
                className={cn(
                  "text-[11px] font-medium px-2 py-0.5 rounded border cursor-pointer",
                  tone === "emerald"
                    ? "bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-400 border-emerald-500/20"
                    : "bg-blue-500/10 hover:bg-blue-500/20 text-blue-400 border-blue-500/20"
                )}
              >
                {ctrTitle}
              </button>
            );
          })
        ) : (
          <span className="text-muted-foreground text-[11px]">None</span>
        )}
      </div>
    </div>
  );
}

export interface ArchitectureCatalogCardsProps {
  data: PortalData;
  labelIndex: Map<string, string>;
  blastTargetId: string;
  blastRadiusReport: BlastRadiusReport | null;
  onSelectBlastTarget: (targetId: string) => void;
  onClearBlastTarget: () => void;
  onDrillDownToContainer: (containerId: string) => void;
  onOpenInspector: (comp: SpecComponent) => void;
  onInspectContract: (ctr: SpecContract) => void;
}

export function ArchitectureCatalogCards({
  data,
  labelIndex,
  blastTargetId,
  blastRadiusReport,
  onSelectBlastTarget,
  onClearBlastTarget,
  onDrillDownToContainer,
  onOpenInspector,
  onInspectContract,
}: ArchitectureCatalogCardsProps) {
  return (
    <>
      {/* Client-Side Blast Radius Simulator Panel */}
      <Card className="p-4 rounded-2xl bg-card border border-border/80 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Crosshair className="h-4 w-4 text-rose-400" />
            <h4 className="text-xs font-bold text-foreground uppercase tracking-wider">
              Interactive Blast Radius Simulator
            </h4>
          </div>
          <div className="flex items-center gap-2">
            <select
              value={blastTargetId}
              onChange={(e) => onSelectBlastTarget(e.target.value)}
              className="bg-muted/50 border border-border text-xs rounded-xl px-3 py-1.5 text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
            >
              <option value="">Select a container or component to inspect impact...</option>
              {data.components.map((c) => (
                <option key={c.id} value={c.id}>
                  {formatDisplayTitle(c.title, c.id)}
                </option>
              ))}
              {data.components.flatMap((c) =>
                (c.internal_components || []).map((ic) => (
                  <option key={`${c.id}-${ic.id}`} value={ic.id}>
                    ↳ {formatDisplayTitle(ic.title, ic.id)}
                  </option>
                ))
              )}
            </select>
            {blastTargetId && (
              <button
                type="button"
                onClick={onClearBlastTarget}
                className="px-2.5 py-1 rounded-xl text-xs font-medium bg-muted hover:bg-muted/80 text-muted-foreground hover:text-foreground cursor-pointer"
              >
                Clear
              </button>
            )}
          </div>
        </div>

        {blastRadiusReport && (
          <div className="space-y-2.5 pt-2 border-t border-border/60 text-xs">
            <div className="flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2.5 w-2.5 rounded-full bg-blue-500 shadow-[0_0_6px_rgba(59,130,246,0.9)]" />
                Selected ({resolveEntityTitle(blastRadiusReport.targetId, labelIndex)})
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2.5 w-2.5 rounded-full bg-rose-500 shadow-[0_0_6px_rgba(244,63,94,0.85)]" />
                Direct Impact ({blastRadiusReport.hop1.size})
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2.5 w-2.5 rounded-full border border-dashed border-amber-400 bg-amber-500/30" />
                Indirect Impact ({blastRadiusReport.hop2.size})
              </span>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div className="p-3 rounded-xl bg-muted/20 border border-border/60 space-y-1.5">
                <span className="text-[10px] font-bold text-muted-foreground uppercase tracking-wider block">
                  Used By ({blastRadiusReport.upstream1.length + blastRadiusReport.upstream2.length})
                </span>
                <div className="flex flex-wrap gap-1.5">
                  {blastRadiusReport.upstream1.map((id) => (
                    <button
                      key={id}
                      type="button"
                      onClick={() => requestSpecNavigation(id)}
                      className="px-2 py-0.5 rounded bg-rose-500/15 hover:bg-rose-500/25 text-rose-400 border border-rose-500/30 text-[11px] font-medium cursor-pointer"
                      title="Direct Impact"
                    >
                      {resolveEntityTitle(id, labelIndex)}
                    </button>
                  ))}
                  {blastRadiusReport.upstream2.map((id) => (
                    <button
                      key={id}
                      type="button"
                      onClick={() => requestSpecNavigation(id)}
                      className="px-2 py-0.5 rounded bg-amber-500/10 hover:bg-amber-500/20 text-amber-400 border border-dashed border-amber-500/30 text-[11px] font-medium cursor-pointer"
                      title="Indirect Impact"
                    >
                      {resolveEntityTitle(id, labelIndex)}
                    </button>
                  ))}
                  {blastRadiusReport.upstream1.length + blastRadiusReport.upstream2.length === 0 && (
                    <span className="text-muted-foreground italic text-[11px]">None</span>
                  )}
                </div>
              </div>
              <div className="p-3 rounded-xl bg-muted/20 border border-border/60 space-y-1.5">
                <span className="text-[10px] font-bold text-muted-foreground uppercase tracking-wider block">
                  Depends On ({blastRadiusReport.downstream1.length + blastRadiusReport.downstream2.length})
                </span>
                <div className="flex flex-wrap gap-1.5">
                  {blastRadiusReport.downstream1.map((id) => (
                    <button
                      key={id}
                      type="button"
                      onClick={() => requestSpecNavigation(id)}
                      className="px-2 py-0.5 rounded bg-rose-500/15 hover:bg-rose-500/25 text-rose-400 border border-rose-500/30 text-[11px] font-medium cursor-pointer"
                      title="Direct Dependency"
                    >
                      {resolveEntityTitle(id, labelIndex)}
                    </button>
                  ))}
                  {blastRadiusReport.downstream2.map((id) => (
                    <button
                      key={id}
                      type="button"
                      onClick={() => requestSpecNavigation(id)}
                      className="px-2 py-0.5 rounded bg-blue-500/10 hover:bg-blue-500/20 text-blue-400 border border-dashed border-blue-500/30 text-[11px] font-medium cursor-pointer"
                      title="Indirect Dependency"
                    >
                      {resolveEntityTitle(id, labelIndex)}
                    </button>
                  ))}
                  {blastRadiusReport.downstream1.length + blastRadiusReport.downstream2.length === 0 && (
                    <span className="text-muted-foreground italic text-[11px]">None</span>
                  )}
                </div>
              </div>
            </div>
          </div>
        )}
      </Card>

      {/* Container Cards List */}
      <div className="pt-12 mt-10 border-t-2 border-border/80 space-y-6">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-2">
          <div className="space-y-1">
            <h3 className="text-xl sm:text-2xl font-extrabold text-foreground tracking-tight flex items-center gap-3">
              <Box className="h-6 w-6 text-primary shrink-0" />
              <span>System Containers</span>
              <Badge variant="outline" className="text-xs px-2 py-0.5">
                {data.components.length} Containers
              </Badge>
            </h3>
            <p className="text-sm text-muted-foreground">
              Applications, services, and packages that make up the system
            </p>
          </div>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
          {data.components.map((comp) => {
            const inboundDeps = data.components.filter((c) =>
              extractContainerDepIds(c.dependencies?.internal_containers as any).includes(comp.id)
            );
            const outboundDeps = extractContainerDepIds(
              comp.dependencies?.internal_containers as any
            );
            const compTitle = formatDisplayTitle(comp.title, comp.id);
            const domainTitle =
              comp.domain && comp.domain !== "N/A"
                ? resolveEntityTitle(comp.domain, labelIndex)
                : "";
            return (
              <Card
                key={comp.id}
                className="hover:border-primary/50 transition-all p-5 space-y-3.5 group flex flex-col justify-between border border-border/80 bg-card rounded-2xl"
              >
                <div className="space-y-2.5">
                  <div className="flex items-center justify-between gap-1.5 flex-wrap">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      {comp.tier &&
                        (() => {
                          const style = getTierStyle(comp.tier);
                          return (
                            <span
                              className={cn(
                                "text-[10px] px-2 py-0.5 rounded-full font-semibold border",
                                style.bg,
                                style.text,
                                style.border
                              )}
                            >
                              {comp.tier_name || formatContainerType(comp.container_type)}
                            </span>
                          );
                        })()}
                      <Badge variant="outline">{formatContainerType(comp.container_type)}</Badge>
                    </div>
                  </div>
                  <h4 className="text-sm font-bold text-foreground group-hover:text-primary transition-colors">
                    {compTitle}
                  </h4>
                  {domainTitle && (
                    <div className="flex items-center gap-2 text-xs text-muted-foreground">
                      <span className="px-2 py-0.5 rounded bg-muted text-[11px] text-muted-foreground font-medium">
                        {domainTitle}
                      </span>
                    </div>
                  )}
                  <p className="text-xs text-muted-foreground line-clamp-2 leading-relaxed">
                    {comp.responsibility || comp.summary || "Core system container"}
                  </p>
                  <div className="flex items-center gap-2 pt-1 text-[11px] text-muted-foreground">
                    <span className="bg-muted/50 px-2 py-0.5 rounded border border-border/40">
                      {outboundDeps.length}{" "}
                      {outboundDeps.length === 1 ? "dependency" : "dependencies"}
                    </span>
                    <span>•</span>
                    <span className="bg-muted/50 px-2 py-0.5 rounded border border-border/40">
                      {inboundDeps.length} {inboundDeps.length === 1 ? "dependent" : "dependents"}
                    </span>
                  </div>
                </div>
                <div className="pt-3.5 flex items-center justify-between gap-2 border-t-2 border-border/80 text-[11px]">
                  <button
                    onClick={() => onDrillDownToContainer(comp.id)}
                    className="flex-1 py-1.5 px-2.5 rounded-lg bg-primary/10 hover:bg-primary/20 text-primary font-semibold flex items-center justify-center gap-1 transition-colors cursor-pointer"
                    title={`Explore ${compTitle} components`}
                  >
                    <span>Explore Components</span>
                    <ChevronRight className="h-3 w-3" />
                  </button>
                  <button
                    onClick={() => onOpenInspector(comp)}
                    className="py-1.5 px-2.5 rounded-lg bg-muted hover:bg-muted/80 text-muted-foreground hover:text-foreground font-medium transition-colors cursor-pointer"
                    title={`View ${compTitle} details`}
                  >
                    Details
                  </button>
                </div>
              </Card>
            );
          })}
        </div>
      </div>

      {/* Boundary Interface Contracts Section */}
      {data.contracts && data.contracts.length > 0 && (
        <div id="architectureContractsSection" className="space-y-4 pt-6 border-t border-border/60">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-bold text-foreground uppercase tracking-wider flex items-center gap-2">
              <FileCode className="h-4 w-4 text-emerald-400" />
              Boundary Interface Contracts
            </h3>
            <span className="text-xs text-muted-foreground">
              {data.contracts.length} {data.contracts.length === 1 ? "contract" : "contracts"}
            </span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {data.contracts.map((ctr) => {
              const providerTitle = resolveEntityTitle(ctr.container, labelIndex);
              return (
                <Card
                  key={ctr.id}
                  onClick={() => onInspectContract(ctr)}
                  className="p-4 space-y-2 border-border/80 bg-card hover:border-emerald-500/50 cursor-pointer transition-all flex flex-col justify-between group"
                >
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <h4 className="text-xs font-bold text-foreground group-hover:text-emerald-400 transition-colors">
                        {formatDisplayTitle(ctr.title, ctr.id)}
                      </h4>
                      <Badge variant="outline" className="text-[10px] shrink-0">
                        {formatProtocol(ctr.protocol, ctr.custom_protocol)}
                      </Badge>
                    </div>
                    {providerTitle && (
                      <div className="text-[11px] text-muted-foreground">
                        Provided by {providerTitle}
                      </div>
                    )}
                  </div>
                </Card>
              );
            })}
          </div>
        </div>
      )}

      {/* Architectural Decisions Section */}
      {data.decisions && data.decisions.length > 0 && (
        <div id="architectureDecisionsSection" className="space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-bold text-foreground uppercase tracking-wider flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-amber-500" />
              Architectural Decisions
            </h3>
            <span className="text-xs text-muted-foreground">
              {data.decisions.length} {data.decisions.length === 1 ? "decision" : "decisions"}
            </span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {data.decisions.map((dec, idx) => (
              <Card
                key={`${dec.id}-${idx}`}
                className="p-4 space-y-2 border-border/80 bg-card flex flex-col justify-between"
              >
                <div className="space-y-1.5">
                  {dec.source_id && (
                    <Badge variant="outline" className="text-[10px]">
                      {resolveEntityTitle(dec.source_id, labelIndex, "Architecture")}
                    </Badge>
                  )}
                  <h4 className="text-xs font-bold text-foreground">
                    {formatDisplayTitle(dec.title, dec.id)}
                  </h4>
                  <p className="text-xs text-muted-foreground leading-relaxed line-clamp-3">
                    {dec.decision}
                  </p>
                </div>
                {dec.rationale && (
                  <p className="text-[11px] text-muted-foreground/80 italic pt-1 border-t border-border/50 line-clamp-2">
                    Why: {dec.rationale}
                  </p>
                )}
              </Card>
            ))}
          </div>
        </div>
      )}
    </>
  );
}
