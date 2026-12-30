import * as React from "react";
import {
  Briefcase,
  UserCheck,
  ShieldCheck,
  CheckCircle2,
  ArrowRight,
  Search,
  X,
  Lock,
  Layers,
  ChevronRight,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { getSpecPathById } from "@/lib/specChunks";
import {
  findEntityById,
  useSelectedEntity,
  type TaggedSelection,
} from "@/lib/useSelectedEntity";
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
import { cn } from "@/lib/utils";
import {
  capabilityMatchesQuery,
  domainMatchesQuery,
  domainOwnsCapability,
  matchesEntityRef,
  type SelectedBusinessEntity,
} from "./business/businessHelpers";
import { BusinessInspectorDrawer } from "./business/BusinessInspectorDrawer";
import type {
  PortalData,
  SpecDomain,
  SpecCapability,
  SpecPersona,
  SpecPolicy,
} from "@/types";

export { matchesEntityRef } from "./business/businessHelpers";

export interface BusinessViewProps {
  data: PortalData;
  initialSelectedId?: string;
  initialSelectedNonce?: number;
  onClearSelected?: () => void;
}

export function BusinessView({
  data,
  initialSelectedId,
  initialSelectedNonce,
  onClearSelected,
}: BusinessViewProps) {
  const { domains, capabilities, personas, policies, invariants } = data;
  const labelIndex = useEntityLabels();

  const resolveSelectedBusiness = React.useCallback(
    (sel: TaggedSelection<SelectedBusinessEntity["type"]>): SelectedBusinessEntity | null => {
      switch (sel.kind) {
        case "policy": {
          const item = findEntityById(policies, sel.id);
          return item ? { type: "policy", item } : null;
        }
        case "domain": {
          const item = findEntityById(domains, sel.id);
          return item ? { type: "domain", item } : null;
        }
        case "capability": {
          const item = findEntityById(capabilities, sel.id);
          return item ? { type: "capability", item } : null;
        }
        case "persona": {
          const item = findEntityById(personas, sel.id);
          return item ? { type: "persona", item } : null;
        }
        case "invariant": {
          const item = findEntityById(invariants, sel.id);
          return item ? { type: "invariant", item } : null;
        }
      }
    },
    [policies, domains, capabilities, personas, invariants],
  );

  const {
    selected: selectedEntity,
    select: selectBusinessById,
    clear: clearBusinessSelection,
  } = useSelectedEntity<SelectedBusinessEntity["type"], SelectedBusinessEntity>(
    resolveSelectedBusiness,
    onClearSelected,
  );

  const setSelectedEntity = React.useCallback(
    (next: SelectedBusinessEntity | null) => {
      if (!next) {
        clearBusinessSelection(false);
        return;
      }
      selectBusinessById(next.type, next.item.id);
    },
    [selectBusinessById, clearBusinessSelection],
  );

  const [filterCategory, setFilterCategory] = React.useState<
    "all" | "policies" | "domains" | "personas" | "invariants"
  >("all");
  const [searchQuery, setSearchQuery] = React.useState<string>("");

  const lastConsumedBusinessKeyRef = React.useRef<string | null>(null);
  const prevInitialBusinessIdRef = React.useRef<string | null>(initialSelectedId || null);
  React.useEffect(() => {
    if (!initialSelectedId) {
      const hadInitial = prevInitialBusinessIdRef.current !== null;
      prevInitialBusinessIdRef.current = null;
      lastConsumedBusinessKeyRef.current = null;
      if (hadInitial) {
        clearBusinessSelection(false);
      }
      return;
    }
    prevInitialBusinessIdRef.current = initialSelectedId;
    const key = `${initialSelectedId}:${initialSelectedNonce ?? 0}`;
    if (lastConsumedBusinessKeyRef.current === key) return;
    const pol = findEntityById(policies, initialSelectedId);
    if (pol) {
      lastConsumedBusinessKeyRef.current = key;
      selectBusinessById("policy", pol.id);
      return;
    }
    const dom = findEntityById(domains, initialSelectedId);
    if (dom) {
      lastConsumedBusinessKeyRef.current = key;
      selectBusinessById("domain", dom.id);
      return;
    }
    const cap = findEntityById(capabilities, initialSelectedId);
    if (cap) {
      lastConsumedBusinessKeyRef.current = key;
      selectBusinessById("capability", cap.id);
      return;
    }
    const per = findEntityById(personas, initialSelectedId);
    if (per) {
      lastConsumedBusinessKeyRef.current = key;
      selectBusinessById("persona", per.id);
      return;
    }
    const inv = findEntityById(invariants, initialSelectedId);
    if (inv) {
      lastConsumedBusinessKeyRef.current = key;
      selectBusinessById("invariant", inv.id);
      return;
    }
  }, [initialSelectedId, initialSelectedNonce, policies, domains, capabilities, personas, invariants, selectBusinessById, clearBusinessSelection]);

  // Quick lookup maps for cross-entity references
  const domainsById = React.useMemo(() => {
    const map = new Map<string, SpecDomain>();
    domains.forEach((d) => {
      map.set(d.id, d);
      if (d.path) map.set(d.path, d);
    });
    return map;
  }, [domains]);

  const personasById = React.useMemo(() => {
    const map = new Map<string, SpecPersona>();
    personas.forEach((p) => {
      map.set(p.id, p);
      if (p.path) map.set(p.path, p);
    });
    return map;
  }, [personas]);

  const policiesById = React.useMemo(() => {
    const map = new Map<string, SpecPolicy>();
    policies.forEach((p) => {
      map.set(p.id, p);
      if (p.path) map.set(p.path, p);
    });
    return map;
  }, [policies]);

  const query = searchQuery.toLowerCase().trim();

  const filteredPolicies = React.useMemo(() => {
    if (!query) return policies;
    return policies.filter(
      (p) =>
        String(p.id ?? "").toLowerCase().includes(query) ||
        String(p.title ?? "").toLowerCase().includes(query) ||
        String(p.category ?? "").toLowerCase().includes(query) ||
        String(p.severity ?? "").toLowerCase().includes(query) ||
        (Array.isArray(p.invariants) &&
          p.invariants.some(
            (inv) =>
              String(inv?.id ?? "").toLowerCase().includes(query) ||
              String(inv?.rule ?? "").toLowerCase().includes(query)
          ))
    );
  }, [policies, query]);

  const { filteredDomainEntries, orphanCapabilities } = React.useMemo(() => {
    const ownedCapIds = new Set<string>();
    const entries = domains.reduce<Array<{ domain: SpecDomain; capabilities: SpecCapability[] }>>(
      (acc, dom) => {
        const ownedCaps = capabilities.filter((c) => domainOwnsCapability(dom, c));
        ownedCaps.forEach((c) => ownedCapIds.add(c.id));
        if (!query) {
          acc.push({ domain: dom, capabilities: ownedCaps });
          return acc;
        }
        if (domainMatchesQuery(dom, query)) {
          acc.push({ domain: dom, capabilities: ownedCaps });
          return acc;
        }
        const matchingCaps = ownedCaps.filter((c) => capabilityMatchesQuery(c, query));
        if (matchingCaps.length > 0) {
          acc.push({ domain: dom, capabilities: matchingCaps });
        }
        return acc;
      },
      []
    );
    const orphans = capabilities.filter(
      (c) => !ownedCapIds.has(c.id) && (!query || capabilityMatchesQuery(c, query))
    );
    return { filteredDomainEntries: entries, orphanCapabilities: orphans };
  }, [domains, capabilities, query]);

  const filteredPersonas = React.useMemo(() => {
    if (!query) return personas;
    return personas.filter(
      (p) =>
        String(p.id ?? "").toLowerCase().includes(query) ||
        String(p.title ?? "").toLowerCase().includes(query) ||
        String(p.role ?? "").toLowerCase().includes(query) ||
        String(p.archetype ?? "").toLowerCase().includes(query) ||
        (Array.isArray(p.goals) &&
          p.goals.some((g) => String(g ?? "").toLowerCase().includes(query)))
    );
  }, [personas, query]);

  const filteredInvariants = React.useMemo(() => {
    const list = Array.isArray(invariants) ? invariants : [];
    if (!query) return list;
    return list.filter(
      (inv) =>
        String(inv.id ?? "").toLowerCase().includes(query) ||
        humanizeInvariantTitle(inv).toLowerCase().includes(query) ||
        String(inv.rule ?? "").toLowerCase().includes(query) ||
        String(inv.category ?? "").toLowerCase().includes(query) ||
        String(inv.test_binding ?? "").toLowerCase().includes(query)
    );
  }, [invariants, query]);

  const closeBusinessDrawer = React.useCallback(() => {
    setSelectedEntity(null);
    onClearSelected?.();
  }, [onClearSelected]);

  const drawerSubtitle = React.useMemo(() => {
    if (!selectedEntity) return undefined;
    switch (selectedEntity.type) {
      case "domain":
        return `${humanizeToken(selectedEntity.item.classification || "Core")} Domain`;
      case "capability":
        return resolveEntityTitle(
          selectedEntity.item.domain,
          labelIndex,
          "Product Capability",
          selectedEntity.item.path || getSpecPathById(selectedEntity.item.id, data.specs)
        );
      case "policy":
        return `${humanizeToken(selectedEntity.item.category)} Policy`;
      case "persona":
        return selectedEntity.item.role || humanizeToken(selectedEntity.item.archetype);
      case "invariant":
        return selectedEntity.item.source_title || humanizeToken(selectedEntity.item.category);
    }
  }, [selectedEntity, labelIndex, data.specs]);

  return (
    <div className="space-y-8 animate-in fade-in duration-200">
      {/* Compact Borderless Editorial Header & Filter Bar */}
      <header className="pb-5 border-b border-border/70 space-y-4">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div className="space-y-1">
            <h1 className="text-xl sm:text-2xl font-extrabold text-foreground tracking-tight">
              Business &amp; Product Governance
            </h1>
            <p className="text-xs text-muted-foreground max-w-2xl leading-relaxed">
              Product domains, customer capabilities, governance policies, user personas, and
              automated system rules.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
            <span>
              <strong className="text-foreground">{domains.length}</strong> Domains
            </span>
            <span className="text-border">•</span>
            <span>
              <strong className="text-foreground">{capabilities.length}</strong> Capabilities
            </span>
            <span className="text-border">•</span>
            <span>
              <strong className="text-foreground">{policies.length}</strong> Policies
            </span>
            <span className="text-border">•</span>
            <span>
              <strong className="text-foreground">{personas.length}</strong> Personas
            </span>
            <span className="text-border">•</span>
            <span>
              <strong className="text-foreground">
                {Array.isArray(invariants) ? invariants.length : 0}
              </strong>{" "}
              Rules
            </span>
          </div>
        </div>

        {/* Filter Tabs & Search Bar */}
        <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3">
          <div
            id="businessCategoryFilter"
            className="flex flex-wrap items-center gap-1 p-0.5 bg-muted/40 rounded-lg border border-border/60 text-xs"
          >
            {[
              { key: "all" as const, label: "All" },
              { key: "domains" as const, label: "Domains & Capabilities" },
              { key: "policies" as const, label: "Policies" },
              { key: "personas" as const, label: "Personas" },
              { key: "invariants" as const, label: "Rules" },
            ].map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => setFilterCategory(tab.key)}
                className={cn(
                  "px-3 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer",
                  filterCategory === tab.key
                    ? "bg-card text-foreground shadow-xs font-semibold"
                    : "text-muted-foreground hover:text-foreground"
                )}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="relative flex-1 sm:max-w-xs">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />
            <input
              id="businessSearchInput"
              type="text"
              placeholder="Search domains, capabilities, policies..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="w-full pl-8.5 pr-8 py-1.5 text-xs rounded-lg bg-muted/40 border border-border/80 focus:border-primary focus:outline-hidden transition-colors"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                aria-label="Clear filter"
                className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground cursor-pointer"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            )}
          </div>
        </div>
      </header>

      {/* SECTION 1: PRODUCT DOMAINS & CAPABILITIES (Clean Divided Outline) */}
      {(filterCategory === "all" || filterCategory === "domains") && (
        <section id="businessDomainsSection" className="space-y-4">
          <div className="flex items-baseline justify-between gap-2">
            <h2 className="text-base sm:text-lg font-bold text-foreground tracking-tight flex items-center gap-2">
              <Briefcase className="h-4 w-4 text-primary shrink-0" aria-hidden="true" />
              <span>Product Domains &amp; Capabilities</span>
              <span className="text-xs font-normal text-muted-foreground">
                ({filteredDomainEntries.length})
              </span>
            </h2>
          </div>

          <div className="divide-y divide-border/70 border-y border-border/70">
            {filteredDomainEntries.map(({ domain: dom, capabilities: domCaps }) => {

              return (
                <div key={dom.id} className="py-5 space-y-3">
                  {/* Domain Header Row */}
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="space-y-1 min-w-0 flex-1 max-w-3xl">
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={() => setSelectedEntity({ type: "domain", item: dom })}
                          className="text-base font-bold text-foreground hover:text-primary transition-colors text-left cursor-pointer"
                        >
                          {formatDisplayTitle(dom.title, dom.id)}
                        </button>
                        <Badge
                          variant="outline"
                          className={cn(
                            "text-[10px] font-semibold",
                            dom.classification === "core"
                              ? "bg-purple-500/10 text-purple-500 dark:text-purple-400 border-purple-500/20"
                              : "bg-emerald-500/10 text-emerald-500 dark:text-emerald-400 border-emerald-500/20"
                          )}
                        >
                          {humanizeToken(dom.classification || "Core")}
                        </Badge>
                      </div>
                      {dom.mission && (
                        <p className="text-xs sm:text-sm text-muted-foreground leading-relaxed">
                          {dom.mission}
                        </p>
                      )}
                    </div>

                    <button
                      type="button"
                      onClick={() => setSelectedEntity({ type: "domain", item: dom })}
                      className="text-xs font-medium text-primary hover:underline cursor-pointer shrink-0 inline-flex items-center gap-1"
                    >
                      <span>Read Domain</span>
                      <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                  </div>

                  {/* Capabilities Nested Divided List (No Nested Cards) */}
                  {domCaps.length > 0 && (
                    <div className="pl-4 border-l-2 border-border/60 divide-y divide-border/50">
                      {domCaps.map((cap) => {
                        const capInvariants = Array.isArray(cap.invariants)
                          ? cap.invariants
                          : Array.isArray(cap.technical?.invariants)
                          ? cap.technical.invariants
                          : [];
                        return (
                          <button
                            key={cap.id}
                            type="button"
                            onClick={() =>
                              setSelectedEntity({ type: "capability", item: cap })
                            }
                            className="w-full py-2.5 px-2 -mx-2 rounded-lg hover:bg-muted/40 transition-colors cursor-pointer flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-left group"
                          >
                            <div className="min-w-0 flex-1 space-y-0.5">
                              <div className="flex flex-wrap items-center gap-2">
                                <Layers className="h-3.5 w-3.5 text-emerald-500 shrink-0" aria-hidden="true" />
                                <span className="text-xs sm:text-sm font-semibold text-foreground group-hover:text-primary transition-colors">
                                  {formatDisplayTitle(cap.title, cap.id)}
                                </span>
                                {cap.status && (
                                  <Badge variant="outline" className="text-[10px] py-0">
                                    {formatStatus(cap.status)}
                                  </Badge>
                                )}
                              </div>
                              {cap.summary && (
                                <p className="text-xs text-muted-foreground line-clamp-1 pl-5.5">
                                  {cap.summary}
                                </p>
                              )}
                            </div>

                            <div className="flex items-center gap-3 shrink-0 pl-5.5 sm:pl-0 text-[11px]">
                              {capInvariants.length > 0 && (
                                <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400 font-medium">
                                  <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
                                  {capInvariants.length} {capInvariants.length === 1 ? "rule" : "rules"}
                                </span>
                              )}
                              <ArrowRight className="h-3.5 w-3.5 text-muted-foreground group-hover:text-primary group-hover:translate-x-0.5 transition-all" aria-hidden="true" />
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
            {orphanCapabilities.length > 0 && (
              <div id="businessOrphanCapabilities" className="py-5 space-y-3">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="space-y-1 min-w-0 flex-1 max-w-3xl">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-base font-bold text-foreground">
                        Other Capabilities
                      </span>
                      <Badge variant="outline" className="text-[10px] font-semibold">
                        Unassigned ({orphanCapabilities.length})
                      </Badge>
                    </div>
                    <p className="text-xs sm:text-sm text-muted-foreground leading-relaxed">
                      Capabilities not linked to a defined product domain.
                    </p>
                  </div>
                </div>
                <div className="pl-4 border-l-2 border-border/60 divide-y divide-border/50">
                  {orphanCapabilities.map((cap) => {
                    const capInvariants = Array.isArray(cap.invariants)
                      ? cap.invariants
                      : Array.isArray(cap.technical?.invariants)
                      ? cap.technical.invariants
                      : [];
                    return (
                      <button
                        key={cap.id}
                        type="button"
                        onClick={() => setSelectedEntity({ type: "capability", item: cap })}
                        className="w-full py-2.5 px-2 -mx-2 rounded-lg hover:bg-muted/40 transition-colors cursor-pointer flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-left group"
                      >
                        <div className="min-w-0 flex-1 space-y-0.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <Layers className="h-3.5 w-3.5 text-emerald-500 shrink-0" aria-hidden="true" />
                            <span className="text-xs sm:text-sm font-semibold text-foreground group-hover:text-primary transition-colors">
                              {formatDisplayTitle(cap.title, cap.id)}
                            </span>
                            {cap.status && (
                              <Badge variant="outline" className="text-[10px] py-0">
                                {formatStatus(cap.status)}
                              </Badge>
                            )}
                          </div>
                          {cap.summary && (
                            <p className="text-xs text-muted-foreground line-clamp-1 pl-5.5">
                              {cap.summary}
                            </p>
                          )}
                        </div>
                        <div className="flex items-center gap-3 shrink-0 pl-5.5 sm:pl-0 text-[11px]">
                          {capInvariants.length > 0 && (
                            <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400 font-medium">
                              <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
                              {capInvariants.length} {capInvariants.length === 1 ? "rule" : "rules"}
                            </span>
                          )}
                          <ArrowRight className="h-3.5 w-3.5 text-muted-foreground group-hover:text-primary group-hover:translate-x-0.5 transition-all" aria-hidden="true" />
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </section>
      )}

      {/* SECTION 2: GOVERNANCE POLICIES (Scannable Divided List) */}
      {(filterCategory === "all" || filterCategory === "policies") && (
        <section id="businessPoliciesSection" className="space-y-4">
          <h2 className="text-base sm:text-lg font-bold text-foreground tracking-tight flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-blue-500 shrink-0" aria-hidden="true" />
            <span>Governance Policies</span>
            <span className="text-xs font-normal text-muted-foreground">
              ({filteredPolicies.length})
            </span>
          </h2>

          <div className="divide-y divide-border/70 border-y border-border/70">
            {filteredPolicies.map((pol) => {
              const boundCapabilities = capabilities.filter(
                (c) =>
                  Array.isArray(c.business?.policies) &&
                  c.business.policies.some((pRef) => matchesEntityRef(pRef, pol))
              );
              const polInvariants = Array.isArray(pol.invariants) ? pol.invariants : [];
              const ruleCount = polInvariants.length;

              return (
                <button
                  key={pol.id}
                  type="button"
                  onClick={() => setSelectedEntity({ type: "policy", item: pol })}
                  className="w-full py-4 px-2 -mx-2 rounded-lg hover:bg-muted/30 transition-colors cursor-pointer text-left flex flex-col sm:flex-row sm:items-start justify-between gap-3 group"
                >
                  <div className="space-y-1.5 min-w-0 flex-1 max-w-3xl">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-bold text-foreground group-hover:text-primary transition-colors">
                        {formatDisplayTitle(pol.title, pol.id)}
                      </span>
                      <Badge
                        variant="outline"
                        className="text-[10px] font-semibold bg-blue-500/10 text-blue-500 dark:text-blue-400 border-blue-500/20"
                      >
                        {humanizeToken(pol.category)}
                      </Badge>
                      {pol.severity && (
                        <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-rose-500/10 text-rose-500 dark:text-rose-400 inline-flex items-center gap-1">
                          <Lock className="h-2.5 w-2.5" aria-hidden="true" />
                          {formatSeverity(pol.severity)}
                        </span>
                      )}
                    </div>
                    {polInvariants.length > 0 && (
                      <p className="text-xs text-muted-foreground leading-relaxed line-clamp-2">
                        {polInvariants[0].rule}
                      </p>
                    )}
                  </div>

                  <div className="flex items-center gap-3 text-[11px] text-muted-foreground shrink-0 sm:pt-0.5">
                    <span>
                      {boundCapabilities.length > 0
                        ? `${boundCapabilities.length} ${boundCapabilities.length === 1 ? "capability" : "capabilities"}`
                        : "System-wide"}
                    </span>
                    <span className="text-border">•</span>
                    <span>
                      {ruleCount} {ruleCount === 1 ? "rule" : "rules"}
                    </span>
                    <ChevronRight className="h-3.5 w-3.5 group-hover:text-primary transition-colors" aria-hidden="true" />
                  </div>
                </button>
              );
            })}
          </div>
        </section>
      )}

      {/* SECTION 3: PERSONAS & STAKEHOLDERS (Compact Divided Rows) */}
      {(filterCategory === "all" || filterCategory === "personas") && (
        <section id="businessPersonasSection" className="space-y-4">
          <h2 className="text-base sm:text-lg font-bold text-foreground tracking-tight flex items-center gap-2">
            <UserCheck className="h-4 w-4 text-purple-500 shrink-0" aria-hidden="true" />
            <span>Personas &amp; Stakeholders</span>
            <span className="text-xs font-normal text-muted-foreground">
              ({filteredPersonas.length})
            </span>
          </h2>

          <div className="divide-y divide-border/70 border-y border-border/70">
            {filteredPersonas.map((per) => (
              <button
                key={per.id}
                type="button"
                onClick={() => setSelectedEntity({ type: "persona", item: per })}
                className="w-full py-3.5 px-2 -mx-2 rounded-lg hover:bg-muted/30 transition-colors cursor-pointer text-left flex flex-col sm:flex-row sm:items-center justify-between gap-2 group"
              >
                <div className="min-w-0 flex-1 space-y-1 max-w-3xl">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-bold text-foreground group-hover:text-purple-500 dark:group-hover:text-purple-400 transition-colors">
                      {formatDisplayTitle(per.title, per.id)}
                    </span>
                    <Badge variant="outline" className="text-[10px]">
                      {humanizeToken(per.archetype)}
                    </Badge>
                    {per.role && (
                      <span className="text-xs text-muted-foreground">• {per.role}</span>
                    )}
                  </div>
                  {Array.isArray(per.goals) && per.goals.length > 0 && (
                    <p className="text-xs text-muted-foreground line-clamp-1">
                      {per.goals
                        .slice(0, 2)
                        .map((g) => String(g ?? ""))
                        .join(" • ")}
                    </p>
                  )}
                </div>
                <ChevronRight className="h-3.5 w-3.5 text-muted-foreground group-hover:text-purple-400 shrink-0 transition-colors" aria-hidden="true" />
              </button>
            ))}
          </div>
        </section>
      )}

      {/* SECTION 4: SYSTEM RULES & CHECKS (Semantic Sticky-Header Responsive Table) */}
      {(filterCategory === "all" || filterCategory === "invariants") && (
        <section id="businessInvariantsSection" className="space-y-4">
          <div className="flex items-baseline justify-between gap-2">
            <h2 className="text-base sm:text-lg font-bold text-foreground tracking-tight flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 text-teal-500 shrink-0" aria-hidden="true" />
              <span>System Rules &amp; Checks</span>
              <span className="text-xs font-normal text-muted-foreground">
                ({filteredInvariants.length})
              </span>
            </h2>
          </div>

          <div
            tabIndex={0}
            role="region"
            aria-label="System rules and automated checks"
            className="table-wrapper border-y border-border/70 max-h-[640px]"
          >
            <table id="businessRulesTable" className="w-full text-left text-xs">
              <thead className="bg-background/95 backdrop-blur-xs border-b border-border text-muted-foreground font-semibold uppercase tracking-wider text-[10px]">
                <tr>
                  <th scope="col" className="py-2.5 px-3 w-4/12">Rule</th>
                  <th scope="col" className="py-2.5 px-3 w-4/12">Guarantee</th>
                  <th scope="col" className="py-2.5 px-3 w-2/12">Source</th>
                  <th scope="col" className="py-2.5 px-3 w-2/12">Verification</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/50">
                {filteredInvariants.map((inv, idx) => (
                  <tr
                    key={`${inv.id}-${idx}`}
                    onClick={() => setSelectedEntity({ type: "invariant", item: inv })}
                    className="hover:bg-muted/30 cursor-pointer transition-colors group"
                  >
                    <th scope="row" className="py-2.5 px-3 font-semibold text-foreground group-hover:text-teal-500 transition-colors align-top">
                      <div className="space-y-1">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setSelectedEntity({ type: "invariant", item: inv });
                          }}
                          className="text-left font-semibold text-foreground group-hover:text-teal-500 transition-colors cursor-pointer"
                        >
                          {humanizeInvariantTitle(inv)}
                        </button>
                        <div className="flex flex-wrap gap-1">
                          {inv.category && (
                            <Badge variant="outline" className="text-[9px] py-0">
                              {humanizeToken(inv.category)}
                            </Badge>
                          )}
                          {inv.severity && (
                            <Badge variant="outline" className="text-[9px] py-0">
                              {formatSeverity(inv.severity)}
                            </Badge>
                          )}
                        </div>
                      </div>
                    </th>
                    <td className="py-2.5 px-3 text-muted-foreground leading-relaxed align-top">
                      <p className="line-clamp-2">{formatHumanProse(inv.rule, labelIndex)}</p>
                    </td>
                    <td className="py-2.5 px-3 text-muted-foreground align-top truncate max-w-[180px]">
                      {inv.source_title || "—"}
                    </td>
                    <td className="py-2.5 px-3 align-top whitespace-nowrap">
                      {hasRealTestBinding(inv.test_binding) ? (
                        <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400 font-medium text-[11px]">
                          <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
                          Test Verified
                        </span>
                      ) : (
                        <span className="text-muted-foreground text-[11px]">Declared</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* DETAIL INSPECTION DRAWER (De-Carded Editorial Layout + Collapsible Metadata) */}
      <BusinessInspectorDrawer
        data={data}
        selectedEntity={selectedEntity}
        drawerSubtitle={drawerSubtitle}
        capabilities={capabilities}
        domainsById={domainsById}
        personasById={personasById}
        policiesById={policiesById}
        onSelectEntity={setSelectedEntity}
        onCloseDrawer={closeBusinessDrawer}
      />
    </div>
  );
}
