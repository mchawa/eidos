import * as React from "react";
import { NavigationRail, type TabKey } from "@/components/layout/NavigationRail";
import { HomeView } from "@/components/views/HomeView";
import { ArchitectureView } from "@/components/views/ArchitectureView";
import { DeltasView } from "@/components/views/DeltasView";
import { CatalogView } from "@/components/views/CatalogView";
import { BusinessView } from "@/components/views/BusinessView";
import { DesignView } from "@/components/views/DesignView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { MemoryView } from "@/components/views/MemoryView";
import { CommandDialog, type CommandItem } from "@/components/ui/command";
import type { PortalData, SpecDriftStatus } from "@/types";
import { SPEC_NAV_EVENT, resolveSpecTarget, type SpecNavDetail } from "@/lib/specNav";
import { loadSpecChunk, registerSpecChunks } from "@/lib/specChunks";
import { safeDecodeURIComponent } from "@/lib/utils";
import {
  EntityLabelProvider,
  buildEntityLabelIndex,
  formatContainerType,
  formatDisplayTitle,
  formatFlowType,
  formatHumanProse,
  formatMemoryCategory,
  formatMemoryFreshness,
  formatProtocol,
  formatSpecType,
  formatStatus,
  formatTabLabel,
  humanizeInvariantTitle,
  humanizeToken,
  resolveEntityTitle,
} from "@/lib/presentation";

const VALID_TABS = new Set<TabKey>([
  "home",
  "business",
  "design",
  "architecture",
  "deltas",
  "explorations",
  "memory",
  "catalog",
]);

class ViewErrorBoundary extends React.Component<
  { resetKey: string; children: React.ReactNode },
  { error: Error | null }
> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error): { error: Error } {
    return { error };
  }

  componentDidUpdate(prevProps: { resetKey: string }): void {
    if (prevProps.resetKey !== this.props.resetKey && this.state.error !== null) {
      this.setState({ error: null });
    }
  }

  render(): React.ReactNode {
    if (this.state.error) {
      return (
        <div
          role="alert"
          className="p-6 rounded-2xl border border-destructive/40 bg-destructive/10 space-y-3 text-xs"
        >
          <div className="space-y-1">
            <h2 className="text-sm font-bold text-foreground">
              Failed to render view section
            </h2>
            <p className="font-mono text-[11px] text-destructive break-words">
              {String(this.state.error.message || this.state.error)}
            </p>
          </div>
          <button
            type="button"
            onClick={() => this.setState({ error: null })}
            className="px-3 py-1.5 rounded-xl bg-primary text-primary-foreground font-semibold cursor-pointer"
          >
            Retry View
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

function hydratePortalData(raw: PortalData): PortalData {
  registerSpecChunks(raw.specs || []);
  const bodyById = new Map<string, string>();
  (raw.specs || []).forEach((s) => {
    if (s.id && typeof s.body === "string" && s.body.length > 0) {
      bodyById.set(s.id, s.body);
    }
  });

  const withDesc = <T extends { id: string; description?: string }>(items: T[] = []): T[] =>
    items.map((item) =>
      !item.description && bodyById.has(item.id)
        ? { ...item, description: bodyById.get(item.id) }
        : item
    );

  const withBody = <T extends { id: string; body?: string }>(items: T[] = []): T[] =>
    items.map((item) =>
      !item.body && bodyById.has(item.id)
        ? { ...item, body: bodyById.get(item.id) }
        : item
    );

  const hydratedComponents = withDesc(raw.components || []).map((c) => ({
    ...c,
    internal_components: (c.internal_components || []).map((ic) =>
      !ic.description && bodyById.has(ic.id)
        ? { ...ic, description: bodyById.get(ic.id) }
        : ic
    ),
  }));

  const hydratedDeltas: PortalData["deltas"] = {
    proposed: [],
    in_review: [],
    approved: [],
    applied: [],
  };
  for (const [k, list] of Object.entries(raw.deltas || {})) {
    if (Array.isArray(list)) {
      hydratedDeltas[k] = withBody(list);
    }
  }

  return {
    ...raw,
    components: hydratedComponents,
    contracts: withDesc(raw.contracts || []),
    domains: withBody(raw.domains || []),
    capabilities: withBody(raw.capabilities || []),
    personas: withBody(raw.personas || []),
    policies: withBody(raw.policies || []),
    explorations: withBody(raw.explorations || []),
    memories: withBody(raw.memories || []),
    clients: withBody(raw.clients || []),
    screens: withBody(raw.screens || []),
    flows: withBody(raw.flows || []),
    ui_components: withBody(raw.ui_components || []),
    deltas: hydratedDeltas,
  };
}

export function parseRouteHash(hash: string): { tab: TabKey; entityId?: string } | null {
  const cleaned = (hash || "").replace(/^#\/?/, "").trim();
  if (!cleaned) return null;
  const parts = cleaned.split("/").filter(Boolean);
  const first = parts[0]?.toLowerCase() as TabKey;
  if (!VALID_TABS.has(first)) return null;
  const entityId = parts[1] ? safeDecodeURIComponent(parts[1]) : undefined;
  return { tab: first, entityId };
}

export function App() {
  const isStaticBundle = Boolean(window.__EIDOS_DATA__);
  const [data, setData] = React.useState<PortalData | null>(() => {
    return window.__EIDOS_DATA__ ? hydratePortalData(window.__EIDOS_DATA__) : null;
  });

  const [activeTab, setActiveTabState] = React.useState<TabKey>(() => {
    return parseRouteHash(window.location.hash)?.tab || "home";
  });
  // In-portal xref navigation: the reader publishes raw targets, the shell resolves them to a catalog spec.
  const [focusSpec, setFocusSpec] = React.useState<{ id: string; nonce: number } | null>(null);
  const [sidebarCollapsed, setSidebarCollapsed] = React.useState<boolean>(() => {
    return localStorage.getItem("eidos_sidebar_collapsed") === "true";
  });
  const [darkMode, setDarkMode] = React.useState<boolean>(() => {
    const saved = localStorage.getItem("eidos_theme");
    return saved ? saved === "dark" : true;
  });
  const [commandOpen, setCommandOpen] = React.useState<boolean>(false);
  const [selectedDelta, setSelectedDelta] = React.useState<{ id: string; nonce: number } | null>(null);
  const [selectedComponent, setSelectedComponent] = React.useState<{ id: string; nonce: number } | null>(null);
  const [selectedExploration, setSelectedExploration] = React.useState<{ id: string; nonce: number } | null>(null);
  const [selectedMemory, setSelectedMemory] = React.useState<{ id: string; nonce: number } | null>(null);
  const [selectedBusiness, setSelectedBusiness] = React.useState<{ id: string; nonce: number } | null>(null);
  const [selectedDesign, setSelectedDesign] = React.useState<{ id: string; nonce: number } | null>(null);
  const [liveSyncActive, setLiveSyncActive] = React.useState<boolean>(!isStaticBundle);
  const [driftStatus, setDriftStatus] = React.useState<SpecDriftStatus | null>(null);

  const setActiveTab = React.useCallback((tab: TabKey, entityId?: string) => {
    setActiveTabState(tab);
    const nextHash = entityId ? `#/${tab}/${encodeURIComponent(entityId)}` : `#/${tab}`;
    if (window.location.hash !== nextHash) {
      window.history.replaceState(null, "", nextHash);
    }
  }, []);

  const clearOtherSelections = React.useCallback(() => {
    setFocusSpec(null);
    setSelectedDelta(null);
    setSelectedComponent(null);
    setSelectedExploration(null);
    setSelectedMemory(null);
    setSelectedBusiness(null);
    setSelectedDesign(null);
  }, []);

  const routeToEntity = React.useCallback(
    (rawId: string, preferredTab?: TabKey) => {
      const id = rawId.trim();
      if (!id) return;
      const nonce = Date.now();
      const upper = id.toUpperCase();
      clearOtherSelections();

      if (preferredTab === "catalog") {
        setFocusSpec({ id, nonce });
        setActiveTab("catalog", id);
        return;
      }

      if (upper.startsWith("DEC-")) {
        const matchedDec = (data?.decisions || []).find(
          (d) => d.id && d.id.toUpperCase() === upper
        );
        const ownerId = matchedDec?.source_id || matchedDec?.source_entity;
        if (ownerId && ownerId.toUpperCase() !== upper) {
          routeToEntity(ownerId);
          return;
        }
      }

      if (upper.startsWith("CNT-") || upper.startsWith("CMP-") || upper.startsWith("CTR-")) {
        setSelectedComponent({ id, nonce });
        setActiveTab("architecture", id);
      } else if (upper.startsWith("DLT-")) {
        setSelectedDelta({ id, nonce });
        setActiveTab("deltas", id);
      } else if (upper.startsWith("EXP-")) {
        setSelectedExploration({ id, nonce });
        setActiveTab("explorations", id);
      } else if (upper.startsWith("MEM-")) {
        setSelectedMemory({ id, nonce });
        setActiveTab("memory", id);
      } else if (
        upper.startsWith("DOM-") ||
        upper.startsWith("CAP-") ||
        upper.startsWith("POL-") ||
        upper.startsWith("PER-") ||
        upper.startsWith("INV-")
      ) {
        setSelectedBusiness({ id, nonce });
        setActiveTab("business", id);
      } else if (
        upper.startsWith("DS-") ||
        upper.startsWith("CLT-") ||
        upper.startsWith("SCR-") ||
        upper.startsWith("UIC-") ||
        upper.startsWith("FLOW-")
      ) {
        setSelectedDesign({ id, nonce });
        setActiveTab("design", id);
      } else {
        setFocusSpec({ id, nonce });
        setActiveTab("catalog", id);
      }
    },
    [clearOtherSelections, data?.decisions, setActiveTab]
  );

  // Sync URL hash (#/<tab>/<entity-id>) on initial load and hashchange (DEC-PORTAL-HASH-ROUTING)
  React.useEffect(() => {
    const applyHash = () => {
      const parsed = parseRouteHash(window.location.hash);
      if (!parsed) return;
      clearOtherSelections();
      setActiveTabState(parsed.tab);
      if (parsed.entityId) {
        const nonce = Date.now();
        if (parsed.tab === "architecture") {
          setSelectedComponent({ id: parsed.entityId, nonce });
        } else if (parsed.tab === "deltas") {
          setSelectedDelta({ id: parsed.entityId, nonce });
        } else if (parsed.tab === "explorations") {
          setSelectedExploration({ id: parsed.entityId, nonce });
        } else if (parsed.tab === "memory") {
          setSelectedMemory({ id: parsed.entityId, nonce });
        } else if (parsed.tab === "business") {
          setSelectedBusiness({ id: parsed.entityId, nonce });
        } else if (parsed.tab === "design") {
          setSelectedDesign({ id: parsed.entityId, nonce });
        } else if (parsed.tab === "catalog") {
          setFocusSpec({ id: parsed.entityId, nonce });
        }
      }
    };
    applyHash();
    window.addEventListener("hashchange", applyHash);
    return () => window.removeEventListener("hashchange", applyHash);
  }, [clearOtherSelections]);

  // Sync theme to <html> element
  React.useEffect(() => {
    if (darkMode) {
      document.documentElement.classList.add("dark");
      document.documentElement.classList.remove("light");
      localStorage.setItem("eidos_theme", "dark");
    } else {
      document.documentElement.classList.remove("dark");
      document.documentElement.classList.add("light");
      localStorage.setItem("eidos_theme", "light");
    }
  }, [darkMode]);

  // Load data from /api/data if not pre-injected in window.__EIDOS_DATA__
  React.useEffect(() => {
    if (!data && !isStaticBundle) {
      fetch("/api/data")
        .then((res) => res.json())
        .then((payload: PortalData) => setData(hydratePortalData(payload)))
        .catch((err) => console.warn("Could not load /api/data:", err));
    }
  }, [data, isStaticBundle]);

  // Hydrate lazily fetched static ./specs/<id>.json chunks into PortalData state on deep-link / entity selection
  React.useEffect(() => {
    if (!isStaticBundle) return;
    const activeEntityId =
      focusSpec?.id ||
      selectedDelta?.id ||
      selectedComponent?.id ||
      selectedExploration?.id ||
      selectedMemory?.id ||
      selectedBusiness?.id ||
      selectedDesign?.id;
    if (!activeEntityId) return;
    let cancelled = false;
    loadSpecChunk(activeEntityId).then((loaded) => {
      if (cancelled || !loaded) return;
      setData((prev) => {
        if (!prev) return prev;
        const idx = prev.specs.findIndex((s) => s.id === loaded.id);
        if (idx < 0 || (prev.specs[idx].body && prev.specs[idx].body.length > 0)) {
          return prev;
        }
        const nextSpecs = prev.specs.slice();
        nextSpecs[idx] = {
          ...nextSpecs[idx],
          body: loaded.body,
          frontmatter: loaded.frontmatter || nextSpecs[idx].frontmatter,
        };
        return hydratePortalData({ ...prev, specs: nextSpecs });
      });
    });
    return () => {
      cancelled = true;
    };
  }, [
    isStaticBundle,
    focusSpec?.id,
    selectedDelta?.id,
    selectedComponent?.id,
    selectedExploration?.id,
    selectedMemory?.id,
    selectedBusiness?.id,
    selectedDesign?.id,
  ]);

  // Real-time SSE live drift & version sync (/api/events) with graceful fallback to /api/version + /api/drift polling
  React.useEffect(() => {
    if (isStaticBundle) return;
    let lastSig = "";
    let cancelled = false;
    let fallbackTimer: number | undefined;
    let eventSource: EventSource | null = null;

    const applyVersionPayload = (ver: any) => {
      if (!ver || cancelled) return;
      const sig = `${ver.count}:${ver.max_mtime_ns}:${ver.total_size}`;
      if (lastSig && lastSig !== sig) {
        fetch("/api/data")
          .then((r) => (r.ok ? r.json() : null))
          .then((payload: PortalData | null) => {
            if (!cancelled && payload) setData(hydratePortalData(payload));
          })
          .catch(() => {});
      }
      lastSig = sig;
      setLiveSyncActive(true);
    };

    const pollOnce = () => {
      fetch("/api/version")
        .then((r) => (r.ok ? r.json() : null))
        .then((ver) => {
          if (ver) applyVersionPayload(ver);
        })
        .catch(() => {
          if (!cancelled) setLiveSyncActive(false);
        });
      fetch("/api/drift")
        .then((r) => (r.ok ? r.json() : null))
        .then((drift: SpecDriftStatus | null) => {
          if (!cancelled && drift) setDriftStatus(drift);
        })
        .catch(() => {});
    };

    const startFallbackPolling = () => {
      if (cancelled || fallbackTimer !== undefined) return;
      pollOnce();
      fallbackTimer = window.setInterval(pollOnce, 3000);
    };

    if (typeof window.EventSource === "function") {
      try {
        eventSource = new window.EventSource("/api/events");
        const handleStreamEvent = (ev: MessageEvent) => {
          if (cancelled || !ev.data) return;
          try {
            const parsed = JSON.parse(ev.data);
            if (parsed.drift) {
              setDriftStatus(parsed.drift as SpecDriftStatus);
            }
            if (parsed.version) {
              applyVersionPayload(parsed.version);
            } else {
              setLiveSyncActive(true);
            }
          } catch {
            // Ignore malformed SSE frame
          }
        };
        eventSource.addEventListener("status", handleStreamEvent as EventListener);
        eventSource.onmessage = handleStreamEvent;
        eventSource.onerror = () => {
          if (eventSource) {
            eventSource.close();
            eventSource = null;
          }
          startFallbackPolling();
        };
      } catch {
        startFallbackPolling();
      }
    } else {
      startFallbackPolling();
    }

    return () => {
      cancelled = true;
      if (eventSource) {
        eventSource.close();
      }
      if (fallbackTimer !== undefined) {
        window.clearInterval(fallbackTimer);
      }
    };
  }, [isStaticBundle]);

  // Resolve xref:/<<ID>>/link:*.adoc[] and cross-entity badge clicks
  React.useEffect(() => {
    if (!data) return;
    const onNavigate = (event: Event) => {
      const { target, mode } = (event as CustomEvent<SpecNavDetail>).detail;
      const preferredTab: TabKey | undefined = mode === "reader" ? "catalog" : undefined;
      const spec = resolveSpecTarget(data.specs, target);
      if (spec) {
        routeToEntity(spec.id, preferredTab);
        return;
      }
      // Also support direct entity IDs (INV-*, CMP-*, DEC-*, MEM-*) that may be embedded inside a parent spec
      const trimmed = (target || "").trim();
      const upperTarget = trimmed.toUpperCase();
      if (
        upperTarget.startsWith("INV-") ||
        upperTarget.startsWith("CMP-") ||
        upperTarget.startsWith("CTR-") ||
        upperTarget.startsWith("CNT-") ||
        upperTarget.startsWith("DEC-") ||
        upperTarget.startsWith("MEM-")
      ) {
        routeToEntity(trimmed, preferredTab);
        return;
      }
      console.warn(`Eidos portal: cross-reference '${target}' does not match any loaded specification.`);
    };
    window.addEventListener(SPEC_NAV_EVENT, onNavigate);
    return () => window.removeEventListener(SPEC_NAV_EVENT, onNavigate);
  }, [data, routeToEntity]);

  const toggleSidebar = () => {
    setSidebarCollapsed((prev) => {
      const next = !prev;
      localStorage.setItem("eidos_sidebar_collapsed", String(next));
      return next;
    });
  };

  const toggleTheme = () => {
    setDarkMode((prev) => !prev);
  };

  // Build searchable items for CMD+K spotlight search with pre-indexed lowercased searchText
  const commandItems: CommandItem[] = React.useMemo(() => {
    if (!data) return [];
    const labelIndex = buildEntityLabelIndex(data);
    const items: CommandItem[] = [];
    const seenIds = new Set<string>();
    const extractHeadings = (body?: string) =>
      (body || "")
        .split("\n")
        .filter((l) => l.startsWith("="))
        .join(" ");

    // C4 Containers & Internal L3 Components
    data.components.forEach((c) => {
      seenIds.add(c.id);
      const headings = extractHeadings(c.description);
      const containerTitle = formatDisplayTitle(c.title, c.id);
      items.push({
        id: c.id,
        title: containerTitle,
        subtitle: c.responsibility || formatContainerType(c.container_type),
        searchText: `${c.id} ${c.title} ${c.source_path} ${c.responsibility || ""} ${headings}`.toLowerCase(),
        category: "components",
        raw: c,
      });
      (c.internal_components || []).forEach((ic) => {
        if (ic.id && !seenIds.has(ic.id)) {
          seenIds.add(ic.id);
          items.push({
            id: ic.id,
            title: formatDisplayTitle(ic.title, ic.id),
            subtitle: ic.responsibility ? `${containerTitle} • ${ic.responsibility}` : containerTitle,
            searchText: `${ic.id} ${ic.title || ""} ${ic.responsibility || ""} ${c.id} ${containerTitle}`.toLowerCase(),
            category: "components",
            raw: ic,
          });
        }
      });
    });

    // Boundary Contracts (CTR-*)
    (data.contracts || []).forEach((ct) => {
      seenIds.add(ct.id);
      const providerTitle = resolveEntityTitle(ct.container, labelIndex);
      items.push({
        id: ct.id,
        title: formatDisplayTitle(ct.title, ct.id),
        subtitle: providerTitle
          ? `${formatProtocol(ct.protocol, ct.custom_protocol)} • ${providerTitle}`
          : formatProtocol(ct.protocol, ct.custom_protocol),
        searchText: `${ct.id} ${ct.title} ${ct.protocol} ${ct.custom_protocol || ""} ${ct.container} ${providerTitle} ${extractHeadings(ct.description)}`.toLowerCase(),
        category: "contracts",
        raw: ct,
      });
    });

    // Architectural Decisions (DEC-*)
    (data.decisions || []).forEach((dec) => {
      if (dec.id && !seenIds.has(dec.id)) {
        seenIds.add(dec.id);
        const ownerTitle = resolveEntityTitle(dec.source_id, labelIndex, "Architecture");
        items.push({
          id: dec.id,
          title: formatDisplayTitle(dec.title, dec.id),
          subtitle: `${ownerTitle} • ${dec.decision?.slice(0, 80) || ""}`,
          searchText: `${dec.id} ${dec.title} ${dec.decision || ""} ${dec.rationale || ""} ${dec.source_id || ""} ${ownerTitle}`.toLowerCase(),
          category: "decisions",
          raw: dec,
        });
      }
    });

    // Invariants
    (data.invariants || []).forEach((inv) => {
      seenIds.add(inv.id);
      items.push({
        id: inv.id,
        title: humanizeInvariantTitle(inv),
        subtitle: inv.rule,
        searchText: `${inv.id} ${inv.title || ""} ${inv.category || ""} ${inv.rule || ""} ${inv.test_binding || ""}`.toLowerCase(),
        category: "invariants",
        raw: inv,
      });
    });

    // Deltas (including rejected)
    const deltasList = [
      ...(data.deltas?.proposed || []),
      ...(data.deltas?.in_review || []),
      ...(data.deltas?.approved || []),
      ...(data.deltas?.applied || []),
      ...(data.deltas?.rejected || []),
    ];
    deltasList.forEach((d) => {
      seenIds.add(d.id);
      items.push({
        id: d.id,
        title: formatDisplayTitle(d.title, d.id),
        subtitle: formatStatus(d.status),
        searchText: `${d.id} ${d.title} ${d.status} ${d.motivation || ""} ${extractHeadings(d.body)}`.toLowerCase(),
        category: "deltas",
        raw: d,
      });
    });

    // Policies
    (data.policies || []).forEach((pol) => {
      seenIds.add(pol.id);
      items.push({
        id: pol.id,
        title: formatDisplayTitle(pol.title, pol.id),
        subtitle: pol.invariants?.[0]?.rule || humanizeToken(pol.category),
        searchText: `${pol.id} ${pol.title} ${pol.category} ${extractHeadings(pol.body)}`.toLowerCase(),
        category: "policies",
        raw: pol,
      });
    });

    // Domains
    (data.domains || []).forEach((dom) => {
      seenIds.add(dom.id);
      items.push({
        id: dom.id,
        title: formatDisplayTitle(dom.title, dom.id),
        subtitle: dom.mission,
        searchText: `${dom.id} ${dom.title} ${dom.mission || ""} ${extractHeadings(dom.body)}`.toLowerCase(),
        category: "domains",
        raw: dom,
      });
    });

    // Capabilities
    (data.capabilities || []).forEach((cap) => {
      seenIds.add(cap.id);
      items.push({
        id: cap.id,
        title: formatDisplayTitle(cap.title, cap.id),
        subtitle: cap.summary,
        searchText: `${cap.id} ${cap.title || ""} ${cap.summary || ""} ${extractHeadings(cap.body)}`.toLowerCase(),
        category: "capabilities",
        raw: cap,
      });
    });

    // Personas
    (data.personas || []).forEach((per) => {
      seenIds.add(per.id);
      items.push({
        id: per.id,
        title: formatDisplayTitle(per.title, per.id),
        subtitle: per.role || humanizeToken(per.archetype),
        searchText: `${per.id} ${per.title} ${per.role || ""} ${extractHeadings(per.body)}`.toLowerCase(),
        category: "personas",
        raw: per,
      });
    });

    // Explorations
    (data.explorations || []).forEach((exp) => {
      seenIds.add(exp.id);
      items.push({
        id: exp.id,
        title: formatDisplayTitle(exp.title, exp.id),
        subtitle: `${formatStatus(exp.status)} • ${exp.hypothesis?.slice(0, 80) || ""}`,
        searchText: `${exp.id} ${exp.title} ${exp.status} ${exp.hypothesis || ""} ${extractHeadings(exp.body)}`.toLowerCase(),
        category: "explorations",
        raw: exp,
      });
    });

    // Team Operational Memories (MEM-*)
    (data.memories || []).forEach((mem) => {
      seenIds.add(mem.id);
      const targetsText = [
        ...(mem.targets?.entities || []),
        ...(mem.targets?.paths || []),
      ].join(" ");
      const memStateLabel =
        mem.status === "promoted"
          ? "Promoted"
          : mem.status === "draft"
          ? "Draft"
          : formatMemoryFreshness(mem.freshness);
      const cleanSummary = mem.summary ? formatHumanProse(mem.summary, labelIndex).slice(0, 80) : "";
      items.push({
        id: mem.id,
        title: formatHumanProse(formatDisplayTitle(mem.title, mem.id), labelIndex),
        subtitle: `${formatMemoryCategory(mem.category)} • ${memStateLabel}${cleanSummary ? ` • ${cleanSummary}` : ""}`,
        searchText: `${mem.id} ${mem.title} ${mem.category} ${mem.status} ${mem.freshness} ${mem.summary || ""} ${targetsText} ${extractHeadings(mem.body)}`.toLowerCase(),
        category: "memories",
        raw: mem,
      });
    });

    // Design entities (DS-*, CLT-*, UIC-*, SCR-*, FLOW-*)
    [
      ...(data.design_systems || []),
      ...(data.clients || []),
      ...(data.ui_components || []),
      ...(data.screens || []),
      ...(data.flows || []),
    ].forEach((de: any) => {
      if (de.id && !seenIds.has(de.id)) {
        seenIds.add(de.id);
        const sub =
          de.route ||
          (de.platform ? humanizeToken(de.platform) : "") ||
          (de.category ? humanizeToken(de.category) : "") ||
          (de.flow_type ? formatFlowType(de.flow_type) : "") ||
          "Design System";
        items.push({
          id: de.id,
          title: formatDisplayTitle(de.title, de.id),
          subtitle: sub,
          searchText: `${de.id} ${de.title || ""} ${de.route || ""} ${de.category || ""}`.toLowerCase(),
          category: "design",
          raw: de,
        });
      }
    });

    // Specs not already indexed under a specialized category
    data.specs.forEach((s) => {
      if (!seenIds.has(s.id)) {
        seenIds.add(s.id);
        items.push({
          id: s.id,
          title: formatDisplayTitle(s.title, s.id),
          subtitle: formatSpecType(s.type),
          searchText: `${s.id} ${s.title} ${s.path} ${extractHeadings(s.body)}`.toLowerCase(),
          category: "specs",
          raw: s,
        });
      }
    });

    return items;
  }, [data]);

  const handleCommandSelect = (item: CommandItem) => {
    if (item.category === "decisions") {
      const srcId = item.raw?.source_id || item.id;
      routeToEntity(srcId);
      return;
    }
    const nonce = Date.now();
    clearOtherSelections();
    if (item.category === "components" || item.category === "contracts") {
      setSelectedComponent({ id: item.id, nonce });
      setActiveTab("architecture", item.id);
    } else if (item.category === "deltas") {
      setSelectedDelta({ id: item.id, nonce });
      setActiveTab("deltas", item.id);
    } else if (item.category === "explorations") {
      setSelectedExploration({ id: item.id, nonce });
      setActiveTab("explorations", item.id);
    } else if (item.category === "memories") {
      setSelectedMemory({ id: item.id, nonce });
      setActiveTab("memory", item.id);
    } else if (item.category === "design") {
      setSelectedDesign({ id: item.id, nonce });
      setActiveTab("design", item.id);
    } else if (
      item.category === "policies" ||
      item.category === "domains" ||
      item.category === "capabilities" ||
      item.category === "personas" ||
      item.category === "invariants"
    ) {
      setSelectedBusiness({ id: item.id, nonce });
      setActiveTab("business", item.id);
    } else {
      setFocusSpec({ id: item.id, nonce });
      setActiveTab("catalog", item.id);
    }
  };

  if (!data) {
    return (
      <div className="flex h-screen w-screen items-center justify-center bg-background text-foreground text-xs">
        <div className="flex items-center gap-3">
          <div className="h-4 w-4 animate-spin rounded-full border-2 border-primary border-t-transparent" />
          <span>Loading documentation...</span>
        </div>
      </div>
    );
  }

  return (
    <EntityLabelProvider data={data}>
    <div className="flex min-h-screen w-full bg-background text-foreground antialiased portal-shell">
      {/* Sidebar Rail (UIC-PORTAL-SIDEBAR) */}
      <NavigationRail
        activeTab={activeTab}
        onTabChange={(t) => {
          clearOtherSelections();
          setActiveTab(t);
        }}
        collapsed={sidebarCollapsed}
        onToggleCollapse={toggleSidebar}
        darkMode={darkMode}
        onToggleDarkMode={toggleTheme}
        onOpenCommand={() => setCommandOpen(true)}
        totalSpecs={data.overview.total_specs}
        deltasCount={data.overview.deltas_count}
        explorationsCount={data.explorations?.length || data.overview.explorations_count || 0}
        memoriesCount={data.memories?.length || data.overview.memories_count || 0}
        memoryAttentionCount={
          (data.memory_audit?.stale || 0) + (data.memory_audit?.expired || 0)
        }
      />

      {/* Main Content Area */}
      <main className="flex-1 min-w-0 flex flex-col min-h-screen">
        {/* Top Header */}
        <header className="h-14 shrink-0 sticky top-0 z-30 flex items-center justify-between border-b border-border/70 bg-background/90 backdrop-blur-md px-6">
          <div className="flex items-center gap-2 text-xs">
            <span className="font-semibold text-muted-foreground">Eidos</span>
            <span className="text-border">/</span>
            <span className="font-semibold text-foreground">
              {formatTabLabel(activeTab)}
            </span>
          </div>
          <div className="flex items-center gap-3 text-[11px] text-muted-foreground">
            {(data.validation?.warnings?.length || 0) > 0 && (
              <button
                type="button"
                onClick={() => {
                  clearOtherSelections();
                  setActiveTab("home");
                }}
                className="px-2 py-0.5 rounded-full border text-[10px] font-semibold bg-amber-500/10 text-amber-500 border-amber-500/25 hover:bg-amber-500/20 cursor-pointer"
                title="View advisory validation warnings on the Home dashboard"
              >
                {data.validation?.warnings?.length}{" "}
                {data.validation?.warnings?.length === 1 ? "Advisory Warning" : "Advisory Warnings"}
              </button>
            )}
            {!isStaticBundle && (
              <>
                {driftStatus && (
                  <span
                    className={`px-2 py-0.5 rounded-full border text-[10px] font-semibold ${
                      driftStatus.is_clean && !driftStatus.drift_detected
                        ? "bg-emerald-500/10 text-emerald-500 border-emerald-500/25"
                        : "bg-amber-500/10 text-amber-500 border-amber-500/25"
                    }`}
                  >
                    {driftStatus.is_clean && !driftStatus.drift_detected
                      ? "Up to Date"
                      : "Sync Needed"}
                  </span>
                )}
                <div className="flex items-center gap-1.5">
                  <span
                    className={`h-2 w-2 rounded-full ${
                      liveSyncActive ? "bg-emerald-500 animate-pulse" : "bg-amber-500"
                    }`}
                  />
                  <span>{liveSyncActive ? "Live" : "Offline"}</span>
                </div>
              </>
            )}
          </div>
        </header>

        {/* Viewport Content */}
        <div
          className={`flex-1 w-full mx-auto ${
            activeTab === "catalog" ? "px-6 lg:px-8 py-6 max-w-[1800px]" : "p-6 max-w-7xl"
          }`}
        >
          <ViewErrorBoundary resetKey={activeTab}>
            {activeTab === "home" && (
              <HomeView
                data={data}
                driftStatus={driftStatus}
                isLiveMode={!isStaticBundle}
                onNavigateTab={(t: TabKey) => {
                  clearOtherSelections();
                  setActiveTab(t);
                }}
                onInspectSpec={(spec: any) => {
                  clearOtherSelections();
                  if (spec?.id) {
                    setFocusSpec({ id: spec.id, nonce: Date.now() });
                    setActiveTab("catalog", spec.id);
                  } else {
                    setActiveTab("catalog");
                  }
                }}
              />
            )}
            {activeTab === "architecture" && (
              <ArchitectureView
                data={data}
                darkMode={darkMode}
                initialComponentId={selectedComponent?.id}
                initialComponentNonce={selectedComponent?.nonce}
                onClearSelectedComponent={() => setSelectedComponent(null)}
              />
            )}
            {activeTab === "deltas" && (
              <DeltasView
                data={data}
                initialDeltaId={selectedDelta?.id}
                initialDeltaNonce={selectedDelta?.nonce}
                onClearSelectedDelta={() => setSelectedDelta(null)}
              />
            )}
            {activeTab === "explorations" && (
              <ExplorationsView
                data={data}
                initialSelectedId={selectedExploration?.id}
                initialSelectedNonce={selectedExploration?.nonce}
                onClearSelected={() => setSelectedExploration(null)}
                onNavigateDelta={(deltaId) => {
                  clearOtherSelections();
                  setSelectedDelta({ id: deltaId, nonce: Date.now() });
                  setActiveTab("deltas", deltaId);
                }}
              />
            )}
            {activeTab === "memory" && (
              <MemoryView
                data={data}
                initialSelectedId={selectedMemory?.id}
                initialSelectedNonce={selectedMemory?.nonce}
                onSelectMemory={(id) => {
                  clearOtherSelections();
                  setSelectedMemory(id ? { id, nonce: Date.now() } : null);
                  setActiveTab("memory", id || undefined);
                }}
                onClearSelected={() => {
                  setSelectedMemory(null);
                  setActiveTab("memory");
                }}
              />
            )}
            {activeTab === "catalog" && (
              <CatalogView
                data={data}
                focusSpecId={focusSpec?.id}
                focusNonce={focusSpec?.nonce}
                onFocusHandled={() => setFocusSpec(null)}
              />
            )}
            {activeTab === "business" && (
              <BusinessView
                data={data}
                initialSelectedId={selectedBusiness?.id}
                initialSelectedNonce={selectedBusiness?.nonce}
                onClearSelected={() => setSelectedBusiness(null)}
              />
            )}
            {activeTab === "design" && (
              <DesignView
                data={data}
                darkMode={darkMode}
                initialSelectedId={selectedDesign?.id}
                initialSelectedNonce={selectedDesign?.nonce}
                onClearSelected={() => setSelectedDesign(null)}
              />
            )}
          </ViewErrorBoundary>
        </div>
      </main>

      {/* Spotlight Command Dialog (CMD+K) */}
      <CommandDialog
        open={commandOpen}
        onOpenChange={setCommandOpen}
        items={commandItems}
        onSelect={handleCommandSelect}
      />
    </div>
    </EntityLabelProvider>
  );
}
