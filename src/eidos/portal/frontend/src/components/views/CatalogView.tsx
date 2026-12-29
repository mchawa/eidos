import * as React from "react";
import {
  BookOpen,
  ChevronDown,
  ChevronRight,
  ListTree,
  Search,
  Table as TableIcon,
  X,
} from "lucide-react";
import { SpecReader } from "@/components/ui/SpecReader";
import {
  requestSpecNavigation,
  resolveSpecTarget,
} from "@/lib/specNav";
import {
  extractHeadingSearchText,
  formatDisplayTitle,
  formatSpecType,
  resolveEntityTitle,
  useEntityLabels,
} from "@/lib/presentation";
import { cn } from "@/lib/utils";
import {
  SPEC_CATEGORIES,
  buildCatalogHierarchy,
  buildCollapsedAllMap,
  buildExpandedAllMap,
  flattenOrderedSpecs,
  type HierarchyBranch,
  type OrderedSpecEntry,
} from "./catalog/catalogTree";
import { CatalogTableViews } from "./catalog/CatalogTableViews";
import type { PortalData, SpecItem } from "@/types";

export {
  findMatchingSpecs,
  type HierarchyBranch,
  type SpecCategoryDefinition,
  type SubGroupNode,
} from "./catalog/catalogTree";

export interface CatalogViewProps {
  data: PortalData;
  /** Spec ID to open in the reader (set by in-portal xref / mode='reader' navigation). */
  focusSpecId?: string;
  focusNonce?: number;
  onFocusHandled?: () => void;
}

export function CatalogView({ data, focusSpecId, focusNonce, onFocusHandled }: CatalogViewProps) {
  const labelIndex = useEntityLabels();
  const [searchQuery, setSearchQuery] = React.useState("");
  const [selectedType, setSelectedType] = React.useState("all");
  const [viewMode, setViewMode] = React.useState<"reader" | "hierarchy" | "flat">("reader");
  const [selectedSpecId, setSelectedSpecId] = React.useState<string>(() => {
    if (focusSpecId) return focusSpecId;
    const sys = data.specs.find((s) => s.type === "product/system");
    return sys?.id || data.specs[0]?.id || "";
  });
  const searchInputRef = React.useRef<HTMLInputElement>(null);
  const readerPaneRef = React.useRef<HTMLDivElement>(null);

  // Bind '/' shortcut to focus #catalogSearchInput when no text input is active
  React.useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
      const active = document.activeElement;
      if (
        active instanceof HTMLInputElement ||
        active instanceof HTMLTextAreaElement ||
        active instanceof HTMLSelectElement ||
        (active as HTMLElement | null)?.isContentEditable
      ) {
        return;
      }
      e.preventDefault();
      searchInputRef.current?.focus();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  const specTypes = React.useMemo(() => {
    const set = new Set<string>();
    data.specs.forEach((s) => set.add(s.type));
    return Array.from(set).sort((a, b) =>
      formatSpecType(a).localeCompare(formatSpecType(b))
    );
  }, [data.specs]);

  const specSearchMap = React.useMemo(() => {
    const map = new Map<string, string>();
    data.specs.forEach((s) => {
      const headings = extractHeadingSearchText(s.body);
      const fmSummary = [
        s.frontmatter?.responsibility,
        s.frontmatter?.summary,
        s.frontmatter?.mission,
        s.frontmatter?.rule,
      ]
        .filter(Boolean)
        .join(" ");
      map.set(
        s.id,
        `${s.id} ${s.title} ${s.path} ${s.type} ${formatSpecType(s.type)} ${headings} ${fmSummary}`.toLowerCase()
      );
    });
    return map;
  }, [data.specs]);

  const filteredSpecs = React.useMemo(() => {
    const q = searchQuery.toLowerCase().trim();
    return data.specs.filter((s) => {
      const matchesType = selectedType === "all" || s.type === selectedType;
      const matchesSearch =
        !q ||
        (specSearchMap.get(s.id)?.includes(q) ?? false) ||
        String(s.id ?? "").toLowerCase().includes(q) ||
        String(s.title ?? "").toLowerCase().includes(q) ||
        String(s.path ?? "").toLowerCase().includes(q);
      return matchesType && matchesSearch;
    });
  }, [data.specs, searchQuery, selectedType, specSearchMap]);

  const resolveSpecSection = React.useCallback(
    (spec: SpecItem): string => {
      const fm = spec.frontmatter || {};
      if (fm.domain) return resolveEntityTitle(String(fm.domain), labelIndex, undefined, spec.path);
      if (fm.container) return resolveEntityTitle(String(fm.container), labelIndex, undefined, spec.path);
      if (fm.design_system) return resolveEntityTitle(String(fm.design_system), labelIndex, undefined, spec.path);
      const cat = SPEC_CATEGORIES.find((c) => c.types.includes(spec.type));
      return cat?.name || "General";
    },
    [labelIndex]
  );

  const hierarchicalBranches = React.useMemo<HierarchyBranch[]>(
    () => buildCatalogHierarchy(filteredSpecs, data.specs),
    [filteredSpecs, data.specs]
  );

  // Flatten ordered entries for breadcrumbs and Prev/Next book navigation
  const orderedSpecs = React.useMemo<OrderedSpecEntry[]>(
    () => flattenOrderedSpecs(hierarchicalBranches),
    [hierarchicalBranches]
  );

  const [expandedNodes, setExpandedNodes] = React.useState<Record<string, boolean>>(() => {
    const initial: Record<string, boolean> = {};
    SPEC_CATEGORIES.forEach((c) => {
      // Keep heavy historical branches collapsed by default in the left docs tree
      initial[c.id] = c.id !== "deltas";
    });
    return initial;
  });

  const [pendingExpandSpecId, setPendingExpandSpecId] = React.useState<string | null>(null);

  const syncCatalogHash = React.useCallback((specId: string) => {
    const trimmed = String(specId ?? "").trim();
    if (!trimmed || typeof window === "undefined") return;
    const nextHash = `#/catalog/${encodeURIComponent(trimmed)}`;
    if (window.location.hash !== nextHash) {
      try {
        window.history.replaceState(null, "", nextHash);
      } catch {
        // Ignore SecurityError in sandboxed / opaque-origin environments
      }
    }
  }, []);

  const activateSpecEntry = React.useCallback(
    (target: SpecItem, options?: { syncHash?: boolean }) => {
      setSelectedSpecId(target.id);
      setViewMode("reader");
      if (options?.syncHash !== false) {
        syncCatalogHash(target.id);
      }
      const entry = orderedSpecs.find((e) => e.spec.id === target.id);
      if (entry) {
        setPendingExpandSpecId(null);
        setExpandedNodes((prev) => ({
          ...prev,
          [entry.branchId]: true,
          [entry.subgroupId]: true,
        }));
      } else {
        setPendingExpandSpecId(target.id);
        if (searchQuery) setSearchQuery("");
        if (selectedType !== "all" && target.type !== selectedType) {
          setSelectedType("all");
        }
      }
    },
    [orderedSpecs, searchQuery, selectedType, syncCatalogHash]
  );

  React.useEffect(() => {
    if (!pendingExpandSpecId) return;
    const entry = orderedSpecs.find((e) => e.spec.id === pendingExpandSpecId);
    if (entry) {
      setExpandedNodes((prev) => ({
        ...prev,
        [entry.branchId]: true,
        [entry.subgroupId]: true,
      }));
      setPendingExpandSpecId(null);
    }
  }, [pendingExpandSpecId, orderedSpecs]);

  // Open the spec targeted by a relative .md link, #SPEC-ID, or mode='reader' click
  React.useEffect(() => {
    if (!focusSpecId) return;
    const target = resolveSpecTarget(data.specs, focusSpecId);
    if (target) {
      activateSpecEntry(target);
    }
    onFocusHandled?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusSpecId, focusNonce]);

  React.useEffect(() => {
    if (searchQuery.trim()) {
      setExpandedNodes(buildExpandedAllMap(hierarchicalBranches));
    }
  }, [searchQuery, hierarchicalBranches]);

  const activeSpec = React.useMemo(() => {
    const exact = data.specs.find((s) => s.id === selectedSpecId);
    if (exact) return exact;
    return orderedSpecs[0]?.spec || data.specs[0] || null;
  }, [data.specs, selectedSpecId, orderedSpecs]);

  const activeIndex = React.useMemo(
    () => (activeSpec ? orderedSpecs.findIndex((e) => e.spec.id === activeSpec.id) : -1),
    [orderedSpecs, activeSpec]
  );

  const activeEntry = activeIndex >= 0 ? orderedSpecs[activeIndex] : null;
  const prevEntry = activeIndex > 0 ? orderedSpecs[activeIndex - 1] : null;
  const nextEntry = activeIndex >= 0 && activeIndex < orderedSpecs.length - 1 ? orderedSpecs[activeIndex + 1] : null;

  const selectDocForReading = React.useCallback(
    (specRef: string, sourcePath?: string) => {
      const cleaned = specRef.trim();
      if (!cleaned) return;
      const effectiveSourcePath = sourcePath ?? activeSpec?.path;
      const matchedSpec = resolveSpecTarget(data.specs, cleaned, effectiveSourcePath);

      if (!matchedSpec) {
        const upper = cleaned.toUpperCase();
        if (upper.startsWith("INV-") || upper.startsWith("DEC-")) {
          requestSpecNavigation(cleaned, {
            mode: "entity",
            ...(effectiveSourcePath ? { sourcePath: effectiveSourcePath } : {}),
          });
        } else {
          requestSpecNavigation(cleaned, {
            mode: "reader",
            ...(effectiveSourcePath ? { sourcePath: effectiveSourcePath } : {}),
          });
        }
        return;
      }

      activateSpecEntry(matchedSpec);
      readerPaneRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
    },
    [data.specs, activeSpec?.path, activateSpecEntry]
  );

  const toggleTreeGridRow = (nodeKey: string, defaultExpanded = false) => {
    setExpandedNodes((prev) => {
      const current = prev[nodeKey] ?? defaultExpanded;
      return {
        ...prev,
        [nodeKey]: !current,
      };
    });
  };

  const expandAllTreeGrid = () => {
    setExpandedNodes(buildExpandedAllMap(hierarchicalBranches));
  };

  const collapseAllTreeGrid = () => {
    setExpandedNodes(buildCollapsedAllMap(hierarchicalBranches));
  };

  const activeBreadcrumb = React.useMemo(() => {
    if (!activeEntry) return undefined;
    const crumbs = [activeEntry.branchName];
    if (!activeEntry.isParent && activeEntry.subgroupName && activeEntry.subgroupName !== activeEntry.branchName) {
      crumbs.push(activeEntry.subgroupName);
    }
    return crumbs;
  }, [activeEntry]);

  return (
    <div className="space-y-4 animate-in fade-in duration-200">
      {/* Compact Borderless Top Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-border/70">
        <div className="flex flex-wrap items-center gap-2.5 flex-1">
          {/* Search Box */}
          <div className="relative flex-1 min-w-[200px] max-w-sm">
            <Search className="h-3.5 w-3.5 text-muted-foreground absolute left-3 top-1/2 -translate-y-1/2" aria-hidden="true" />
            <input
              ref={searchInputRef}
              id="catalogSearchInput"
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search documents..."
              className="w-full bg-muted/40 border border-border/80 text-xs rounded-lg pl-8.5 pr-12 py-1.5 text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary"
            />
            {searchQuery ? (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                aria-label="Clear search"
                className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground cursor-pointer"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            ) : (
              <kbd
                id="catalogSearchKbd"
                className="absolute right-2.5 top-1/2 -translate-y-1/2 font-mono text-[10px] text-muted-foreground bg-card border border-border/80 px-1.5 py-0.5 rounded"
              >
                /
              </kbd>
            )}
          </div>

          {/* Category Filter */}
          <div className="tree-select-wrapper">
            <label htmlFor="catalogTypeFilter" className="sr-only">
              Category
            </label>
            <select
              id="catalogTypeFilter"
              aria-label="Filter documents by category"
              value={selectedType}
              onChange={(e) => setSelectedType(e.target.value)}
              className="bg-muted/40 border border-border/80 text-xs rounded-lg px-2.5 py-1.5 text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
            >
              <option value="all">All Categories ({data.specs.length})</option>
              {specTypes.map((t) => (
                <option key={t} value={t}>
                  {formatSpecType(t)}
                </option>
              ))}
            </select>
          </div>

          {/* Match pill count */}
          <span
            id="catalogSearchMatchPill"
            className="text-xs text-muted-foreground px-2 py-0.5 rounded-full bg-muted/50"
          >
            {filteredSpecs.length} {filteredSpecs.length === 1 ? "document" : "documents"}
          </span>
        </div>

        {/* View Mode & Hierarchy Controls */}
        <div className="flex items-center gap-2 text-xs">
          <div className="flex items-center bg-muted/50 p-0.5 rounded-lg border border-border/60">
            <button
              type="button"
              onClick={() => setViewMode("reader")}
              className={cn(
                "flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer",
                viewMode === "reader"
                  ? "bg-card text-foreground font-semibold shadow-xs"
                  : "text-muted-foreground hover:text-foreground"
              )}
              title="Docs Reader"
            >
              <BookOpen className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
              <span>Docs Reader</span>
            </button>
            <button
              type="button"
              onClick={() => setViewMode("hierarchy")}
              className={cn(
                "flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer",
                viewMode === "hierarchy"
                  ? "bg-card text-foreground font-semibold shadow-xs"
                  : "text-muted-foreground hover:text-foreground"
              )}
              title="Tree Table"
            >
              <ListTree className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Tree</span>
            </button>
            <button
              type="button"
              onClick={() => setViewMode("flat")}
              className={cn(
                "flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer",
                viewMode === "flat"
                  ? "bg-card text-foreground font-semibold shadow-xs"
                  : "text-muted-foreground hover:text-foreground"
              )}
              title="List View"
            >
              <TableIcon className="h-3.5 w-3.5" aria-hidden="true" />
              <span>List</span>
            </button>
          </div>

          {viewMode !== "flat" && (
            <>
              <span className="text-border">|</span>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={expandAllTreeGrid}
                  className="px-2 py-1 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer text-xs"
                >
                  Expand All
                </button>
                <button
                  type="button"
                  onClick={collapseAllTreeGrid}
                  className="px-2 py-1 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer text-xs"
                >
                  Collapse All
                </button>
              </div>
            </>
          )}
        </div>
      </div>

      {/* MODE 1 (DEFAULT): 3-Pane Docs-Style Split Reader */}
      {viewMode === "reader" ? (
        <div
          id="catalogDocsReader"
          className="flex flex-col lg:flex-row items-start gap-6 min-h-[70vh]"
        >
          {/* Left Pane: Collapsible Documentation Navigation Tree */}
          <aside
            aria-label="Specification directory"
            className="w-full lg:w-64 xl:w-68 shrink-0 lg:sticky lg:top-16 lg:max-h-[calc(100vh-5.5rem)] lg:overflow-y-auto lg:pr-3.5 lg:border-r lg:border-border/60 space-y-2 pb-6"
          >
            {filteredSpecs.length === 0 ? (
              <p className="py-6 text-xs text-muted-foreground text-center">
                No documents match "{searchQuery}".
              </p>
            ) : (
              hierarchicalBranches.map((branch) => {
                if (branch.total === 0) return null;
                const isCatExpanded = Boolean(expandedNodes[branch.id]);
                const BranchIcon = branch.icon;

                return (
                  <div key={branch.id} className="space-y-0.5">
                    <button
                      type="button"
                      aria-expanded={isCatExpanded}
                      onClick={() => toggleTreeGridRow(branch.id)}
                      className="w-full flex items-center justify-between gap-2 px-2 py-1.5 rounded-lg text-xs font-bold text-foreground hover:bg-muted/60 transition-colors cursor-pointer"
                    >
                      <span className="flex items-center gap-2 min-w-0">
                        {isCatExpanded ? (
                          <ChevronDown className="h-3.5 w-3.5 text-muted-foreground shrink-0" aria-hidden="true" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5 text-muted-foreground shrink-0" aria-hidden="true" />
                        )}
                        <BranchIcon className={cn("h-3.5 w-3.5 shrink-0", branch.color)} aria-hidden="true" />
                        <span className="truncate">{branch.name}</span>
                      </span>
                      <span className="text-[10px] font-medium text-muted-foreground shrink-0">
                        {branch.total}
                      </span>
                    </button>

                    {isCatExpanded && (
                      <div className="pl-3 space-y-0.5 border-l border-border/50 ml-3">
                        {branch.subgroups.map((subgroup) => {
                          const hasChildren = subgroup.specs.length > 0;
                          const isSgExpanded = expandedNodes[subgroup.id] !== false;
                          const isParentActive = subgroup.parentSpec && activeSpec?.id === subgroup.parentSpec.id;

                          return (
                            <div key={subgroup.id} className="space-y-0.5">
                              <div className="flex items-center gap-1">
                                {hasChildren ? (
                                  <button
                                    type="button"
                                    aria-label={`Toggle ${subgroup.name}`}
                                    aria-expanded={isSgExpanded}
                                    onClick={() => toggleTreeGridRow(subgroup.id, true)}
                                    className="p-1 rounded text-muted-foreground hover:text-foreground cursor-pointer shrink-0"
                                  >
                                    {isSgExpanded ? (
                                      <ChevronDown className="h-3 w-3" aria-hidden="true" />
                                    ) : (
                                      <ChevronRight className="h-3 w-3" aria-hidden="true" />
                                    )}
                                  </button>
                                ) : (
                                  <span className="w-5 shrink-0" />
                                )}

                                {subgroup.parentSpec ? (
                                  <button
                                    type="button"
                                    onClick={() => selectDocForReading(subgroup.parentSpec!.id)}
                                    aria-current={isParentActive ? "page" : undefined}
                                    className={cn(
                                      "flex-1 text-left px-2 py-1 rounded-md text-xs truncate transition-colors cursor-pointer",
                                      isParentActive
                                        ? "bg-accent text-foreground font-semibold"
                                        : "text-foreground/90 font-medium hover:bg-muted/60 hover:text-foreground"
                                    )}
                                    title={formatDisplayTitle(subgroup.parentSpec.title, subgroup.parentSpec.id)}
                                  >
                                    {formatDisplayTitle(subgroup.parentSpec.title, subgroup.parentSpec.id)}
                                  </button>
                                ) : (
                                  <button
                                    type="button"
                                    onClick={() => toggleTreeGridRow(subgroup.id, true)}
                                    className="flex-1 text-left px-1.5 py-1 rounded-md text-[11px] font-semibold uppercase tracking-wider text-muted-foreground hover:text-foreground truncate cursor-pointer"
                                  >
                                    {subgroup.name} ({subgroup.specs.length})
                                  </button>
                                )}
                              </div>

                              {isSgExpanded && hasChildren && (
                                <div className="pl-5 space-y-0.5">
                                  {subgroup.specs.map((spec) => {
                                    const isCurrent = activeSpec?.id === spec.id;
                                    const title = formatDisplayTitle(spec.title, spec.id);
                                    return (
                                      <button
                                        key={spec.id}
                                        type="button"
                                        onClick={() => selectDocForReading(spec.id)}
                                        aria-current={isCurrent ? "page" : undefined}
                                        className={cn(
                                          "w-full flex items-center gap-2 px-2 py-1 rounded-md text-xs text-left transition-colors cursor-pointer",
                                          isCurrent
                                            ? "bg-accent text-foreground font-semibold"
                                            : "text-muted-foreground hover:text-foreground hover:bg-muted/50"
                                        )}
                                        title={spec.is_valid === false ? `${title} (Needs Attention)` : title}
                                      >
                                        <span
                                          className={cn(
                                            "h-1.5 w-1.5 rounded-full shrink-0",
                                            isCurrent
                                              ? "bg-foreground"
                                              : spec.is_valid === false
                                              ? "bg-red-500"
                                              : "bg-border"
                                          )}
                                          aria-hidden="true"
                                        />
                                        <span className="truncate">{title}</span>
                                        {spec.is_valid === false && (
                                          <span className="sr-only">Needs Attention</span>
                                        )}
                                      </button>
                                    );
                                  })}
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </aside>

          {/* Center & Right Panes: Inline Borderless SpecReader */}
          <div ref={readerPaneRef} className="flex-1 min-w-0 pt-1 scroll-mt-20">
            {activeSpec ? (
              <SpecReader
                spec={activeSpec}
                breadcrumb={activeBreadcrumb}
                prevSpec={
                  prevEntry
                    ? {
                        id: prevEntry.spec.id,
                        title: formatDisplayTitle(prevEntry.spec.title, prevEntry.spec.id),
                        type: prevEntry.spec.type,
                      }
                    : null
                }
                nextSpec={
                  nextEntry
                    ? {
                        id: nextEntry.spec.id,
                        title: formatDisplayTitle(nextEntry.spec.title, nextEntry.spec.id),
                        type: nextEntry.spec.type,
                      }
                    : null
                }
                onNavigateDoc={selectDocForReading}
              />
            ) : (
              <div className="py-16 text-center text-sm text-muted-foreground">
                Select a specification from the directory to start reading.
              </div>
            )}
          </div>
        </div>
      ) : (
        <CatalogTableViews
          viewMode={viewMode}
          searchQuery={searchQuery}
          filteredSpecs={filteredSpecs}
          hierarchicalBranches={hierarchicalBranches}
          expandedNodes={expandedNodes}
          onToggleRow={toggleTreeGridRow}
          onSelectDoc={selectDocForReading}
          resolveSpecSection={resolveSpecSection}
        />
      )}
    </div>
  );
}
