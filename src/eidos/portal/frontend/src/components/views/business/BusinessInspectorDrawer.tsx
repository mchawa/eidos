import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ChevronRight,
  FileCode,
  ShieldCheck,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Sheet } from "@/components/ui/sheet";
import { EntityMemoriesStrip } from "@/components/ui/EntityMemoriesStrip";
import { DrawerSpecDocumentSection, OpenInReaderButton } from "@/components/ui/SpecDrawerParts";
import { getSpecPathById } from "@/lib/specChunks";
import { requestSpecNavigation, resolveRelativeSpecPath } from "@/lib/specNav";
import {
  formatDisplayTitle,
  formatHumanProse,
  formatSeverity,
  formatStatus,
  hasRealTestBinding,
  humanizeInvariantTitle,
  humanizeToken,
  resolveEntityTitle,
  useEntityLabels,
} from "@/lib/presentation";
import {
  domainOwnsCapability,
  matchesEntityRef,
  resolveEntityByRef,
  type SelectedBusinessEntity,
} from "./businessHelpers";
import type {
  PortalData,
  SpecCapability,
  SpecDomain,
  SpecInvariant,
  SpecPersona,
  SpecPolicy,
} from "@/types";

export interface BusinessInspectorDrawerProps {
  data: PortalData;
  selectedEntity: SelectedBusinessEntity | null;
  drawerSubtitle: string | undefined;
  capabilities: SpecCapability[];
  domainsById: Map<string, SpecDomain>;
  personasById: Map<string, SpecPersona>;
  policiesById: Map<string, SpecPolicy>;
  onSelectEntity: (next: SelectedBusinessEntity | null) => void;
  onCloseDrawer: () => void;
}

export function BusinessInspectorDrawer({
  data,
  selectedEntity,
  drawerSubtitle,
  capabilities,
  domainsById,
  personasById,
  policiesById,
  onSelectEntity,
  onCloseDrawer,
}: BusinessInspectorDrawerProps) {
  const labelIndex = useEntityLabels();

  return (
    <Sheet
      open={Boolean(selectedEntity)}
      onOpenChange={(open) => {
        if (!open) {
          onCloseDrawer();
        }
      }}
      title={
        selectedEntity?.type === "invariant"
          ? humanizeInvariantTitle(selectedEntity.item)
          : selectedEntity
          ? formatDisplayTitle(selectedEntity.item.title, selectedEntity.item.id)
          : "Details"
      }
      subtitle={drawerSubtitle}
      maxWidth="6xl"
    >
      {selectedEntity && (
        <div className="space-y-5 text-xs text-foreground">
          {/* POLICY DETAIL DRAWER */}
          {selectedEntity.type === "policy" && (
            <div className="space-y-5">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-border/60">
                <div className="flex flex-wrap gap-2">
                  <Badge variant="primary">Policy</Badge>
                  <Badge variant="outline">{humanizeToken(selectedEntity.item.category)}</Badge>
                  {selectedEntity.item.severity && (
                    <Badge variant="warning">
                      {formatSeverity(selectedEntity.item.severity)}
                    </Badge>
                  )}
                </div>
                <OpenInReaderButton
                  specId={selectedEntity.item.id}
                  onBeforeNavigate={onCloseDrawer}
                />
              </div>

              {Array.isArray(selectedEntity.item.invariants) &&
                selectedEntity.item.invariants.length > 0 && (
                  <div className="space-y-2">
                    <h4 className="text-[11px] font-bold text-muted-foreground uppercase tracking-wider flex items-center gap-1.5">
                      <ShieldCheck className="h-3.5 w-3.5 text-blue-500" aria-hidden="true" />
                      Enforced Policy Rules ({selectedEntity.item.invariants.length})
                    </h4>
                    <div className="divide-y divide-border/60 border-l-2 border-blue-500 pl-4 space-y-2">
                      {selectedEntity.item.invariants.map((inv, idx) => (
                        <div key={inv.id || idx} className="pt-2 first:pt-0 space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-semibold text-foreground">
                              {humanizeInvariantTitle(inv as SpecInvariant)}
                            </span>
                            {hasRealTestBinding(inv.test_binding) && (
                              <span className="text-[11px] text-emerald-500 font-medium">
                                Test Verified
                              </span>
                            )}
                          </div>
                          <p className="text-muted-foreground leading-relaxed">
                            "{formatHumanProse(inv.rule, labelIndex)}"
                          </p>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

              {(() => {
                const boundCaps = capabilities.filter(
                  (c) =>
                    Array.isArray(c.business?.policies) &&
                    c.business.policies.some((pRef) => matchesEntityRef(pRef, selectedEntity.item))
                );
                if (boundCaps.length === 0) return null;
                return (
                  <details className="portal-disclosure border-y border-border/60 py-2.5">
                    <summary className="flex items-center gap-2 text-xs font-semibold text-foreground select-none">
                      <ChevronRight className="disclosure-chevron h-3.5 w-3.5 text-muted-foreground shrink-0" aria-hidden="true" />
                      <span>Related Capabilities ({boundCaps.length})</span>
                    </summary>
                    <div className="pt-2.5 pl-5 flex flex-wrap gap-2">
                      {boundCaps.map((c) => (
                        <button
                          key={c.id}
                          type="button"
                          onClick={() =>
                            onSelectEntity({ type: "capability", item: c })
                          }
                          className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-muted/50 hover:bg-primary/10 hover:text-primary border border-border/60 text-xs font-medium cursor-pointer transition-colors"
                        >
                          <span>{formatDisplayTitle(c.title, c.id)}</span>
                          <ArrowRight className="h-3 w-3" aria-hidden="true" />
                        </button>
                      ))}
                    </div>
                  </details>
                );
              })()}

              <DrawerSpecDocumentSection
                specId={selectedEntity.item.id}
                sourcePath={
                  selectedEntity.item.path ||
                  getSpecPathById(selectedEntity.item.id, data.specs)
                }
                content={selectedEntity.item.body}
                heading="Policy Specification"
              />
            </div>
          )}

          {/* DOMAIN DETAIL DRAWER */}
          {selectedEntity.type === "domain" && (
            <div className="space-y-5">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-border/60">
                <div className="flex flex-wrap gap-2">
                  <Badge variant="primary">Domain</Badge>
                  <Badge variant="outline">
                    {humanizeToken(selectedEntity.item.classification || "Core")}
                  </Badge>
                </div>
                <OpenInReaderButton
                  specId={selectedEntity.item.id}
                  onBeforeNavigate={onCloseDrawer}
                />
              </div>

              {selectedEntity.item.mission && (
                <p className="text-sm text-foreground/90 leading-relaxed max-w-3xl">
                  {selectedEntity.item.mission}
                </p>
              )}

              {/* Collapsible Structured Scope & Capabilities */}
              {(() => {
                const responsibilities = Array.isArray(
                  selectedEntity.item.boundaries?.responsibilities
                )
                  ? selectedEntity.item.boundaries.responsibilities
                  : [];
                const outOfScope = Array.isArray(selectedEntity.item.boundaries?.out_of_scope)
                  ? selectedEntity.item.boundaries.out_of_scope
                  : [];
                if (responsibilities.length === 0 && outOfScope.length === 0) return null;
                return (
                  <details className="portal-disclosure border-y border-border/60 py-2.5">
                    <summary className="flex items-center gap-2 text-xs font-semibold text-foreground select-none">
                      <ChevronRight className="disclosure-chevron h-3.5 w-3.5 text-muted-foreground shrink-0" aria-hidden="true" />
                      <span>Scope &amp; Boundaries</span>
                    </summary>
                    <div className="pt-3 pl-5 grid grid-cols-1 md:grid-cols-2 gap-4">
                      {responsibilities.length > 0 && (
                        <div className="space-y-1.5">
                          <span className="text-[11px] font-bold uppercase tracking-wider text-emerald-500">
                            In Scope
                          </span>
                          <ul className="space-y-1 list-disc pl-4 text-xs text-foreground/90">
                            {responsibilities.map((r, i) => (
                              <li key={i}>{String(r ?? "")}</li>
                            ))}
                          </ul>
                        </div>
                      )}
                      {outOfScope.length > 0 && (
                        <div className="space-y-1.5">
                          <span className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground">
                            Out of Scope
                          </span>
                          <ul className="space-y-1 list-disc pl-4 text-xs text-muted-foreground">
                            {outOfScope.map((o, i) => (
                              <li key={i}>{String(o ?? "")}</li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </div>
                  </details>
                );
              })()}

              {(() => {
                const domCaps = capabilities.filter((c) =>
                  domainOwnsCapability(selectedEntity.item, c)
                );
                if (domCaps.length === 0) return null;
                return (
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[11px] font-semibold text-muted-foreground">
                      Capabilities:
                    </span>
                    {domCaps.map((c) => (
                      <button
                        key={c.id}
                        type="button"
                        onClick={() =>
                          onSelectEntity({ type: "capability", item: c })
                        }
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-muted/40 hover:bg-primary/10 hover:text-primary border border-border/60 text-xs font-medium cursor-pointer transition-colors"
                      >
                        <span>{formatDisplayTitle(c.title, c.id)}</span>
                        <ArrowRight className="h-3 w-3" aria-hidden="true" />
                      </button>
                    ))}
                  </div>
                );
              })()}

              <EntityMemoriesStrip
                entityId={selectedEntity.item.id}
                memories={data.memories}
                onBeforeNavigate={onCloseDrawer}
              />

              <DrawerSpecDocumentSection
                specId={selectedEntity.item.id}
                sourcePath={
                  selectedEntity.item.path ||
                  getSpecPathById(selectedEntity.item.id, data.specs)
                }
                content={selectedEntity.item.body}
                heading="Domain Specification"
                className="pt-2 border-t border-border/60"
              />
            </div>
          )}

          {/* CAPABILITY DETAIL DRAWER */}
          {selectedEntity.type === "capability" && (() => {
            const capSourcePath =
              selectedEntity.item.path ||
              getSpecPathById(selectedEntity.item.id, data.specs);
            const rawJtbd = selectedEntity.item.business?.jtbd;
            const safeJtbd =
              typeof rawJtbd === "string" || typeof rawJtbd === "number"
                ? String(rawJtbd)
                : "";
            const capDescription = safeJtbd || selectedEntity.item.summary;
            return (
              <div className="space-y-5">
                <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-border/60">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="primary">Capability</Badge>
                    {selectedEntity.item.domain && (
                      <button
                        type="button"
                        onClick={() => {
                          const relDom = capSourcePath
                            ? resolveRelativeSpecPath(selectedEntity.item.domain, capSourcePath)
                            : null;
                          const dom =
                            domainsById.get(selectedEntity.item.domain) ||
                            (relDom ? domainsById.get(relDom) : undefined);
                          if (dom) onSelectEntity({ type: "domain", item: dom });
                        }}
                        className="text-[11px] font-medium px-2.5 py-0.5 rounded-full bg-primary/10 text-primary border border-primary/20 hover:bg-primary/20 transition-colors cursor-pointer"
                      >
                        {resolveEntityTitle(
                          selectedEntity.item.domain,
                          labelIndex,
                          undefined,
                          capSourcePath
                        )}
                      </button>
                    )}
                    {selectedEntity.item.status && (
                      <Badge variant="outline">{formatStatus(selectedEntity.item.status)}</Badge>
                    )}
                    {selectedEntity.item.version && (
                      <Badge variant="outline">v{selectedEntity.item.version}</Badge>
                    )}
                  </div>
                  <OpenInReaderButton
                    specId={selectedEntity.item.id}
                    onBeforeNavigate={onCloseDrawer}
                  />
                </div>

                {capDescription && (
                  <p className="text-sm text-foreground/90 leading-relaxed max-w-3xl">
                    {capDescription}
                  </p>
                )}

                {/* Collapsible Structured Links & Verified Rules */}
                {(() => {
                  const invs = Array.isArray(selectedEntity.item.invariants)
                    ? selectedEntity.item.invariants
                    : Array.isArray(selectedEntity.item.technical?.invariants)
                    ? selectedEntity.item.technical.invariants
                    : [];
                  const techContracts = Array.isArray(selectedEntity.item.technical?.contracts)
                    ? selectedEntity.item.technical.contracts
                    : [];
                  const techContainers = Array.isArray(selectedEntity.item.technical?.containers)
                    ? selectedEntity.item.technical.containers
                    : [];
                  const techComponents = Array.isArray(selectedEntity.item.technical?.components)
                    ? selectedEntity.item.technical.components
                    : [];
                  const bizPersonas = Array.isArray(selectedEntity.item.business?.personas)
                    ? selectedEntity.item.business.personas
                    : [];
                  const bizPolicies = Array.isArray(selectedEntity.item.business?.policies)
                    ? selectedEntity.item.business.policies
                    : [];
                  const hasLinks = Boolean(
                    techContracts.length ||
                      techContainers.length ||
                      techComponents.length ||
                      bizPersonas.length ||
                      bizPolicies.length
                  );
                  if (invs.length === 0 && !hasLinks) return null;
                  return (
                    <div className="divide-y divide-border/60 border-y border-border/60">
                      {invs.length > 0 && (
                        <details className="portal-disclosure py-2.5" open>
                          <summary className="flex items-center gap-2 text-xs font-semibold text-foreground select-none">
                            <ChevronRight className="disclosure-chevron h-3.5 w-3.5 text-muted-foreground shrink-0" aria-hidden="true" />
                            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500 shrink-0" aria-hidden="true" />
                            <span>Verified Rules ({invs.length})</span>
                          </summary>
                          <div className="pt-2.5 pl-5 divide-y divide-border/50">
                            {invs.map((inv, idx) => (
                              <div key={inv.id || idx} className="py-2 first:pt-0 space-y-0.5">
                                <div className="flex items-center justify-between gap-2">
                                  <span className="font-semibold text-foreground">
                                    {humanizeInvariantTitle(inv as SpecInvariant)}
                                  </span>
                                  {hasRealTestBinding(inv.test_binding) && (
                                    <span className="text-[10px] text-emerald-500 font-medium shrink-0">
                                      Test Verified
                                    </span>
                                  )}
                                </div>
                                <p className="text-muted-foreground leading-relaxed">
                                  {formatHumanProse(inv.rule, labelIndex)}
                                </p>
                              </div>
                            ))}
                          </div>
                        </details>
                      )}

                      {hasLinks && (
                        <details className="portal-disclosure py-2.5">
                          <summary className="flex items-center gap-2 text-xs font-semibold text-foreground select-none">
                            <ChevronRight className="disclosure-chevron h-3.5 w-3.5 text-muted-foreground shrink-0" aria-hidden="true" />
                            <FileCode className="h-3.5 w-3.5 text-primary shrink-0" aria-hidden="true" />
                            <span>Architecture, Personas &amp; Policies</span>
                          </summary>
                          <div className="pt-3 pl-5 space-y-3">
                            {techContracts.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-[11px] text-muted-foreground mr-1">Contracts:</span>
                                {techContracts.map((ctr, i) => (
                                  <button
                                    key={i}
                                    type="button"
                                    onClick={() => {
                                      onSelectEntity(null);
                                      requestSpecNavigation(
                                        String(ctr),
                                        capSourcePath ? { sourcePath: capSourcePath } : undefined
                                      );
                                    }}
                                    className="text-[11px] px-2 py-0.5 rounded bg-muted/60 hover:bg-primary/15 text-primary font-medium cursor-pointer"
                                  >
                                    {resolveEntityTitle(String(ctr), labelIndex, undefined, capSourcePath)}
                                  </button>
                                ))}
                              </div>
                            )}
                            {techContainers.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-[11px] text-muted-foreground mr-1">Containers:</span>
                                {techContainers.map((c, i) => (
                                  <button
                                    key={i}
                                    type="button"
                                    onClick={() => {
                                      onSelectEntity(null);
                                      requestSpecNavigation(
                                        String(c),
                                        capSourcePath ? { sourcePath: capSourcePath } : undefined
                                      );
                                    }}
                                    className="text-[11px] px-2 py-0.5 rounded bg-muted/60 hover:bg-primary/15 text-primary font-medium cursor-pointer"
                                  >
                                    {resolveEntityTitle(String(c), labelIndex, undefined, capSourcePath)}
                                  </button>
                                ))}
                              </div>
                            )}
                            {techComponents.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-[11px] text-muted-foreground mr-1">Components:</span>
                                {techComponents.map((c, i) => (
                                  <button
                                    key={i}
                                    type="button"
                                    onClick={() => {
                                      onSelectEntity(null);
                                      requestSpecNavigation(
                                        String(c),
                                        capSourcePath ? { sourcePath: capSourcePath } : undefined
                                      );
                                    }}
                                    className="text-[11px] px-2 py-0.5 rounded bg-muted/60 hover:bg-primary/15 text-foreground font-medium cursor-pointer"
                                  >
                                    {resolveEntityTitle(String(c), labelIndex, undefined, capSourcePath)}
                                  </button>
                                ))}
                              </div>
                            )}
                            {bizPersonas.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-[11px] text-muted-foreground mr-1">Personas:</span>
                                {bizPersonas.map((pRef, i) => {
                                  const persona = resolveEntityByRef(personasById, pRef);
                                  return (
                                    <button
                                      key={i}
                                      type="button"
                                      onClick={() => {
                                        if (persona) onSelectEntity({ type: "persona", item: persona });
                                      }}
                                      className="px-2 py-0.5 rounded text-[11px] font-medium bg-purple-500/10 text-purple-500 dark:text-purple-400 hover:bg-purple-500/20 cursor-pointer"
                                    >
                                      {persona ? formatDisplayTitle(persona.title, persona.id) : resolveEntityTitle(String(pRef), labelIndex, undefined, capSourcePath)}
                                    </button>
                                  );
                                })}
                              </div>
                            )}
                            {bizPolicies.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-[11px] text-muted-foreground mr-1">Policies:</span>
                                {bizPolicies.map((pRef, i) => {
                                  const policy = resolveEntityByRef(policiesById, pRef);
                                  return (
                                    <button
                                      key={i}
                                      type="button"
                                      onClick={() => {
                                        if (policy) onSelectEntity({ type: "policy", item: policy });
                                      }}
                                      className="px-2 py-0.5 rounded text-[11px] font-medium bg-blue-500/10 text-blue-500 dark:text-blue-400 hover:bg-blue-500/20 cursor-pointer"
                                    >
                                      {policy ? formatDisplayTitle(policy.title, policy.id) : resolveEntityTitle(String(pRef), labelIndex, undefined, capSourcePath)}
                                    </button>
                                  );
                                })}
                              </div>
                            )}
                          </div>
                        </details>
                      )}
                    </div>
                  );
                })()}

                <EntityMemoriesStrip
                  entityId={selectedEntity.item.id}
                  memories={data.memories}
                  onBeforeNavigate={onCloseDrawer}
                />

                <DrawerSpecDocumentSection
                  specId={selectedEntity.item.id}
                  sourcePath={capSourcePath}
                  content={selectedEntity.item.body}
                  heading="Capability Specification"
                />
              </div>
            );
          })()}

          {/* PERSONA DETAIL DRAWER */}
          {selectedEntity.type === "persona" && (() => {
            const goals = Array.isArray(selectedEntity.item.goals) ? selectedEntity.item.goals : [];
            const painPoints = Array.isArray(selectedEntity.item.pain_points)
              ? selectedEntity.item.pain_points
              : [];
            const interactionModes = Array.isArray(selectedEntity.item.interaction_modes)
              ? selectedEntity.item.interaction_modes
              : [];
            return (
              <div className="space-y-5">
                <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-border/60">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="primary">Persona</Badge>
                    <Badge variant="outline">{humanizeToken(selectedEntity.item.archetype)}</Badge>
                    {selectedEntity.item.role && (
                      <span className="text-xs text-muted-foreground">{selectedEntity.item.role}</span>
                    )}
                  </div>
                  <OpenInReaderButton
                    specId={selectedEntity.item.id}
                    onBeforeNavigate={onCloseDrawer}
                  />
                </div>

                {(goals.length > 0 || painPoints.length > 0 || interactionModes.length > 0) && (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-5 pb-4 border-b border-border/60">
                    {goals.length > 0 && (
                      <div className="space-y-1.5">
                        <span className="text-[11px] font-bold uppercase tracking-wider text-purple-500 dark:text-purple-400">
                          Goals &amp; Desired Outcomes
                        </span>
                        <ul className="space-y-1 list-disc pl-4 text-xs text-foreground/90">
                          {goals.map((goal, i) => (
                            <li key={i}>{String(goal ?? "")}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {painPoints.length > 0 && (
                      <div className="space-y-1.5">
                        <span className="text-[11px] font-bold uppercase tracking-wider text-rose-500 dark:text-rose-400 flex items-center gap-1">
                          <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                          Pain Points &amp; Challenges
                        </span>
                        <ul className="space-y-1 list-disc pl-4 text-xs text-foreground/90">
                          {painPoints.map((pain, i) => (
                            <li key={i}>{String(pain ?? "")}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {interactionModes.length > 0 && (
                      <div className="space-y-1.5 md:col-span-2">
                        <span className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground">
                          Interaction Modes
                        </span>
                        <div className="flex flex-wrap gap-1.5">
                          {interactionModes.map((mode, i) => (
                            <Badge key={i} variant="secondary" className="text-xs font-normal">
                              {String(mode ?? "")}
                            </Badge>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                )}

                <DrawerSpecDocumentSection
                  specId={selectedEntity.item.id}
                  sourcePath={
                    selectedEntity.item.path ||
                    getSpecPathById(selectedEntity.item.id, data.specs)
                  }
                  content={selectedEntity.item.body}
                  heading="Persona Profile"
                />
              </div>
            );
          })()}

          {/* RULE / INVARIANT DETAIL DRAWER */}
          {selectedEntity.type === "invariant" && (
            <div className="space-y-4">
              <div className="flex flex-wrap gap-2">
                <Badge variant="primary">Verified Rule</Badge>
                {selectedEntity.item.category && (
                  <Badge variant="outline">{humanizeToken(selectedEntity.item.category)}</Badge>
                )}
                {selectedEntity.item.severity && (
                  <Badge variant="warning">{formatSeverity(selectedEntity.item.severity)}</Badge>
                )}
                {hasRealTestBinding(selectedEntity.item.test_binding) && (
                  <Badge variant="success">Test Verified</Badge>
                )}
              </div>

              <div className="space-y-1.5">
                <h4 className="text-[11px] font-bold text-muted-foreground uppercase tracking-wider flex items-center gap-1.5">
                  <CheckCircle2 className="h-3.5 w-3.5 text-teal-500" aria-hidden="true" />
                  Rule Statement
                </h4>
                <blockquote className="pl-4 py-1 border-l-3 border-teal-500 text-sm font-medium text-foreground leading-relaxed max-w-3xl">
                  "{formatHumanProse(selectedEntity.item.rule, labelIndex)}"
                </blockquote>
              </div>

              {selectedEntity.item.source_title && (
                <p className="text-xs text-muted-foreground pt-2 border-t border-border/60">
                  <span className="font-semibold text-foreground">Defined in: </span>
                  {selectedEntity.item.source_title}
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </Sheet>
  );
}
