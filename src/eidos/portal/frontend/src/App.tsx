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
import { hydrateDeltaMutations, loadSpecChunk, registerSpecChunks } from "@/lib/specChunks";
import { safeDecodeURIComponent } from "@/lib/utils";
import {
  EntityLabelProvider,
  buildEntityLabelIndex,
  extractHeadingSearchText,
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
  looksLikeRawEntityId,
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

export function projectPortalData(raw: PortalData): PortalData {
  const bodyById = new Map<string, string>();
  const mutationsById = new Map<string, any[]>();
  (raw.specs || []).forEach((s) => {
    if (s.id && typeof s.body === "string" && s.body.length > 0) {
      bodyById.set(s.id, s.body);
    }
    if (s.id && Array.isArray(s.frontmatter?.mutations) && s.frontmatter.mutations.length > 0) {
      mutationsById.set(s.id, s.frontmatter.mutations);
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
      hydratedDeltas[k] = withBody(list).map((d) => {
        const fmMutations = mutationsById.get(d.id);
        if (!fmMutations) return d;
        const mergedMutations = hydrateDeltaMutations(d.mutations, fmMutations);
        return mergedMutations !== d.mutations ? { ...d, mutations: mergedMutations } : d;
      });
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

export function isEntityInTabCollection(
  data: PortalData | null,
  tab: TabKey,
  entityId: string
): boolean {
  if (!data || tab === "catalog" || tab === "home") return true;
  const upper = String(entityId ?? "").trim().toUpperCase();
  if (!upper) return false;
  const hasId = (list?: ReadonlyArray<{ id?: string }>): boolean =>
    Boolean(list?.some((item) => item?.id != null && String(item.id).toUpperCase() === upper));

  switch (tab) {
    case "architecture":
      return (
        hasId(data.components) ||
        (data.components || []).some((c) => hasId(c.internal_components)) ||
        hasId(data.contracts)
      );
    case "deltas":
      return Object.values(data.deltas || {}).some((list) => Array.isArray(list) && hasId(list));
    case "explorations":
      return hasId(data.explorations);
    case "memory":
      return hasId(data.memories);
    case "business":
      return (
        hasId(data.domains) ||
        hasId(data.capabilities) ||
        hasId(data.policies) ||
        hasId(data.personas) ||
        hasId(data.invariants)
      );
    case "design":
      return (
        hasId(data.design_systems) ||
        hasId(data.clients) ||
        hasId(data.screens) ||
        hasId(data.ui_components) ||
        hasId(data.flows)
      );
    default:
      return true;
  }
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

export function resolveTabForEntityId(rawId: string): TabKey {
  const upper = String(rawId || "").trim().toUpperCase();
  if (upper.startsWith("CNT-") || upper.startsWith("CMP-") || upper.startsWith("CTR-")) {
    return "architecture";
  }
  if (upper.startsWith("DLT-")) {
    return "deltas";
  }
  if (upper.startsWith("EXP-")) {
    return "explorations";
  }
  if (upper.startsWith("MEM-")) {
    return "memory";
  }
  if (
    upper.startsWith("DOM-") ||
    upper.startsWith("CAP-") ||
    upper.startsWith("POL-") ||
    upper.startsWith("PER-") ||
    upper.startsWith("INV-")
  ) {
    return "business";
  }
  if (
    upper.startsWith("DS-") ||
    upper.startsWith("CLT-") ||
    upper.startsWith("SCR-") ||
    upper.startsWith("UIC-") ||
    upper.startsWith("FLOW-")
  ) {
    return "design";
  }
  return "catalog";
}

const COMMAND_CATEGORY_TAB: Record<string, TabKey> = {
  components: "architecture",
  contracts: "architecture",
  deltas: "deltas",
  explorations: "explorations",
  memories: "memory",
  design: "design",
  policies: "business",
  domains: "business",
  capabilities: "business",
  personas: "business",
  invariants: "business",
  specs: "catalog",
};

export interface PortalSelectionState {
  tab: TabKey;
  id: string;
  nonce: number;
}

function safeGetStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function safeSetStorage(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Ignore SecurityError / QuotaExceededError in sandboxed iframes or storage-restricted browsers
  }
}

function safeReplaceHash(nextHash: string): void {
  if (typeof window === "undefined") return;
  try {
    if (window.location.hash !== nextHash) {
      window.history.replaceState(null, "", nextHash);
    }
  } catch {
    // Ignore SecurityError / DOMException in opaque null-origin sandboxed iframes
    // (e.g., sandbox="allow-scripts" without allow-same-origin)
  }
}

let lastRegisteredInitialPayload: PortalData | null = null;

export function App() {
  const isStaticBundle = Boolean(window.__EIDOS_DATA__);
  const [data, setData] = React.useState<PortalData | null>(() => {
    const rawInitial = window.__EIDOS_DATA__;
    if (!rawInitial) return null;
    if (rawInitial !== lastRegisteredInitialPayload) {
      lastRegisteredInitialPayload = rawInitial;
      registerSpecChunks(rawInitial.specs || []);
    }
    return projectPortalData(rawInitial);
  });

  const [activeTab, setActiveTabState] = React.useState<TabKey>(() => {
    return parseRouteHash(window.location.hash)?.tab || "home";
  });
  const [selection, setSelection] = React.useState<PortalSelectionState | null>(null);
  const selectionNonceRef = React.useRef<number>(0);
  const unmountedRef = React.useRef<boolean>(false);
  const dataRef = React.useRef<PortalData | null>(data);
  dataRef.current = data;

  React.useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
    };
  }, []);
  const [sidebarCollapsed, setSidebarCollapsed] = React.useState<boolean>(() => {
    return safeGetStorage("eidos_sidebar_collapsed") === "true";
  });
  const [darkMode, setDarkMode] = React.useState<boolean>(() => {
    const saved = safeGetStorage("eidos_theme");
    return saved ? saved === "dark" : true;
  });
  const [commandOpen, setCommandOpen] = React.useState<boolean>(false);
  const [liveSyncActive, setLiveSyncActive] = React.useState<boolean>(!isStaticBundle);
  const [driftStatus, setDriftStatus] = React.useState<SpecDriftStatus | null>(null);
  const initialLoadFailedRef = React.useRef<boolean>(false);

  const selectEntityOnTab = React.useCallback(
    (tab: TabKey, entityId?: string | null, options?: { syncHash?: boolean }) => {
      const trimmed = (entityId || "").trim();
      setActiveTabState(tab);
      setSelection((prev) => {
        if (!trimmed) return null;
        const nextNonce = prev
          ? Math.max(Date.now(), prev.nonce + 1, selectionNonceRef.current + 1)
          : Math.max(Date.now(), selectionNonceRef.current + 1);
        selectionNonceRef.current = nextNonce;
        return { tab, id: trimmed, nonce: nextNonce };
      });
      if (options?.syncHash !== false) {
        const nextHash = trimmed ? `#/${tab}/${encodeURIComponent(trimmed)}` : `#/${tab}`;
        safeReplaceHash(nextHash);
      }
    },
    []
  );

  const clearSelectionForTab = React.useCallback((tab: TabKey, syncHash = true) => {
    setSelection((prev) => (prev?.tab === tab ? null : prev));
    if (syncHash && typeof window !== "undefined" && window.location.hash.startsWith(`#/${tab}/`)) {
      safeReplaceHash(`#/${tab}`);
    }
  }, []);

  const routeToEntity = React.useCallback(
    (rawId: string, preferredTab?: TabKey) => {
      const id = rawId.trim();
      if (!id) return;
      const upper = id.toUpperCase();
      const hasStandaloneSpec = Boolean(resolveSpecTarget(data?.specs || [], id));

      if (preferredTab === "catalog" && (hasStandaloneSpec || (!upper.startsWith("DEC-") && !upper.startsWith("INV-")))) {
        selectEntityOnTab("catalog", id);
        return;
      }

      if (upper.startsWith("DEC-")) {
        const matchedDec = (data?.decisions || []).find(
          (d) => d?.id != null && String(d.id).toUpperCase() === upper
        );
        const ownerId = String(matchedDec?.source_id ?? matchedDec?.source_entity ?? "").trim();
        if (ownerId && ownerId.toUpperCase() !== upper) {
          const ownerTab: TabKey =
            matchedDec?.source_type === "persona"
              ? "business"
              : resolveTabForEntityId(ownerId);
          if (
            ownerTab !== "catalog" &&
            data &&
            !isEntityInTabCollection(data, ownerTab, ownerId) &&
            resolveSpecTarget(data.specs, ownerId)
          ) {
            selectEntityOnTab("catalog", ownerId);
            return;
          }
          selectEntityOnTab(ownerTab, ownerId);
          return;
        }
      }

      const targetTab =
        preferredTab && preferredTab !== "catalog" ? preferredTab : resolveTabForEntityId(id);
      if (
        targetTab !== "catalog" &&
        data &&
        !isEntityInTabCollection(data, targetTab, id) &&
        hasStandaloneSpec
      ) {
        selectEntityOnTab("catalog", id);
        return;
      }
      selectEntityOnTab(targetTab, id);
    },
    [data, selectEntityOnTab]
  );

  // Sync URL hash (#/<tab>/<entity-id>) on initial load and hashchange (DEC-PORTAL-HASH-ROUTING)
  React.useEffect(() => {
    const applyHash = () => {
      const parsed = parseRouteHash(window.location.hash);
      if (!parsed) return;
      selectEntityOnTab(parsed.tab, parsed.entityId, { syncHash: false });
    };
    applyHash();
    window.addEventListener("hashchange", applyHash);
    return () => window.removeEventListener("hashchange", applyHash);
  }, [selectEntityOnTab]);

  // Reconcile direct URL deep-links (e.g. #/architecture/CMP-ORPHAN) to Catalog Docs Reader
  // when the referenced spec exists in data.specs but is absent from the typed tab collection.
  React.useEffect(() => {
    if (!data || !selection) return;
    if (selection.tab === "catalog" || selection.tab === "home") return;
    if (
      !isEntityInTabCollection(data, selection.tab, selection.id) &&
      resolveSpecTarget(data.specs, selection.id)
    ) {
      selectEntityOnTab("catalog", selection.id);
    }
  }, [data, selection, selectEntityOnTab]);

  // Sync theme to <html> element
  React.useEffect(() => {
    if (darkMode) {
      document.documentElement.classList.add("dark");
      document.documentElement.classList.remove("light");
      safeSetStorage("eidos_theme", "dark");
    } else {
      document.documentElement.classList.remove("dark");
      document.documentElement.classList.add("light");
      safeSetStorage("eidos_theme", "light");
    }
  }, [darkMode]);

  // Load data from /api/data if not pre-injected in window.__EIDOS_DATA__
  React.useEffect(() => {
    if (!data && !isStaticBundle) {
      let cancelled = false;
      let retryTimer: number | undefined;
      initialLoadFailedRef.current = false;

      const scheduleRetry = () => {
        if (cancelled || dataRef.current || retryTimer !== undefined) return;
        retryTimer = window.setTimeout(() => {
          retryTimer = undefined;
          if (!cancelled && !dataRef.current) {
            attemptLoad();
          }
        }, 2000);
      };

      const attemptLoad = () => {
        fetch("/api/data")
          .then((res) => {
            if (!res.ok) {
              throw new Error(`HTTP ${res.status}`);
            }
            return res.json();
          })
          .then((payload: PortalData | null) => {
            if (cancelled) return;
            if (payload && typeof payload === "object" && payload.overview) {
              initialLoadFailedRef.current = false;
              registerSpecChunks(payload.specs || []);
              setData(projectPortalData(payload));
            } else {
              initialLoadFailedRef.current = true;
              scheduleRetry();
            }
          })
          .catch((err) => {
            if (!cancelled) {
              initialLoadFailedRef.current = true;
              scheduleRetry();
            }
            console.warn("Could not load /api/data:", err);
          });
      };

      attemptLoad();
      return () => {
        cancelled = true;
        if (retryTimer !== undefined) {
          window.clearTimeout(retryTimer);
        }
      };
    }
  }, [data, isStaticBundle]);

  // Hydrate lazily fetched static ./specs/<id>.json chunks into PortalData state on deep-link / entity selection
  React.useEffect(() => {
    if (!isStaticBundle) return;
    const activeEntityId = selection?.id;
    if (!activeEntityId) return;
    const resolvedTarget = dataRef.current
      ? resolveSpecTarget(dataRef.current.specs, activeEntityId)
      : null;
    const chunkTargetId = resolvedTarget?.id || activeEntityId;
    loadSpecChunk(chunkTargetId, resolvedTarget?.body_chunk).then((loaded) => {
      if (unmountedRef.current || !loaded) return;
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
          frontmatter: loaded.frontmatter
            ? { ...(nextSpecs[idx].frontmatter || {}), ...loaded.frontmatter }
            : nextSpecs[idx].frontmatter,
        };
        return projectPortalData({ ...prev, specs: nextSpecs });
      });
    });
  }, [isStaticBundle, selection?.id, selection?.nonce]);

  // Real-time SSE live drift & version sync (/api/events) with graceful fallback to /api/version + /api/drift polling
  React.useEffect(() => {
    if (isStaticBundle) return;
    let lastSig = "";
    let inflightSig = "";
    let reloadSeq = 0;
    let activeReloadController: AbortController | null = null;
    let cancelled = false;
    let fallbackTimer: number | undefined;
    let eventSource: EventSource | null = null;

    const applyVersionPayload = (ver: any) => {
      if (!ver || cancelled) return;
      const sig = `${ver.count}:${ver.max_mtime_ns}:${ver.total_size}`;
      const needsInitialRecovery = !dataRef.current && initialLoadFailedRef.current;
      if (!lastSig && !needsInitialRecovery) {
        lastSig = sig;
        setLiveSyncActive(true);
        return;
      }
      if (lastSig !== sig || needsInitialRecovery) {
        if (inflightSig === sig) {
          return;
        }
        const mySeq = ++reloadSeq;
        if (activeReloadController) {
          activeReloadController.abort();
        }
        const controller =
          typeof AbortController === "function" ? new AbortController() : null;
        activeReloadController = controller;
        inflightSig = sig;
        fetch("/api/data", controller ? { signal: controller.signal } : undefined)
          .then((r) => {
            if (!r.ok) {
              throw new Error(`HTTP ${r.status}`);
            }
            return r.json();
          })
          .then((payload: PortalData | null) => {
            if (!cancelled && mySeq === reloadSeq && payload && typeof payload === "object" && payload.overview) {
              lastSig = sig;
              initialLoadFailedRef.current = false;
              registerSpecChunks(payload.specs || []);
              setData(projectPortalData(payload));
              setLiveSyncActive(true);
            }
          })
          .catch(() => {
            // Keep lastSig unchanged so subsequent version ticks retry the failed reload
          })
          .finally(() => {
            if (mySeq === reloadSeq) {
              inflightSig = "";
              activeReloadController = null;
            }
          });
        return;
      }
      if (inflightSig) {
        reloadSeq += 1;
        inflightSig = "";
        if (activeReloadController) {
          activeReloadController.abort();
          activeReloadController = null;
        }
      }
      setLiveSyncActive(true);
    };

    const pollOnce = () => {
      fetch("/api/version")
        .then((r) => {
          if (!r.ok) {
            throw new Error(`HTTP ${r.status}`);
          }
          return r.json();
        })
        .then((ver) => {
          if (ver) applyVersionPayload(ver);
        })
        .catch(() => {
          if (!cancelled) setLiveSyncActive(false);
        });
      fetch("/api/drift")
        .then((r) => {
          if (!r.ok) {
            throw new Error(`HTTP ${r.status}`);
          }
          return r.json();
        })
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
      inflightSig = "";
      if (activeReloadController) {
        activeReloadController.abort();
        activeReloadController = null;
      }
      if (eventSource) {
        eventSource.close();
      }
      if (fallbackTimer !== undefined) {
        window.clearInterval(fallbackTimer);
      }
    };
  }, [isStaticBundle]);

  // Resolve relative .md links, #SPEC-ID links, and cross-entity badge clicks
  React.useEffect(() => {
    if (!data) return;
    const onNavigate = (event: Event) => {
      const { target, mode, sourcePath } = (event as CustomEvent<SpecNavDetail>).detail;
      const preferredTab: TabKey | undefined = mode === "reader" ? "catalog" : undefined;
      const spec = resolveSpecTarget(data.specs, target, sourcePath);
      if (spec) {
        routeToEntity(spec.id, preferredTab);
        return;
      }
      // Also support direct canonical entity IDs (POL-*, CAP-*, INV-*, CMP-*, DEC-*, MEM-*, DS-*, FLOW-*, etc.)
      const trimmed = (target || "").trim();
      const upper = trimmed.toUpperCase();
      if (looksLikeRawEntityId(upper)) {
        routeToEntity(upper, preferredTab);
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
      safeSetStorage("eidos_sidebar_collapsed", String(next));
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
    const extractHeadings = extractHeadingSearchText;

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
      const decId = String(dec?.id ?? "");
      if (decId && !seenIds.has(decId)) {
        seenIds.add(decId);
        const ownerTitle = resolveEntityTitle(dec.source_id, labelIndex, "Architecture");
        const decSummary = String(dec.decision ?? "").slice(0, 80);
        items.push({
          id: decId,
          title: formatDisplayTitle(dec.title, decId),
          subtitle: `${ownerTitle} • ${decSummary}`,
          searchText: `${decId} ${dec.title ?? ""} ${dec.decision ?? ""} ${dec.rationale ?? ""} ${dec.source_id ?? ""} ${ownerTitle}`.toLowerCase(),
          category: "decisions",
          raw: dec,
        });
      }
    });

    // Invariants
    (data.invariants || []).forEach((inv) => {
      const invId = String(inv?.id ?? "");
      seenIds.add(invId);
      items.push({
        id: invId,
        title: humanizeInvariantTitle(inv),
        subtitle: String(inv.rule ?? ""),
        searchText: `${invId} ${inv.title ?? ""} ${inv.category ?? ""} ${inv.rule ?? ""} ${inv.test_binding ?? ""}`.toLowerCase(),
        category: "invariants",
        raw: inv,
      });
    });

    // Deltas (including rejected, archived, and any custom status buckets)
    const deltasList = Object.values(data.deltas || {}).flatMap((bucket) =>
      Array.isArray(bucket) ? bucket : []
    );
    deltasList.forEach((d) => {
      const deltaId = String(d?.id ?? "");
      if (!deltaId || seenIds.has(deltaId)) return;
      seenIds.add(deltaId);
      items.push({
        id: deltaId,
        title: formatDisplayTitle(d.title, deltaId),
        subtitle: formatStatus(d.status),
        searchText: `${deltaId} ${d.title ?? ""} ${d.status ?? ""} ${d.motivation ?? ""} ${extractHeadings(d.body)}`.toLowerCase(),
        category: "deltas",
        raw: d,
      });
    });

    // Policies
    (data.policies || []).forEach((pol) => {
      const polId = String(pol?.id ?? "");
      seenIds.add(polId);
      items.push({
        id: polId,
        title: formatDisplayTitle(pol.title, polId),
        subtitle: String(pol.invariants?.[0]?.rule ?? "") || humanizeToken(pol.category),
        searchText: `${polId} ${pol.title ?? ""} ${pol.category ?? ""} ${extractHeadings(pol.body)}`.toLowerCase(),
        category: "policies",
        raw: pol,
      });
    });

    // Domains
    (data.domains || []).forEach((dom) => {
      const domId = String(dom?.id ?? "");
      seenIds.add(domId);
      items.push({
        id: domId,
        title: formatDisplayTitle(dom.title, domId),
        subtitle: String(dom.mission ?? ""),
        searchText: `${domId} ${dom.title ?? ""} ${dom.mission ?? ""} ${extractHeadings(dom.body)}`.toLowerCase(),
        category: "domains",
        raw: dom,
      });
    });

    // Capabilities
    (data.capabilities || []).forEach((cap) => {
      const capId = String(cap?.id ?? "");
      seenIds.add(capId);
      items.push({
        id: capId,
        title: formatDisplayTitle(cap.title, capId),
        subtitle: String(cap.summary ?? ""),
        searchText: `${capId} ${cap.title ?? ""} ${cap.summary ?? ""} ${extractHeadings(cap.body)}`.toLowerCase(),
        category: "capabilities",
        raw: cap,
      });
    });

    // Personas
    (data.personas || []).forEach((per) => {
      const perId = String(per?.id ?? "");
      seenIds.add(perId);
      items.push({
        id: perId,
        title: formatDisplayTitle(per.title, perId),
        subtitle: String(per.role ?? "") || humanizeToken(per.archetype),
        searchText: `${perId} ${per.title ?? ""} ${per.role ?? ""} ${extractHeadings(per.body)}`.toLowerCase(),
        category: "personas",
        raw: per,
      });
    });

    // Explorations
    (data.explorations || []).forEach((exp) => {
      const expId = String(exp?.id ?? "");
      seenIds.add(expId);
      const hypSummary = String(exp.hypothesis ?? "").slice(0, 80);
      items.push({
        id: expId,
        title: formatDisplayTitle(exp.title, expId),
        subtitle: `${formatStatus(exp.status)} • ${hypSummary}`,
        searchText: `${expId} ${exp.title ?? ""} ${exp.status ?? ""} ${exp.hypothesis ?? ""} ${extractHeadings(exp.body)}`.toLowerCase(),
        category: "explorations",
        raw: exp,
      });
    });

    // Team Operational Memories (MEM-*)
    (data.memories || []).forEach((mem) => {
      const memId = String(mem?.id ?? "");
      seenIds.add(memId);
      const targetsText = [
        ...(Array.isArray(mem.targets?.entities) ? mem.targets.entities : []),
        ...(Array.isArray(mem.targets?.paths) ? mem.targets.paths : []),
      ].join(" ");
      const memStateLabel =
        mem.status === "promoted"
          ? "Promoted"
          : mem.status === "draft"
          ? "Draft"
          : formatMemoryFreshness(mem.freshness);
      const cleanSummary = mem.summary ? formatHumanProse(mem.summary, labelIndex).slice(0, 80) : "";
      items.push({
        id: memId,
        title: formatHumanProse(formatDisplayTitle(mem.title, memId), labelIndex),
        subtitle: `${formatMemoryCategory(mem.category)} • ${memStateLabel}${cleanSummary ? ` • ${cleanSummary}` : ""}`,
        searchText: `${memId} ${mem.title ?? ""} ${mem.category ?? ""} ${mem.status ?? ""} ${mem.freshness ?? ""} ${mem.summary ?? ""} ${targetsText} ${extractHeadings(mem.body)}`.toLowerCase(),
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
      const deId = String(de?.id ?? "");
      if (deId && !seenIds.has(deId)) {
        seenIds.add(deId);
        const sub =
          String(de.route ?? "") ||
          (de.platform ? humanizeToken(de.platform) : "") ||
          (de.category ? humanizeToken(de.category) : "") ||
          (de.flow_type ? formatFlowType(de.flow_type) : "") ||
          "Design System";
        items.push({
          id: deId,
          title: formatDisplayTitle(de.title, deId),
          subtitle: sub,
          searchText: `${deId} ${de.title ?? ""} ${de.route ?? ""} ${de.category ?? ""}`.toLowerCase(),
          category: "design",
          raw: de,
        });
      }
    });

    // Specs not already indexed under a specialized category
    (data.specs || []).forEach((s) => {
      const specId = String(s?.id ?? "");
      if (specId && !seenIds.has(specId)) {
        seenIds.add(specId);
        items.push({
          id: specId,
          title: formatDisplayTitle(s.title, specId),
          subtitle: formatSpecType(s.type),
          searchText: `${specId} ${s.title ?? ""} ${s.path ?? ""} ${extractHeadings(s.body)}`.toLowerCase(),
          category: "specs",
          raw: s,
        });
      }
    });

    return items;
  }, [data]);

  const handleCommandSelect = (item: CommandItem) => {
    if (item.category === "decisions") {
      if (item.raw?.source_type === "persona" && item.raw?.source_id) {
        selectEntityOnTab("business", item.raw.source_id);
        return;
      }
      routeToEntity(item.raw?.source_id || item.id);
      return;
    }
    const targetTab =
      COMMAND_CATEGORY_TAB[item.category || ""] || resolveTabForEntityId(item.id);
    selectEntityOnTab(targetTab, item.id);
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
        onTabChange={(t) => selectEntityOnTab(t)}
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
                onClick={() => selectEntityOnTab("home")}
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
                onNavigateTab={(t: TabKey) => selectEntityOnTab(t)}
                onInspectSpec={(spec: any) => selectEntityOnTab("catalog", spec?.id || null)}
              />
            )}
            {activeTab === "architecture" && (
              <ArchitectureView
                data={data}
                darkMode={darkMode}
                initialComponentId={selection?.tab === "architecture" ? selection.id : undefined}
                initialComponentNonce={
                  selection?.tab === "architecture" ? selection.nonce : undefined
                }
                onClearSelectedComponent={() => clearSelectionForTab("architecture")}
              />
            )}
            {activeTab === "deltas" && (
              <DeltasView
                data={data}
                initialDeltaId={selection?.tab === "deltas" ? selection.id : undefined}
                initialDeltaNonce={selection?.tab === "deltas" ? selection.nonce : undefined}
                onClearSelectedDelta={() => clearSelectionForTab("deltas")}
              />
            )}
            {activeTab === "explorations" && (
              <ExplorationsView
                data={data}
                initialSelectedId={selection?.tab === "explorations" ? selection.id : undefined}
                initialSelectedNonce={
                  selection?.tab === "explorations" ? selection.nonce : undefined
                }
                onClearSelected={() => clearSelectionForTab("explorations")}
                onNavigateDelta={(deltaId) => selectEntityOnTab("deltas", deltaId)}
              />
            )}
            {activeTab === "memory" && (
              <MemoryView
                data={data}
                initialSelectedId={selection?.tab === "memory" ? selection.id : undefined}
                initialSelectedNonce={selection?.tab === "memory" ? selection.nonce : undefined}
                onSelectMemory={(id) => selectEntityOnTab("memory", id)}
                onClearSelected={() => clearSelectionForTab("memory")}
              />
            )}
            {activeTab === "catalog" && (
              <CatalogView
                data={data}
                focusSpecId={selection?.tab === "catalog" ? selection.id : undefined}
                focusNonce={selection?.tab === "catalog" ? selection.nonce : undefined}
                onFocusHandled={() => clearSelectionForTab("catalog", false)}
              />
            )}
            {activeTab === "business" && (
              <BusinessView
                data={data}
                initialSelectedId={selection?.tab === "business" ? selection.id : undefined}
                initialSelectedNonce={selection?.tab === "business" ? selection.nonce : undefined}
                onClearSelected={() => clearSelectionForTab("business")}
              />
            )}
            {activeTab === "design" && (
              <DesignView
                data={data}
                darkMode={darkMode}
                initialSelectedId={selection?.tab === "design" ? selection.id : undefined}
                initialSelectedNonce={selection?.tab === "design" ? selection.nonce : undefined}
                onClearSelected={() => clearSelectionForTab("design")}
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
