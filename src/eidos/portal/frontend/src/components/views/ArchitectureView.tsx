import * as React from "react";
import { useBodyScrollLock } from "@/hooks/useBodyScrollLock";
import { renderMermaidSvg, sanitizeMermaidCode } from "@/lib/mermaid";
import { applySvgNaturalSizing, useDiagramPanZoom } from "@/lib/mermaidStage";
import { requestSpecNavigation } from "@/lib/specNav";
import {
  applyC4ConnectionHighlight,
  applyC4HeatmapOverlay,
  computeCenterPanForNode,
  computeFullPageZoom,
  getSvgNodeBoxInRootSpace,
  parseMermaidEdges,
  resolveSvgNodeId,
  restoreC4SvgStyles,
  type C4ConnectionHighlightResult,
  type HighlightDirection,
} from "@/lib/c4Highlight";
import {
  formatDisplayTitle,
  resolveEntityTitle,
  useEntityLabels,
} from "@/lib/presentation";
import { cn } from "@/lib/utils";
import type { PortalData, SpecComponent, SpecContract } from "@/types";
import { ArchitectureCatalogCards } from "./architecture/ArchitectureCatalogCards";
import { ArchitectureHeader } from "./architecture/ArchitectureHeader";
import { ArchitectureInspectorDrawer } from "./architecture/ArchitectureInspectorDrawer";
import { C4DiagramCanvas } from "./architecture/C4DiagramCanvas";
import {
  C4_DIAGRAM_NODE_SELECTOR,
  applyBlastRadiusSvgHighlight,
  buildHighlightOptions,
  computeBlastRadiusReport,
  extractContainerDepIds,
  extractMermaidNodeCoreId,
  isExcludedC4Element,
  queryC4DiagramNodes,
  resolveC4DiagramNode,
  sanitizeNodeSlug,
  type C4ResolvedNodeMatch,
} from "./architecture/c4NodeResolver";

export {
  extractContainerDepIds,
  extractMermaidNodeCoreId,
  resolveC4DiagramNode,
  type C4ResolvedNodeMatch,
};

export interface ArchitectureViewProps {
  data: PortalData;
  darkMode?: boolean;
  initialComponentId?: string;
  initialComponentNonce?: number;
  onClearSelectedComponent?: () => void;
}

export function ArchitectureView({
  data,
  darkMode = true,
  initialComponentId,
  initialComponentNonce,
  onClearSelectedComponent,
}: ArchitectureViewProps) {
  const labelIndex = useEntityLabels();
  const [level, setLevelState] = React.useState<1 | 2 | 3>(1);
  const [selectedContainerId, setSelectedContainerId] = React.useState<string>(
    data.components[0]?.id || ""
  );
  React.useEffect(() => {
    const list = data.components || [];
    if (list.length === 0) {
      if (selectedContainerId) setSelectedContainerId("");
      return;
    }
    if (!selectedContainerId || !list.some((c) => c.id === selectedContainerId)) {
      setSelectedContainerId(list[0].id);
    }
  }, [data.components, selectedContainerId]);
  const [isExpanded, setIsExpanded] = React.useState<boolean>(false);
  const [isFullPage, setIsFullPage] = React.useState<boolean>(false);
  const minZoomBound = isFullPage ? 0.25 : 0.35;
  const maxZoomBound = isFullPage ? 4.0 : 3.0;
  const {
    containerRef,
    diagramRef,
    zoom,
    setZoom,
    pan,
    setPan,
    hasMovedRef,
    autoFit: autoFitDiagram,
    stageHandlers,
  } = useDiagramPanZoom({
    padding: 80,
    minZoom: minZoomBound,
    maxZoom: maxZoomBound,
    autoFitMinZoom: 0.25,
    autoFitMaxZoom: 1.0,
    emptySvgZoom: 1.1,
    wheelStep: 0.1,
    wheelZoom: "always",
    moveThresholdPx: 4,
  });
  const [highlightedNodeId, setHighlightedNodeId] = React.useState<string>("");
  const [highlightDirection, setHighlightDirection] = React.useState<HighlightDirection>("all");
  const [focusClickMode, setFocusClickMode] = React.useState<boolean>(false);
  const [connectionSummary, setConnectionSummary] = React.useState<C4ConnectionHighlightResult | null>(null);
  const [inspectorOpen, setInspectorOpen] = React.useState<boolean>(false);
  const [inspectedComponentId, setInspectedComponentId] = React.useState<string | null>(null);
  const [focusedSubComponentId, setFocusedSubComponentId] = React.useState<string | null>(null);
  const [expandedSubSpecIds, setExpandedSubSpecIds] = React.useState<Record<string, boolean>>({});
  const [inspectedContractId, setInspectedContractId] = React.useState<string | null>(null);

  const inspectedComponent = React.useMemo<SpecComponent | null>(
    () => (inspectedComponentId ? (data.components || []).find((c) => c.id === inspectedComponentId) || null : null),
    [data.components, inspectedComponentId]
  );
  const inspectedContract = React.useMemo<SpecContract | null>(
    () => (inspectedContractId ? (data.contracts || []).find((ct) => ct.id === inspectedContractId) || null : null),
    [data.contracts, inspectedContractId]
  );
  const setInspectedContract = React.useCallback((ctr: SpecContract | null) => {
    if (ctr) {
      setInspectorOpen(false);
      setInspectedComponentId(null);
      setFocusedSubComponentId(null);
      setExpandedSubSpecIds({});
    }
    setInspectedContractId(ctr ? ctr.id : null);
  }, []);

  React.useEffect(() => {
    if (inspectedComponentId && !inspectedComponent) {
      setInspectorOpen(false);
      setInspectedComponentId(null);
      setFocusedSubComponentId(null);
      onClearSelectedComponent?.();
    }
    if (inspectedContractId && !inspectedContract) {
      setInspectedContractId(null);
      onClearSelectedComponent?.();
    }
  }, [inspectedComponentId, inspectedComponent, inspectedContractId, inspectedContract, onClearSelectedComponent]);
  const [blastTargetId, setBlastTargetId] = React.useState<string>("");
  const [heatmapEnabled, setHeatmapEnabled] = React.useState<boolean>(false);
  const [diagramError, setDiagramError] = React.useState<string | null>(null);
  const pendingHighlightNodeRef = React.useRef<string | null>(null);

  const governanceHotspots = React.useMemo(() => data.governance_health?.hotspots || [], [data.governance_health]);
  const shadowBoundaryViolations = React.useMemo(
    () => data.governance_health?.shadow_boundary_violations || [],
    [data.governance_health]
  );

  const selectHighlightNode = React.useCallback((nodeId: string) => {
    setHighlightedNodeId(nodeId);
    if (nodeId) setBlastTargetId("");
  }, []);
  const selectBlastTarget = React.useCallback((targetId: string) => {
    setBlastTargetId(targetId);
    if (targetId) setHighlightedNodeId("");
  }, []);

  const selectedContainerTitle = React.useMemo(() => {
    const comp = data.components.find((c) => c.id === selectedContainerId);
    return comp
      ? formatDisplayTitle(comp.title, comp.id)
      : resolveEntityTitle(selectedContainerId, labelIndex, "Container");
  }, [data.components, selectedContainerId, labelIndex]);

  const openC4Inspector = React.useCallback((comp: SpecComponent, subCompId?: string | null) => {
    setFocusedSubComponentId(subCompId || null);
    setExpandedSubSpecIds({});
    setInspectedComponentId(comp.id);
    setInspectorOpen(true);
  }, []);

  const closeC4Inspector = React.useCallback(() => {
    setInspectorOpen(false);
    setInspectedComponentId(null);
    setFocusedSubComponentId(null);
    setExpandedSubSpecIds({});
    onClearSelectedComponent?.();
  }, [onClearSelectedComponent]);

  const setC4Level = React.useCallback(
    (lvl: 1 | 2 | 3, preservePendingHighlight = false) => {
      if (!preservePendingHighlight) {
        pendingHighlightNodeRef.current = null;
        setHighlightedNodeId("");
      }
      setLevelState(lvl);
      setZoom(1);
    },
    [setZoom]
  );

  const drillDownToContainer = React.useCallback(
    (cid: string, preservePendingHighlight = false) => {
      if (!preservePendingHighlight) {
        pendingHighlightNodeRef.current = null;
        setHighlightedNodeId("");
      }
      setSelectedContainerId(cid);
      setLevelState(3);
      setZoom(1);
    },
    [setZoom]
  );

  const inspectArchitectureEntityById = React.useCallback(
    (entityId: string, options?: { drillLevel3?: boolean }): boolean => {
      const lower = entityId.toLowerCase();
      const ctrMatch =
        (data.contracts || []).find((ct) => ct.id === entityId) ??
        (data.contracts || []).find((ct) => ct.id.toLowerCase() === lower);
      if (ctrMatch) {
        setInspectedContract(ctrMatch);
        return true;
      }
      const cntMatch =
        (data.components || []).find((c) => c.id === entityId) ??
        (data.components || []).find((c) => c.id.toLowerCase() === lower);
      if (cntMatch) {
        setInspectedContract(null);
        openC4Inspector(cntMatch, null);
        return true;
      }
      for (const c of data.components || []) {
        const sub =
          (c.internal_components || []).find((ic) => ic.id === entityId) ??
          (c.internal_components || []).find((ic) => ic.id?.toLowerCase() === lower);
        if (sub) {
          setInspectedContract(null);
          if (options?.drillLevel3) {
            drillDownToContainer(c.id);
          }
          openC4Inspector(c, sub.id);
          return true;
        }
      }
      return false;
    },
    [data.components, data.contracts, drillDownToContainer, openC4Inspector, setInspectedContract]
  );

  const lastConsumedArchKeyRef = React.useRef<string | null>(null);
  const prevInitialArchIdRef = React.useRef<string | null>(initialComponentId || null);
  React.useEffect(() => {
    if (!initialComponentId) {
      const hadInitial = prevInitialArchIdRef.current !== null;
      prevInitialArchIdRef.current = null;
      lastConsumedArchKeyRef.current = null;
      if (hadInitial) {
        setInspectorOpen(false);
        setInspectedComponentId(null);
        setFocusedSubComponentId(null);
        setInspectedContractId(null);
      }
      return;
    }
    prevInitialArchIdRef.current = initialComponentId;
    const key = `${initialComponentId}:${initialComponentNonce ?? 0}`;
    if (lastConsumedArchKeyRef.current === key) return;
    lastConsumedArchKeyRef.current = key;
    inspectArchitectureEntityById(initialComponentId, { drillLevel3: true });
  }, [initialComponentId, initialComponentNonce, inspectArchitectureEntityById]);

  const blastRadiusReport = React.useMemo(() => computeBlastRadiusReport(blastTargetId, data.edges), [blastTargetId, data.edges]);

  const currentDiagramSource = React.useMemo(() => {
    if (level === 1) return data.diagrams.c4_context || "graph TD\nUser[User]-->System[System]";
    if (level === 2) return data.diagrams.c4_containers || "graph TD\nCore[System]";
    const compMap = data.diagrams.c4_components || {};
    return compMap[selectedContainerId] || `graph TD\n${sanitizeNodeSlug(selectedContainerId || "System")}["${selectedContainerTitle}"]`;
  }, [level, selectedContainerId, selectedContainerTitle, data.diagrams]);

  const parsedDiagram = React.useMemo(() => parseMermaidEdges(currentDiagramSource), [currentDiagramSource]);
  const highlightOptions = React.useMemo(() => buildHighlightOptions(parsedDiagram.nodeIds, currentDiagramSource, data), [parsedDiagram.nodeIds, currentDiagramSource, data]);
  const selectedHighlightOption = React.useMemo(() => highlightOptions.find((opt) => opt.nodeId === highlightedNodeId) || null, [highlightOptions, highlightedNodeId]);

  const applyDiagramHighlights = React.useCallback(() => {
    const svgRoot = diagramRef.current?.querySelector("svg") || diagramRef.current;
    if (!svgRoot) return;

    if (highlightedNodeId) {
      const result = applyC4ConnectionHighlight(svgRoot, {
        selectedNodeId: highlightedNodeId,
        direction: highlightDirection,
        parsedEdges: parsedDiagram.edges,
        knownNodeIds: parsedDiagram.nodeIds,
      });
      setConnectionSummary(result);
      return;
    }

    restoreC4SvgStyles(svgRoot);
    setConnectionSummary(null);

    if (!blastRadiusReport) return;

    applyBlastRadiusSvgHighlight(svgRoot, blastRadiusReport, parsedDiagram);
  }, [diagramRef, highlightedNodeId, highlightDirection, parsedDiagram, blastRadiusReport]);

  const applyDiagramHeatmap = React.useCallback(() => {
    const svgRoot = diagramRef.current?.querySelector("svg") || diagramRef.current;
    if (!svgRoot) return;
    applyC4HeatmapOverlay(svgRoot, {
      enabled: heatmapEnabled && level > 1,
      level,
      hotspots: governanceHotspots,
      knownNodeIds: parsedDiagram.nodeIds,
    });
  }, [diagramRef, heatmapEnabled, level, governanceHotspots, parsedDiagram.nodeIds]);

  React.useEffect(() => {
    applyDiagramHighlights();
  }, [applyDiagramHighlights, level, selectedContainerId]);

  React.useEffect(() => {
    applyDiagramHeatmap();
  }, [applyDiagramHeatmap, level, selectedContainerId]);

  const activeTiers = React.useMemo(() => {
    const tierMap = new Map<string, { id: string; name: string }>();
    data.components.forEach((c) => {
      if (c.tier && !tierMap.has(c.tier)) {
        tierMap.set(c.tier, { id: c.tier, name: c.tier_name || c.tier });
      }
    });
    return Array.from(tierMap.values());
  }, [data.components]);

  const applyFullPageZoom = React.useCallback(
    (targetNodeId?: string) => {
      if (!diagramRef.current || !containerRef.current) return;
      const svgEl = diagramRef.current.querySelector("svg");
      if (!svgEl) return;

      const { width: svgWidth, height: svgHeight } = applySvgNaturalSizing(svgEl, diagramRef.current);
      const nextZoom = computeFullPageZoom(
        { width: svgWidth, height: svgHeight },
        {
          width: containerRef.current.clientWidth || window.innerWidth,
          height: containerRef.current.clientHeight || window.innerHeight,
        }
      );

      let nextPan = { x: 0, y: 0 };
      const focusNode = targetNodeId ?? highlightedNodeId;
      if (focusNode && svgWidth > 0 && svgHeight > 0) {
        const nodeEls = Array.from(svgEl.querySelectorAll("g.node, .node"));
        const matchEl = nodeEls.find(
          (el) => resolveSvgNodeId(el, parsedDiagram.nodeIds) === focusNode
        );
        if (matchEl) {
          const nodeBox = getSvgNodeBoxInRootSpace(svgEl, matchEl);
          if (nodeBox) {
            nextPan = computeCenterPanForNode(
              { width: svgWidth, height: svgHeight },
              nodeBox,
              nextZoom
            );
          }
        }
      }

      setZoom(nextZoom);
      setPan(nextPan);
    },
    [containerRef, diagramRef, highlightedNodeId, parsedDiagram.nodeIds, setPan, setZoom]
  );

  const enterFullPage = React.useCallback(() => {
    setIsFullPage(true);
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        applyFullPageZoom();
      });
    });
  }, [applyFullPageZoom]);

  const exitFullPage = React.useCallback(() => {
    setIsFullPage(false);
    requestAnimationFrame(() => {
      autoFitDiagram();
    });
  }, [autoFitDiagram]);

  useBodyScrollLock(isFullPage);

  React.useEffect(() => {
    if (!isFullPage) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (inspectorOpen || inspectedContract) return;
        e.preventDefault();
        exitFullPage();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isFullPage, inspectorOpen, inspectedContract, exitFullPage]);

  const highlightEntityOnDiagram = (
    targetLevel: 2 | 3,
    mermaidNodeId: string,
    containerId?: string
  ) => {
    closeC4Inspector();
    setBlastTargetId("");
    if (targetLevel === 2) {
      if (level === 2) {
        selectHighlightNode(mermaidNodeId);
      } else {
        pendingHighlightNodeRef.current = mermaidNodeId;
        setC4Level(2, true);
      }
      return;
    }
    if (targetLevel === 3 && containerId) {
      if (level === 3 && selectedContainerId === containerId) {
        selectHighlightNode(mermaidNodeId);
      } else {
        pendingHighlightNodeRef.current = mermaidNodeId;
        drillDownToContainer(containerId, true);
      }
    }
  };

  const decorateC4Nodes = React.useCallback(() => {
    if (!diagramRef.current) return;
    const nodes = queryC4DiagramNodes(diagramRef.current);

    nodes.forEach((node) => {
      node.classList.add("cursor-pointer");
      const matched = resolveC4DiagramNode(
        {
          nodeId: node.getAttribute("data-id") || node.id || "",
          text: node.textContent || "",
        },
        data,
        { level, selectedContainerId }
      );

      if (level === 1) {
        if (matched?.kind === "system") {
          node.setAttribute("data-c4-entity", matched.entityId);
          node.setAttribute("title", "Click to explore System Containers");
        }
      } else if (level === 2) {
        if (matched?.kind === "container") {
          node.setAttribute("data-c4-entity", matched.entityId);
          node.setAttribute("title", `Click to explore ${matched.label} components`);
        } else {
          node.setAttribute("title", "Click a container to explore its components");
        }
      } else if (level === 3) {
        if (matched?.kind === "container") {
          node.setAttribute("data-c4-entity", matched.entityId);
          node.setAttribute("title", `Click to open ${matched.label}`);
        } else if (matched?.kind === "contract") {
          node.setAttribute("data-c4-entity", matched.entityId);
          node.setAttribute("title", `Click to view ${matched.label}`);
        } else {
          if (matched?.kind === "subcomponent" && matched.entityId) {
            node.setAttribute("data-c4-entity", matched.entityId);
          }
          node.setAttribute("title", "Click to view component details");
        }
      }
    });
  }, [diagramRef, level, data, selectedContainerId]);

  const handleDiagramClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (hasMovedRef.current) return;
    const target = e.target as Element | null;
    if (!target || !diagramRef.current) return;

    const candidate = target.closest(C4_DIAGRAM_NODE_SELECTOR);
    const node = candidate && !isExcludedC4Element(candidate) ? candidate : null;
    if (!node || !diagramRef.current.contains(node)) return;
    e.stopPropagation();

    if (focusClickMode || e.shiftKey || e.altKey) {
      const resolvedNid = resolveSvgNodeId(node, parsedDiagram.nodeIds);
      if (resolvedNid) {
        selectHighlightNode(resolvedNid === highlightedNodeId ? "" : resolvedNid);
      }
      return;
    }

    const matched = resolveC4DiagramNode(
      {
        nodeId: node.getAttribute("data-id") || node.id || "",
        text: node.textContent || "",
        entityAttr: node.getAttribute("data-c4-entity") || "",
      },
      data,
      { level, selectedContainerId }
    );

    if (level === 1) {
      if (matched?.kind === "system") {
        setC4Level(2);
      }
      return;
    }

    if (level === 2) {
      if (matched?.kind === "container") {
        drillDownToContainer(matched.entityId);
      }
      return;
    }

    if (level === 3) {
      if (matched?.kind === "container") {
        drillDownToContainer(matched.entityId);
        return;
      }
      if (matched?.kind === "contract") {
        setInspectedContract(matched.contract);
        return;
      }
      const currentComp = data.components.find((c) => c.id === selectedContainerId);
      if (currentComp) {
        openC4Inspector(
          currentComp,
          matched?.kind === "subcomponent" ? matched.entityId || null : null
        );
      }
    }
  };

  const applyHighlightsRef = React.useRef(applyDiagramHighlights);
  applyHighlightsRef.current = applyDiagramHighlights;
  const applyHeatmapRef = React.useRef(applyDiagramHeatmap);
  applyHeatmapRef.current = applyDiagramHeatmap;
  const applyFullPageZoomRef = React.useRef(applyFullPageZoom);
  applyFullPageZoomRef.current = applyFullPageZoom;
  const isFullPageRef = React.useRef(isFullPage);
  isFullPageRef.current = isFullPage;

  React.useEffect(() => {
    let isCancelled = false;
    const renderDiagram = async () => {
      if (!diagramRef.current) return;
      try {
        setDiagramError(null);
        const safeSource = sanitizeMermaidCode(currentDiagramSource);
        const { svg } = await renderMermaidSvg(
          "c4",
          safeSource || "graph TD\nSYS[System]",
          darkMode
        );
        if (!isCancelled && diagramRef.current) {
          diagramRef.current.innerHTML = svg;
          const svgEl = diagramRef.current.querySelector("svg");
          if (svgEl) {
            svgEl.style.maxWidth = "none";
          }
          decorateC4Nodes();
          applyHeatmapRef.current();
          if (pendingHighlightNodeRef.current) {
            const pending = pendingHighlightNodeRef.current;
            pendingHighlightNodeRef.current = null;
            selectHighlightNode(pending);
          } else {
            applyHighlightsRef.current();
          }
          requestAnimationFrame(() => {
            if (isFullPageRef.current) {
              applyFullPageZoomRef.current();
            } else {
              autoFitDiagram();
            }
          });
        }
      } catch (err) {
        if (!isCancelled) {
          if (diagramRef.current) {
            diagramRef.current.replaceChildren();
          }
          setDiagramError("Unable to render architecture diagram.");
          console.warn("Architecture diagram render error:", err);
        }
      }
    };

    renderDiagram();
    return () => {
      isCancelled = true;
    };
  }, [
    currentDiagramSource,
    darkMode,
    level,
    selectedContainerId,
    autoFitDiagram,
    decorateC4Nodes,
    diagramRef,
    selectHighlightNode,
  ]);

  const inspectHighlightedEntity = () => {
    const eid = selectedHighlightOption?.entityId;
    if (!eid) return;
    if (inspectArchitectureEntityById(eid)) return;
    if (isFullPage) {
      exitFullPage();
    }
    requestSpecNavigation(eid);
  };

  return (
    <div className="space-y-4">
      {/* Promoted In-Place C4 Diagram Stage (inline or fixed z-[45] Full Page dialog) */}
      <div
        id="c4DiagramStage"
        role={isFullPage ? "dialog" : undefined}
        aria-modal={isFullPage ? true : undefined}
        aria-label={isFullPage ? "Full-Page C4 Architecture Diagram" : undefined}
        className={cn(
          isFullPage
            ? "fixed inset-0 sm:inset-2 z-[45] flex flex-col rounded-none sm:rounded-2xl bg-background/95 backdrop-blur-md border border-border shadow-2xl overflow-hidden p-3 sm:p-4 gap-2.5"
            : "space-y-4"
        )}
      >
        <ArchitectureHeader
          level={level}
          components={data.components}
          selectedContainerId={selectedContainerId}
          selectedContainerTitle={selectedContainerTitle}
          activeTiers={activeTiers}
          labelIndex={labelIndex}
          onSelectLevel={(lvl) => setC4Level(lvl)}
          onSelectContainer={(cid) => drillDownToContainer(cid)}
          highlight={{
            options: highlightOptions,
            selectedNodeId: highlightedNodeId,
            direction: highlightDirection,
            focusClickMode,
            onSelectNode: selectHighlightNode,
            onChangeDirection: setHighlightDirection,
            onToggleFocusClickMode: () => setFocusClickMode((prev) => !prev),
          }}
          heatmap={{
            enabled: heatmapEnabled,
            hasMetrics: governanceHotspots.length > 0,
            shadowBoundaryViolations,
            onToggle: () => setHeatmapEnabled((prev) => !prev),
          }}
          viewport={{
            zoom,
            isExpanded,
            isFullPage,
            onZoomOut: () => setZoom((z) => Math.max(minZoomBound, +(z - 0.15).toFixed(2))),
            onZoomIn: () => setZoom((z) => Math.min(maxZoomBound, +(z + 0.15).toFixed(2))),
            onAutoFit: autoFitDiagram,
            onResetZoom: () => {
              setZoom(1);
              setPan({ x: 0, y: 0 });
            },
            onToggleExpand: () => {
              setIsExpanded((prev) => !prev);
              setTimeout(autoFitDiagram, 150);
            },
            onEnterFullPage: enterFullPage,
            onExitFullPage: exitFullPage,
          }}
        />

        <C4DiagramCanvas
          containerRef={containerRef}
          diagramRef={diagramRef}
          stageHandlers={stageHandlers}
          pan={pan}
          zoom={zoom}
          isFullPage={isFullPage}
          isExpanded={isExpanded}
          focusClickMode={focusClickMode}
          highlightedNodeId={highlightedNodeId}
          selectedHighlightOption={selectedHighlightOption}
          connectionSummary={connectionSummary}
          diagramError={diagramError}
          onDiagramClick={handleDiagramClick}
          onInspectHighlightedEntity={inspectHighlightedEntity}
          onClearHighlight={() => selectHighlightNode("")}
          onAutoFit={autoFitDiagram}
          onEnterFullPage={enterFullPage}
          onExitFullPage={exitFullPage}
        />
      </div>

      <ArchitectureCatalogCards
        data={data}
        labelIndex={labelIndex}
        blastTargetId={blastTargetId}
        blastRadiusReport={blastRadiusReport}
        onSelectBlastTarget={selectBlastTarget}
        onClearBlastTarget={() => setBlastTargetId("")}
        onDrillDownToContainer={(cid) => drillDownToContainer(cid)}
        onOpenInspector={(comp) => openC4Inspector(comp)}
        onInspectContract={(ctr) => setInspectedContract(ctr)}
      />

      <ArchitectureInspectorDrawer
        data={data}
        labelIndex={labelIndex}
        inspectorOpen={inspectorOpen && Boolean(inspectedComponent)}
        inspectedComponent={inspectedComponent}
        focusedSubComponentId={focusedSubComponentId}
        expandedSubSpecIds={expandedSubSpecIds}
        inspectedContract={inspectedContract}
        onInspectorOpenChange={(open) => (open ? setInspectorOpen(true) : closeC4Inspector())}
        onCloseInspector={closeC4Inspector}
        onOpenInspector={openC4Inspector}
        onToggleSubSpecExpanded={(subKey) =>
          setExpandedSubSpecIds((prev) => ({
            ...prev,
            [subKey]: !prev[subKey],
          }))
        }
        onHighlightOnDiagram={highlightEntityOnDiagram}
        onDrillDownToContainer={(cid) => drillDownToContainer(cid)}
        onInspectContract={setInspectedContract}
        onClearSelectedComponent={onClearSelectedComponent}
      />
    </div>
  );
}
