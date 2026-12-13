import * as React from "react";
import {
  Palette,
  Laptop,
  Workflow,
  Box,
  LayoutGrid,
  Sliders,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Sheet } from "@/components/ui/sheet";
import { AsciiDocRenderer } from "@/components/ui/AsciiDocRenderer";
import { getSpecPathById, hasSpecBodyOrChunk } from "@/lib/specChunks";
import {
  findEntityById,
  useSelectedEntity,
  type TaggedSelection,
} from "@/lib/useSelectedEntity";
import {
  formatDisplayTitle,
  formatFlowType,
  humanizeToken,
  useEntityLabels,
} from "@/lib/presentation";
import { cn } from "@/lib/utils";
import type { PortalData, SpecFlow } from "@/types";
import { normalizeNamedItem, type DesignSubTab } from "./design/designHelpers";
import { DesignTokensSection } from "./design/DesignTokensSection";
import {
  DesignClientsSection,
  DesignComponentsSection,
  DesignScreensSection,
} from "./design/DesignClientsComponentsSection";
import {
  DesignFlowsSection,
  FlowFullscreenDialog,
} from "./design/DesignFlowsSection";

export { normalizeNamedItem };

export interface DesignViewProps {
  data: PortalData;
  darkMode?: boolean;
  initialSelectedId?: string;
  initialSelectedNonce?: number;
  onClearSelected?: () => void;
}

export function DesignView({
  data,
  darkMode,
  initialSelectedId,
  initialSelectedNonce,
  onClearSelected,
}: DesignViewProps) {
  const labelIndex = useEntityLabels();
  const { clients = [], flows = [], design_systems = [], ui_components = [], screens = [] } = data;
  const defaultDS = design_systems.find((s) => !s.extends) || design_systems[0];
  const [selectedDSId, setSelectedDSId] = React.useState<string>(defaultDS?.id || "");
  const activeDS = React.useMemo(
    () => design_systems.find((s) => s.id === selectedDSId) || defaultDS,
    [design_systems, selectedDSId, defaultDS]
  );

  const [activeTab, setActiveTab] = React.useState<DesignSubTab>("all");
  const [selectedClientId, setSelectedClientId] = React.useState<string>(
    clients[0]?.id || ""
  );
  const [selectedScreenId, setSelectedScreenId] = React.useState<string>(
    screens[0]?.id || ""
  );
  const [selectedVariantByComp, setSelectedVariantByComp] = React.useState<Record<string, string>>({});
  const [copiedToken, setCopiedToken] = React.useState<string | null>(null);
  const [flowsLayout, setFlowsLayout] = React.useState<"split" | "stacked">("split");
  const [showFullscreenSteps, setShowFullscreenSteps] = React.useState<boolean>(true);

  const resolveFullscreenFlow = React.useCallback(
    (sel: TaggedSelection<"flow">): SpecFlow | null => findEntityById(flows, sel.id) ?? null,
    [flows],
  );
  const {
    selected: fullscreenFlow,
    select: selectFullscreenFlowById,
    clear: clearFullscreenFlow,
  } = useSelectedEntity<"flow", SpecFlow>(resolveFullscreenFlow);

  type InspectingKind = "client" | "component" | "screen" | "flow";
  interface InspectingDesignItem {
    id?: string;
    path?: string;
    title: string;
    subtitle?: string;
    body?: string;
  }

  const resolveInspectingItem = React.useCallback(
    (sel: TaggedSelection<InspectingKind>): InspectingDesignItem | null => {
      switch (sel.kind) {
        case "client": {
          const clt = findEntityById(clients, sel.id);
          if (!clt) return null;
          return {
            id: clt.id,
            path: getSpecPathById(clt.id, data.specs),
            title: formatDisplayTitle(clt.title, clt.id),
            subtitle: humanizeToken(clt.platform || "Web"),
            body: clt.body,
          };
        }
        case "component": {
          const comp = findEntityById(ui_components, sel.id);
          if (!comp) return null;
          return {
            id: comp.id,
            path: getSpecPathById(comp.id, data.specs),
            title: formatDisplayTitle(comp.title, comp.id),
            subtitle: humanizeToken(comp.category || "UI Component"),
            body: comp.body,
          };
        }
        case "screen": {
          const scr = findEntityById(screens, sel.id);
          if (!scr) return null;
          return {
            id: scr.id,
            path: scr.path || getSpecPathById(scr.id, data.specs),
            title: formatDisplayTitle(scr.title, scr.id),
            subtitle: `Route: ${scr.route || "/"}`,
            body: scr.body,
          };
        }
        case "flow": {
          const fl = findEntityById(flows, sel.id);
          if (!fl) return null;
          return {
            id: fl.id,
            path: getSpecPathById(fl.id, data.specs),
            title: formatDisplayTitle(fl.title, fl.id),
            subtitle: formatFlowType(fl.flow_type),
            body: fl.body,
          };
        }
      }
    },
    [clients, ui_components, screens, flows, data.specs],
  );

  const {
    selected: inspectingItem,
    select: selectInspectingById,
    clear: clearInspectingItem,
  } = useSelectedEntity<InspectingKind, InspectingDesignItem>(
    resolveInspectingItem,
    onClearSelected,
  );

  const openFlowFullscreen = React.useCallback(
    (flow: SpecFlow) => {
      setShowFullscreenSteps(Boolean(flow.steps && flow.steps.length > 0));
      selectFullscreenFlowById("flow", flow.id);
    },
    [selectFullscreenFlowById],
  );

  const lastConsumedDesignKeyRef = React.useRef<string | null>(null);
  const prevInitialDesignIdRef = React.useRef<string | null>(initialSelectedId || null);
  React.useEffect(() => {
    if (!initialSelectedId) {
      const hadInitial = prevInitialDesignIdRef.current !== null;
      prevInitialDesignIdRef.current = null;
      lastConsumedDesignKeyRef.current = null;
      if (hadInitial) {
        clearFullscreenFlow(false);
        clearInspectingItem(false);
      }
      return;
    }
    prevInitialDesignIdRef.current = initialSelectedId;
    const key = `${initialSelectedId}:${initialSelectedNonce ?? 0}`;
    if (lastConsumedDesignKeyRef.current === key) return;
    const ds = findEntityById(design_systems, initialSelectedId);
    if (ds) {
      lastConsumedDesignKeyRef.current = key;
      clearFullscreenFlow(false);
      clearInspectingItem(false);
      setSelectedDSId(ds.id);
      setActiveTab("tokens");
      return;
    }
    const clt = findEntityById(clients, initialSelectedId);
    if (clt) {
      lastConsumedDesignKeyRef.current = key;
      clearFullscreenFlow(false);
      clearInspectingItem(false);
      setSelectedClientId(clt.id);
      setActiveTab("clients");
      return;
    }
    const scr = findEntityById(screens, initialSelectedId);
    if (scr) {
      lastConsumedDesignKeyRef.current = key;
      clearFullscreenFlow(false);
      clearInspectingItem(false);
      setSelectedScreenId(scr.id);
      setActiveTab("screens");
      return;
    }
    const uic = findEntityById(ui_components, initialSelectedId);
    if (uic) {
      lastConsumedDesignKeyRef.current = key;
      clearFullscreenFlow(false);
      setActiveTab("components");
      if (hasSpecBodyOrChunk(uic.id, uic.body)) {
        selectInspectingById("component", uic.id);
      } else {
        clearInspectingItem(false);
      }
      return;
    }
    const fl = findEntityById(flows, initialSelectedId);
    if (fl) {
      lastConsumedDesignKeyRef.current = key;
      clearFullscreenFlow(false);
      const matchedClient = fl.client ? findEntityById(clients, fl.client) : undefined;
      if (matchedClient) {
        setSelectedClientId(matchedClient.id);
      } else if (Array.isArray(fl.clients) && fl.clients.length > 0) {
        setSelectedClientId((prev) => {
          if (fl.clients?.some((cid) => cid.toLowerCase() === prev.toLowerCase())) {
            return prev;
          }
          const firstMatched = fl.clients
            ?.map((cid) => findEntityById(clients, cid))
            .find(Boolean);
          return firstMatched ? firstMatched.id : prev;
        });
      }
      setActiveTab("flows");
      if (hasSpecBodyOrChunk(fl.id, fl.body)) {
        selectInspectingById("flow", fl.id);
      } else {
        clearInspectingItem(false);
      }
    }
  }, [
    initialSelectedId,
    initialSelectedNonce,
    design_systems,
    clients,
    screens,
    ui_components,
    flows,
    clearFullscreenFlow,
    clearInspectingItem,
    selectInspectingById,
  ]);

  const activeClient = React.useMemo(() => {
    return clients.find((c) => c.id === selectedClientId) || clients[0];
  }, [clients, selectedClientId]);

  const activeScreen = React.useMemo(() => {
    return screens.find((s) => s.id === selectedScreenId) || screens[0];
  }, [screens, selectedScreenId]);

  if (design_systems.length === 0 && clients.length === 0 && ui_components.length === 0 && screens.length === 0 && flows.length === 0) {
    return (
      <div className="space-y-6 animate-in fade-in duration-200">
        <div className="p-8 sm:p-16 rounded-3xl bg-card border border-border/80 text-center space-y-4 md-elevation-1">
          <div className="h-16 w-16 rounded-2xl bg-muted/60 border border-border flex items-center justify-center mx-auto text-muted-foreground">
            <Palette className="h-8 w-8 text-muted-foreground" />
          </div>
          <div className="space-y-2 max-w-lg mx-auto">
            <h2 className="text-xl sm:text-2xl font-extrabold text-foreground tracking-tight">
              No Design Systems Configured
            </h2>
            <p className="text-sm text-muted-foreground leading-relaxed">
              This project does not have any design systems, design tokens, client apps, or UI
              components configured yet.
            </p>
          </div>
        </div>
      </div>
    );
  }

  const activeClientId = activeClient?.id || selectedClientId;
  const activeClientLower = (activeClientId || "").toLowerCase();
  const clientFlows = flows.filter(
    (f) =>
      (f.client || "").toLowerCase() === activeClientLower ||
      (Array.isArray(f.clients) && f.clients.some((cid) => (cid || "").toLowerCase() === activeClientLower))
  );

  const omnichannelFlows = flows.filter(
    (f) =>
      !f.client ||
      f.client === "all" ||
      f.client === "omnichannel" ||
      f.flow_type === "cross_client" ||
      (Array.isArray(f.clients) && f.clients.length > 1)
  );

  const handleCopy = (text: string, label: string) => {
    navigator.clipboard?.writeText(text);
    setCopiedToken(label);
    setTimeout(() => setCopiedToken(null), 1800);
  };

  const activeDSTitle = activeDS ? formatDisplayTitle(activeDS.title || activeDS.brand_name, activeDS.id) : "";

  return (
    <div className="space-y-6 animate-in fade-in duration-200">
      {/* Header Banner */}
      <div className="p-5 rounded-2xl bg-card border border-border md-elevation-1">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <h2 className="text-base font-bold text-foreground tracking-tight">
                Design Systems &amp; User Experience
              </h2>
              {design_systems.length === 0 && (
                <Badge variant="outline" className="text-[10px] border-amber-500/40 text-amber-500 bg-amber-500/10">
                  No Design Systems Configured
                </Badge>
              )}
            </div>
            <p className="text-xs text-muted-foreground">
              Design tokens, client applications, reusable UI components, screens, and user flows.
            </p>
          </div>

          {/* Quick Metrics */}
          <div className="flex flex-wrap items-center gap-3 shrink-0 text-xs">
            <div className="flex items-center gap-1.5 px-3 py-1 rounded-xl bg-muted/40 border border-border/60">
              <Palette className="h-3.5 w-3.5 text-primary" />
              <span className="font-semibold text-foreground">{design_systems.length}</span>
              <span className="text-[11px] text-muted-foreground">Design Systems</span>
            </div>
            <div className="flex items-center gap-1.5 px-3 py-1 rounded-xl bg-muted/40 border border-border/60">
              <Box className="h-3.5 w-3.5 text-indigo-400" />
              <span className="font-semibold text-foreground">{ui_components.length}</span>
              <span className="text-[11px] text-muted-foreground">Components</span>
            </div>
            <div className="flex items-center gap-1.5 px-3 py-1 rounded-xl bg-muted/40 border border-border/60">
              <LayoutGrid className="h-3.5 w-3.5 text-emerald-400" />
              <span className="font-semibold text-foreground">{screens.length}</span>
              <span className="text-[11px] text-muted-foreground">Screens</span>
            </div>
            <div className="flex items-center gap-1.5 px-3 py-1 rounded-xl bg-muted/40 border border-border/60">
              <Workflow className="h-3.5 w-3.5 text-purple-400" />
              <span className="font-semibold text-foreground">{flows.length}</span>
              <span className="text-[11px] text-muted-foreground">Flows</span>
            </div>
          </div>
        </div>

        {design_systems.length === 0 && (
          <div className="mt-4 p-3.5 rounded-xl border border-amber-500/30 bg-amber-500/10 text-amber-600 dark:text-amber-400 flex items-start gap-2.5 text-xs">
            <Palette className="h-4 w-4 shrink-0 mt-0.5 text-amber-500" />
            <div className="space-y-0.5">
              <span className="font-bold">No Design Systems Configured</span>
              <p className="text-muted-foreground text-[11px]">
                No design systems or design tokens are configured for this project yet.
              </p>
            </div>
          </div>
        )}

        {/* View Sub-Tabs */}
        <div className="flex items-center gap-1 mt-4 pt-3 border-t border-border/60 overflow-x-auto no-scrollbar">
          {[
            { id: "all", label: "Full Overview", icon: LayoutGrid },
            { id: "tokens", label: "Design Tokens", icon: Palette },
            { id: "clients", label: "Client Apps", icon: Laptop },
            { id: "components", label: `UI Components (${ui_components.length})`, icon: Box },
            { id: "screens", label: `Screens & States (${screens.length})`, icon: Sliders },
            { id: "flows", label: `User Flows (${flows.length})`, icon: Workflow },
          ].map((tab) => {
            const Icon = tab.icon;
            const isActive = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                aria-pressed={isActive}
                onClick={() => setActiveTab(tab.id as DesignSubTab)}
                className={cn(
                  "flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium whitespace-nowrap transition-all cursor-pointer",
                  isActive
                    ? "bg-primary text-primary-foreground md-elevation-1 font-semibold"
                    : "text-muted-foreground hover:text-foreground hover:bg-muted/40"
                )}
              >
                <Icon className="h-3.5 w-3.5" />
                <span>{tab.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* SECTION 1: Design Tokens Studio */}
      {(activeTab === "all" || activeTab === "tokens") && (
        <DesignTokensSection
          designSystems={design_systems}
          activeDS={activeDS}
          onSelectDS={setSelectedDSId}
          copiedToken={copiedToken}
          onCopy={handleCopy}
          labelIndex={labelIndex}
        />
      )}

      {/* SECTION 2: Client Applications */}
      {(activeTab === "all" || activeTab === "clients") && (
        <DesignClientsSection
          clients={clients}
          screens={screens}
          activeClient={activeClient}
          activeDSTitle={activeDSTitle}
          labelIndex={labelIndex}
          onSelectClient={setSelectedClientId}
          onInspectClient={(id) => selectInspectingById("client", id)}
        />
      )}

      {/* SECTION 3: UI Components */}
      {(activeTab === "all" || activeTab === "components") && (
        <DesignComponentsSection
          uiComponents={ui_components}
          specs={data.specs}
          activeDSTitle={activeDSTitle}
          selectedVariantByComp={selectedVariantByComp}
          onSelectVariant={(compId, variantName) =>
            setSelectedVariantByComp((prev) => ({ ...prev, [compId]: variantName }))
          }
          onInspectComponent={(id) => selectInspectingById("component", id)}
          labelIndex={labelIndex}
        />
      )}

      {/* SECTION 4: Screens & States */}
      {(activeTab === "all" || activeTab === "screens") && (
        <DesignScreensSection
          screens={screens}
          activeScreen={activeScreen}
          darkMode={darkMode}
          initialSelectedNonce={initialSelectedNonce}
          labelIndex={labelIndex}
          onSelectScreen={setSelectedScreenId}
          onInspectScreen={(id) => selectInspectingById("screen", id)}
        />
      )}

      {/* SECTION 5: User Flows & Journeys */}
      {(activeTab === "all" || activeTab === "flows") && (
        <DesignFlowsSection
          activeTab={activeTab}
          clients={clients}
          activeClient={activeClient}
          flows={flows}
          clientFlows={clientFlows}
          omnichannelFlows={omnichannelFlows}
          flowsLayout={flowsLayout}
          onFlowsLayoutChange={setFlowsLayout}
          onSelectClient={setSelectedClientId}
          onOpenFullscreen={openFlowFullscreen}
          darkMode={darkMode}
          initialSelectedNonce={initialSelectedNonce}
          labelIndex={labelIndex}
        />
      )}

      {/* Native Top-Layer Full-Screen Flow Explorer (<dialog> via FullscreenDialog showModal) */}
      <FlowFullscreenDialog
        fullscreenFlow={fullscreenFlow}
        showFullscreenSteps={showFullscreenSteps}
        onToggleSteps={() => setShowFullscreenSteps((prev) => !prev)}
        onClose={() => clearFullscreenFlow(false)}
        onReadSpec={(flowId) => {
          clearFullscreenFlow(false);
          selectInspectingById("flow", flowId);
        }}
        darkMode={darkMode}
      />

      {/* Design Spec Inspector Drawer Sheet */}
      <Sheet
        open={Boolean(inspectingItem)}
        onOpenChange={(open) => {
          if (!open) {
            clearInspectingItem(true);
          }
        }}
        title={inspectingItem?.title}
        subtitle={inspectingItem?.subtitle}
        maxWidth="6xl"
      >
        <div className="space-y-3">
          <AsciiDocRenderer
            specId={inspectingItem?.id}
            sourcePath={
              inspectingItem?.path || getSpecPathById(inspectingItem?.id, data.specs)
            }
            content={inspectingItem?.body || ""}
            title={inspectingItem?.title}
            measure="full"
            hideLeadingTitle={true}
          />
        </div>
      </Sheet>
    </div>
  );
}
