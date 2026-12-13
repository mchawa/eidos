import * as React from "react";
import {
  Palette,
  Laptop,
  Workflow,
  Box,
  Copy,
  Check,
  Code2,
  LayoutGrid,
  FileText,
  Sliders,
  Sparkles,
  Maximize,
  ListOrdered,
} from "lucide-react";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Sheet } from "@/components/ui/sheet";
import { AsciiDocRenderer } from "@/components/ui/AsciiDocRenderer";
import { FullscreenDialog } from "@/components/ui/FullscreenDialog";
import { MermaidDiagram } from "@/components/ui/MermaidDiagram";
import { getSpecPathById, hasSpecBodyOrChunk } from "@/lib/specChunks";
import {
  findEntityById,
  useSelectedEntity,
  type TaggedSelection,
} from "@/lib/useSelectedEntity";
import {
  formatDisplayTitle,
  formatFlowType,
  hasRealTestBinding,
  humanizeToken,
  humanizeTokenPath,
  resolveEntityTitle,
  useEntityLabels,
} from "@/lib/presentation";
import { cn } from "@/lib/utils";
import type {
  PortalData,
  SpecFlow,
  SpecFlowStep,
} from "@/types";

export function normalizeNamedItem(
  entry: { name?: string; description?: string } | string
): { name: string; description?: string } {
  if (typeof entry === "string") return { name: entry };
  return {
    name: String(entry?.name ?? "default"),
    description: entry?.description ? String(entry.description) : undefined,
  };
}

function FlowStepsList({
  steps,
  variant = "card",
  accent = "primary",
  outcomePrefix = "↳ ",
}: {
  steps: SpecFlowStep[];
  variant?: "card" | "ordered";
  accent?: "primary" | "purple";
  outcomePrefix?: string;
}) {
  const safeSteps = Array.isArray(steps)
    ? steps.filter((st): st is SpecFlowStep => Boolean(st && typeof st === "object"))
    : [];
  if (variant === "ordered") {
    return (
      <ol className="divide-y divide-border/50">
        {safeSteps.map((st, idx) => (
          <li key={st.step ?? idx} className="py-2.5 first:pt-0 flex items-start gap-2.5 text-xs">
            <span className="h-5 w-5 rounded-full bg-primary/15 text-primary font-bold text-[10px] flex items-center justify-center shrink-0 mt-0.5">
              {st.step}
            </span>
            <div className="space-y-0.5 min-w-0">
              <p className="font-semibold text-foreground leading-snug">{st.title || st.action}</p>
              {st.action && st.title && (
                <p className="text-[11px] text-muted-foreground leading-relaxed">{st.action}</p>
              )}
              {st.outcome && (
                <p className="text-[11px] text-emerald-500 dark:text-emerald-400">
                  {outcomePrefix}
                  {st.outcome}
                </p>
              )}
            </div>
          </li>
        ))}
      </ol>
    );
  }

  return (
    <div className="space-y-1.5">
      {safeSteps.map((st, idx) => (
        <div
          key={st.step ?? idx}
          className="flex items-start gap-2 text-xs p-2 rounded-lg bg-muted/20 border border-border/50"
        >
          <span
            className={cn(
              "h-4 w-4 rounded-full font-bold text-[10px] flex items-center justify-center shrink-0 mt-0.5",
              accent === "purple"
                ? "bg-purple-500/20 text-purple-400"
                : "bg-primary/20 text-primary"
            )}
          >
            {st.step}
          </span>
          <div className="space-y-0.5">
            <span className="font-semibold text-foreground text-[11px]">
              {st.title || st.action}
            </span>
            {st.action && st.title && (
              <p className="text-[10px] text-muted-foreground">{st.action}</p>
            )}
            {st.outcome && (
              <p className="text-[10px] text-emerald-400">
                {outcomePrefix}
                {st.outcome}
              </p>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}

function FlowCard({
  flow,
  badgeLabel,
  stepsHeading,
  stepAccent = "primary",
  outcomePrefix = "↳ ",
  diagramHeading,
  diagramIdPrefix,
  minHeight,
  expandedHeight,
  darkMode,
  resetFullscreenSignal,
  onOpenFullscreen,
}: {
  flow: SpecFlow;
  badgeLabel: string;
  stepsHeading: string;
  stepAccent?: "primary" | "purple";
  outcomePrefix?: string;
  diagramHeading: string;
  diagramIdPrefix: string;
  minHeight: string;
  expandedHeight: string;
  darkMode?: boolean;
  resetFullscreenSignal?: number;
  onOpenFullscreen: (flow: SpecFlow) => void;
}) {
  const flowTitle = formatDisplayTitle(flow.title, flow.id);
  return (
    <Card className="p-4 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h5 className="text-xs font-bold text-foreground">{flowTitle}</h5>
        <div className="flex items-center gap-1.5 shrink-0">
          <Badge variant="outline" className="text-[10px]">
            {badgeLabel}
          </Badge>
          <button
            type="button"
            data-flow-fullscreen={flow.id}
            aria-label={`Expand ${flowTitle} to full screen`}
            onClick={() => onOpenFullscreen(flow)}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-border/80 bg-muted/40 hover:bg-primary/10 hover:text-primary hover:border-primary/40 text-[11px] font-medium text-muted-foreground transition-colors cursor-pointer"
            title="Expand flow to full screen"
          >
            <Maximize className="h-3 w-3" aria-hidden="true" />
            <span>Full Screen</span>
          </button>
        </div>
      </div>
      {flow.description && <p className="text-[11px] text-muted-foreground">{flow.description}</p>}

      {flow.steps && flow.steps.length > 0 && (
        <div className="space-y-1.5 pt-2 border-t border-border/60">
          <span className="text-[10px] font-bold text-foreground uppercase tracking-wider block">
            {stepsHeading}
          </span>
          <FlowStepsList
            steps={flow.steps}
            variant="card"
            accent={stepAccent}
            outcomePrefix={outcomePrefix}
          />
        </div>
      )}

      {flow.mermaid && (
        <div className="pt-2 border-t border-border/60 space-y-1">
          <span className="text-[10px] font-bold text-foreground uppercase tracking-wider block">
            {diagramHeading}
          </span>
          <MermaidDiagram
            id={`${diagramIdPrefix}-${flow.id}`}
            title={flowTitle}
            code={flow.mermaid}
            darkMode={darkMode}
            minHeight={minHeight}
            expandedHeight={expandedHeight}
            resetFullscreenSignal={resetFullscreenSignal}
          />
        </div>
      )}
    </Card>
  );
}

function formatSlotValue(val: unknown, labelIndex: Map<string, string>): string {
  if (typeof val === "string") return resolveEntityTitle(val, labelIndex, humanizeToken(val));
  if (Array.isArray(val)) {
    return val
      .map((item) =>
        typeof item === "string"
          ? resolveEntityTitle(item, labelIndex, humanizeToken(item))
          : JSON.stringify(item)
      )
      .join(", ");
  }
  if (val && typeof val === "object") {
    return Object.entries(val as Record<string, unknown>)
      .map(
        ([k, v]) =>
          `${humanizeToken(k)}: ${
            typeof v === "string"
              ? resolveEntityTitle(v, labelIndex, humanizeToken(v))
              : JSON.stringify(v)
          }`
      )
      .join(", ");
  }
  return String(val ?? "");
}

export interface DesignViewProps {
  data: PortalData;
  darkMode?: boolean;
  initialSelectedId?: string;
  initialSelectedNonce?: number;
  onClearSelected?: () => void;
}

type DesignSubTab = "all" | "tokens" | "clients" | "components" | "screens" | "flows";

function formatDesignTokenValue(raw: unknown, fallback = ""): string {
  if (raw === null || raw === undefined) return fallback;
  if (typeof raw === "string") return raw || fallback;
  if (typeof raw === "number" || typeof raw === "boolean") return String(raw);
  if (Array.isArray(raw)) {
    const joined = raw
      .map((item) =>
        typeof item === "string" || typeof item === "number" ? String(item) : JSON.stringify(item)
      )
      .join(", ");
    return joined || fallback;
  }
  if (typeof raw === "object") {
    const obj = raw as Record<string, unknown>;
    const hasAlpha = typeof obj.alpha === "number" && Number.isFinite(obj.alpha) && obj.alpha < 1;
    if (
      typeof obj.colorSpace === "string" &&
      Array.isArray(obj.components) &&
      obj.components.length >= 3 &&
      obj.components.every((c) => typeof c === "number")
    ) {
      if (obj.colorSpace.toLowerCase() === "srgb") {
        const [r, g, b] = (obj.components as number[]).map((c) =>
          Math.max(0, Math.min(255, Math.round(c * 255)))
        );
        if (hasAlpha) {
          return `rgba(${r}, ${g}, ${b}, ${obj.alpha})`;
        }
        if (typeof obj.hex === "string" && obj.hex.trim()) {
          return obj.hex.trim();
        }
        return `#${[r, g, b].map((v) => v.toString(16).padStart(2, "0")).join("")}`;
      }
      const comps = (obj.components as number[]).join(" ");
      return hasAlpha
        ? `color(${obj.colorSpace} ${comps} / ${obj.alpha})`
        : `color(${obj.colorSpace} ${comps})`;
    }
    if (typeof obj.hex === "string" && obj.hex.trim()) {
      const trimmedHex = obj.hex.trim();
      if (hasAlpha) {
        const m6 = /^#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$/.exec(trimmedHex);
        if (m6) {
          return `rgba(${Number.parseInt(m6[1], 16)}, ${Number.parseInt(m6[2], 16)}, ${Number.parseInt(m6[3], 16)}, ${obj.alpha})`;
        }
        const m3 = /^#([0-9a-fA-F])([0-9a-fA-F])([0-9a-fA-F])$/.exec(trimmedHex);
        if (m3) {
          return `rgba(${Number.parseInt(m3[1] + m3[1], 16)}, ${Number.parseInt(m3[2] + m3[2], 16)}, ${Number.parseInt(m3[3] + m3[3], 16)}, ${obj.alpha})`;
        }
      }
      return trimmedHex;
    }
    if (typeof obj.value === "number" && typeof obj.unit === "string") {
      return `${obj.value}${obj.unit}`;
    }
    try {
      return JSON.stringify(raw) || fallback;
    } catch {
      return fallback;
    }
  }
  return fallback;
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

  const flattenedTokenTree = React.useMemo(() => {
    const out: Array<{ path: string; value: string; type?: string; description?: string }> = [];
    const walk = (node: any, prefix: string) => {
      if (!node || typeof node !== "object") return;
      if ("$value" in node) {
        out.push({
          path: prefix,
          value: formatDesignTokenValue(node.$value),
          type: node.$type ? String(node.$type) : undefined,
          description: node.$description ? String(node.$description) : undefined,
        });
        return;
      }
      for (const [k, v] of Object.entries(node)) {
        if (k.startsWith("$")) continue;
        walk(v, prefix ? `${prefix}.${k}` : k);
      }
    };
    if (activeDS?.tokens) {
      walk(activeDS.tokens, "");
    }
    return out;
  }, [activeDS]);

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

  const formatTokenValue = formatDesignTokenValue;

  const parseSpacingPx = (val: string, fallbackPx: number): number => {
    const trimmed = val.trim();
    const pxMatch = /^(-?\d+(?:\.\d+)?)\s*px$/i.exec(trimmed);
    if (pxMatch) return Math.max(0, Number.parseFloat(pxMatch[1]));
    const remMatch = /^(-?\d+(?:\.\d+)?)\s*(?:rem|em)$/i.exec(trimmed);
    if (remMatch) return Math.max(0, Number.parseFloat(remMatch[1]) * 16);
    const numMatch = /^(-?\d+(?:\.\d+)?)$/.exec(trimmed);
    if (numMatch) return Math.max(0, Number.parseFloat(numMatch[1]));
    return fallbackPx;
  };

  const brandColors = [
    { label: "Primary Brand", hex: formatTokenValue(activeDS?.tokens?.color?.brand?.primary?.$value, "#3b82f6"), path: "color.brand.primary", desc: formatTokenValue(activeDS?.tokens?.color?.brand?.primary?.$description) },
    { label: "Primary Hover", hex: formatTokenValue(activeDS?.tokens?.color?.brand?.primary_hover?.$value, "#2563eb"), path: "color.brand.primary_hover", desc: formatTokenValue(activeDS?.tokens?.color?.brand?.primary_hover?.$description) },
    { label: "Accent Highlight", hex: formatTokenValue(activeDS?.tokens?.color?.brand?.accent?.$value, "#8b5cf6"), path: "color.brand.accent", desc: formatTokenValue(activeDS?.tokens?.color?.brand?.accent?.$description) },
  ];

  const feedbackColors = [
    { label: "Success", hex: formatTokenValue(activeDS?.tokens?.color?.feedback?.success?.$value, "#10b981"), path: "color.feedback.success", desc: formatTokenValue(activeDS?.tokens?.color?.feedback?.success?.$description) },
    { label: "Warning", hex: formatTokenValue(activeDS?.tokens?.color?.feedback?.warning?.$value, "#f59e0b"), path: "color.feedback.warning", desc: formatTokenValue(activeDS?.tokens?.color?.feedback?.warning?.$description) },
    { label: "Danger", hex: formatTokenValue(activeDS?.tokens?.color?.feedback?.danger?.$value, "#ef4444"), path: "color.feedback.danger", desc: formatTokenValue(activeDS?.tokens?.color?.feedback?.danger?.$description) },
  ];

  const surfaceColors = [
    { label: "Dark Background", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_bg?.$value, "#090d16"), path: "color.surface.dark_bg", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_bg?.$description) },
    { label: "Dark Surface", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_card?.$value, "#111827"), path: "color.surface.dark_card", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_card?.$description) },
    { label: "Dark Hover", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_card_hover?.$value, "#1f2937"), path: "color.surface.dark_card_hover", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_card_hover?.$description) },
    { label: "Light Background", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.light_bg?.$value, "#f8fafc"), path: "color.surface.light_bg", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.light_bg?.$description) },
    { label: "Light Surface", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.light_card?.$value, "#ffffff"), path: "color.surface.light_card", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.light_card?.$description) },
    { label: "Light Hover", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.light_card_hover?.$value, "#f1f5f9"), path: "color.surface.light_card_hover", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.light_card_hover?.$description) },
  ];

  const allColorSwatches = [...brandColors, ...feedbackColors, surfaceColors[0], surfaceColors[1]];

  const spacingTokens = (
    [
      { name: "Extra Small", raw: activeDS?.tokens?.spacing?.xs?.$value, def: "4px", fallbackPx: 4 },
      { name: "Small", raw: activeDS?.tokens?.spacing?.sm?.$value, def: "8px", fallbackPx: 8 },
      { name: "Medium", raw: activeDS?.tokens?.spacing?.md?.$value, def: "16px", fallbackPx: 16 },
      { name: "Large", raw: activeDS?.tokens?.spacing?.lg?.$value, def: "24px", fallbackPx: 24 },
      { name: "Extra Large", raw: activeDS?.tokens?.spacing?.xl?.$value, def: "32px", fallbackPx: 32 },
    ] as const
  ).map((item) => {
    const val = formatTokenValue(item.raw, item.def);
    return { name: item.name, val, px: parseSpacingPx(val, item.fallbackPx) };
  });

  const radiusTokens = [
    { name: "Small", val: formatTokenValue(activeDS?.tokens?.border?.radius?.sm?.$value, "4px"), cls: "rounded-xs" },
    { name: "Medium", val: formatTokenValue(activeDS?.tokens?.border?.radius?.md?.$value, "8px"), cls: "rounded-md" },
    { name: "Large", val: formatTokenValue(activeDS?.tokens?.border?.radius?.lg?.$value, "12px"), cls: "rounded-xl" },
    { name: "Pill", val: formatTokenValue(activeDS?.tokens?.border?.radius?.full?.$value, "9999px"), cls: "rounded-full" },
  ];

  const typographyTokens = {
    sans: formatTokenValue(
      activeDS?.tokens?.typography?.font_family?.sans?.$value,
      "'Inter', system-ui, -apple-system, sans-serif"
    ),
    mono: formatTokenValue(
      activeDS?.tokens?.typography?.font_family?.mono?.$value,
      "'JetBrains Mono', monospace"
    ),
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
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-sm font-bold text-foreground tracking-tight flex items-center gap-2">
              <Palette className="h-4 w-4 text-primary" />
              Design Tokens Studio
            </h3>
            {design_systems.length > 0 ? (
              <div className="flex flex-wrap items-center gap-2 text-xs">
                {design_systems.map((ds) => {
                  const isSel = activeDS?.id === ds.id;
                  const dsTitle = formatDisplayTitle(ds.title || ds.brand_name, ds.id);
                  return (
                    <button
                      key={ds.id}
                      type="button"
                      aria-pressed={isSel}
                      onClick={() => setSelectedDSId(ds.id)}
                      className={cn(
                        "inline-flex items-center gap-1.5 px-3 py-1 rounded-xl text-xs border transition-colors cursor-pointer",
                        isSel
                          ? "bg-primary/15 text-primary border-primary/40 font-bold"
                          : "bg-card text-muted-foreground border-border/70 hover:text-foreground"
                      )}
                    >
                      <span>{dsTitle}</span>
                      {ds.extends && (
                        <span className="text-[10px] text-muted-foreground">
                          extends {resolveEntityTitle(ds.extends, labelIndex)}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            ) : (
              <Badge variant="outline" className="text-xs text-muted-foreground">
                No Design System
              </Badge>
            )}
          </div>

          {!activeDS ? (
            <Card className="p-8 sm:p-12 text-center border border-dashed border-border/80 bg-card/50 rounded-2xl space-y-4">
              <div className="h-12 w-12 rounded-2xl bg-muted/60 border border-border flex items-center justify-center mx-auto text-muted-foreground">
                <Palette className="h-6 w-6 text-muted-foreground" />
              </div>
              <div className="space-y-1.5 max-w-md mx-auto">
                <h4 className="text-base sm:text-lg font-bold text-foreground">No Design Systems Configured</h4>
                <p className="text-xs sm:text-sm text-muted-foreground leading-relaxed">
                  No design systems or color, spacing, and typography tokens have been configured yet.
                </p>
              </div>
            </Card>
          ) : (
            <Card className="p-5 space-y-6">
              {/* Preserved id="tokenSwatchesGrid" */}
              <div>
                <div className="flex items-center justify-between mb-3">
                  <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                    <Sparkles className="h-3.5 w-3.5 text-primary" />
                    Brand &amp; Status Colors
                  </h4>
                  <span className="text-[11px] text-muted-foreground">Click any swatch to copy</span>
                </div>
                <div
                  id="tokenSwatchesGrid"
                  className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-3"
                >
                  {allColorSwatches.map((t, idx) => (
                    <div
                      key={idx}
                      onClick={() => handleCopy(t.hex, t.path)}
                      className="group space-y-2 p-2.5 rounded-xl border border-border/70 bg-muted/20 hover:bg-muted/50 hover:border-primary/50 transition-all flex flex-col items-center text-center cursor-pointer relative"
                      title={t.desc || t.label}
                    >
                      <div
                        className="h-10 w-full rounded-lg md-elevation-1 border border-white/10 group-hover:scale-105 transition-transform"
                        style={{ backgroundColor: t.hex }}
                      />
                      <div className="flex items-center gap-1">
                        <span className="font-mono text-[10px] font-bold text-foreground">
                          {t.hex}
                        </span>
                        {copiedToken === t.path ? (
                          <Check className="h-3 w-3 text-emerald-500" />
                        ) : (
                          <Copy className="h-2.5 w-2.5 opacity-0 group-hover:opacity-60 transition-opacity" />
                        )}
                      </div>
                      <span className="text-[10px] text-muted-foreground line-clamp-1">
                        {t.label}
                      </span>
                    </div>
                  ))}
                </div>
              </div>

              {/* Extended Surface Colors */}
              <div className="pt-4 border-t border-border/60">
                <h4 className="text-xs font-bold text-foreground uppercase tracking-wider mb-3">
                  Surfaces &amp; Themes
                </h4>
                <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
                  {surfaceColors.map((s, idx) => (
                    <div
                      key={idx}
                      onClick={() => handleCopy(s.hex, s.path)}
                      className="p-3 rounded-xl border border-border/70 bg-card hover:border-primary/40 transition-all flex flex-col items-center text-center cursor-pointer group"
                      title={s.desc || s.label}
                    >
                      <div
                        className="h-8 w-full rounded-md border border-border/60 mb-2"
                        style={{ backgroundColor: s.hex }}
                      />
                      <span className="font-mono text-[10px] font-semibold text-foreground">
                        {s.hex}
                      </span>
                      <span className="text-[10px] text-muted-foreground line-clamp-1 mt-0.5">
                        {s.label}
                      </span>
                    </div>
                  ))}
                </div>
              </div>

              {/* Spacing & Corner Radius */}
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-4 border-t border-border/60">
                <div className="space-y-3">
                  <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                    <Sliders className="h-3.5 w-3.5 text-primary" />
                    Spacing Scale
                  </h4>
                  <div className="space-y-2">
                    {spacingTokens.map((sp) => (
                      <div
                        key={sp.name}
                        onClick={() => handleCopy(sp.val, `spacing.${sp.name}`)}
                        className="flex items-center justify-between p-2 rounded-xl bg-muted/20 border border-border/60 hover:bg-muted/40 transition-colors cursor-pointer text-xs"
                      >
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-foreground w-24">{sp.name}</span>
                          <span className="font-mono text-[11px] text-muted-foreground w-12">{sp.val}</span>
                        </div>
                        <div className="flex-1 max-w-[160px] flex items-center justify-start px-2">
                          <div
                            className="h-3 bg-primary/60 rounded-xs"
                            style={{ width: `${Math.max(4, Math.min(140, sp.px * 3.5))}px` }}
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                </div>

                <div className="space-y-3">
                  <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                    <Box className="h-3.5 w-3.5 text-indigo-400" />
                    Corner Radius
                  </h4>
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                    {radiusTokens.map((rad) => (
                      <div
                        key={rad.name}
                        onClick={() => handleCopy(rad.val, `border.radius.${rad.name}`)}
                        className="p-3 rounded-xl bg-muted/20 border border-border/60 hover:bg-muted/40 transition-colors cursor-pointer flex flex-col items-center text-center gap-2"
                      >
                        <div
                          className={cn(
                            "h-12 w-12 border-2 border-primary bg-primary/10 flex items-center justify-center text-[10px] font-mono font-bold text-primary",
                            rad.cls
                          )}
                        >
                          {rad.val}
                        </div>
                        <span className="text-xs font-semibold text-foreground">
                          {rad.name}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              {/* Typography */}
              <div className="pt-4 border-t border-border/60 space-y-3">
                <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                  <FileText className="h-3.5 w-3.5 text-emerald-400" />
                  Typography
                </h4>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <div className="p-3.5 rounded-xl bg-muted/20 border border-border/60 space-y-1.5">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-bold text-foreground">Sans-Serif Font Family</span>
                      <Badge variant="outline" className="text-[10px]">Body &amp; UI</Badge>
                    </div>
                    <p className="text-[11px] text-primary">{typographyTokens.sans}</p>
                    <p className="text-xs text-muted-foreground pt-1" style={{ fontFamily: typographyTokens.sans }}>
                      The quick brown fox jumps over the lazy dog. 0123456789
                    </p>
                  </div>
                  <div className="p-3.5 rounded-xl bg-muted/20 border border-border/60 space-y-1.5">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-bold text-foreground">Monospace Font Family</span>
                      <Badge variant="outline" className="text-[10px]">Code</Badge>
                    </div>
                    <p className="text-[11px] text-primary">{typographyTokens.mono}</p>
                    <p className="text-xs text-muted-foreground font-mono pt-1" style={{ fontFamily: typographyTokens.mono }}>
                      0123456789 — ABCDEF abcdef &#123;&#125; [] =&gt;
                    </p>
                  </div>
                </div>
              </div>

              {/* All Design Tokens Explorer */}
              {flattenedTokenTree.length > 0 && (
                <div className="pt-4 border-t border-border/60 space-y-3">
                  <div className="flex items-center justify-between">
                    <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                      <Code2 className="h-3.5 w-3.5 text-primary" />
                      All Design Tokens ({flattenedTokenTree.length})
                    </h4>
                    <span className="text-[11px] text-muted-foreground">
                      Click any row to copy value
                    </span>
                  </div>
                  <div className="max-h-72 overflow-y-auto rounded-xl border border-border/70 divide-y divide-border/50 bg-muted/10">
                    {flattenedTokenTree.map((tk) => (
                      <div
                        key={tk.path}
                        onClick={() => handleCopy(tk.value, tk.path)}
                        className="px-3 py-2 flex items-center justify-between gap-3 text-xs hover:bg-muted/40 transition-colors cursor-pointer"
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          {(tk.value.startsWith("#") ||
                            tk.value.startsWith("rgb") ||
                            tk.value.startsWith("color(")) && (
                            <span
                              className="h-3.5 w-3.5 rounded border border-border shrink-0"
                              style={{ backgroundColor: tk.value }}
                            />
                          )}
                          <span className="font-semibold text-foreground truncate">
                            {humanizeTokenPath(tk.path)}
                          </span>
                          {tk.type && (
                            <Badge variant="outline" className="text-[10px]">
                              {humanizeToken(tk.type)}
                            </Badge>
                          )}
                          {tk.description && (
                            <span className="text-[11px] text-muted-foreground truncate hidden md:inline">
                              — {tk.description}
                            </span>
                          )}
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0 font-mono text-[11px] text-foreground">
                          <span className="truncate max-w-[220px]">{tk.value}</span>
                          {copiedToken === tk.path ? (
                            <Check className="h-3 w-3 text-emerald-500" />
                          ) : (
                            <Copy className="h-3 w-3 text-muted-foreground" />
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </Card>
          )}
        </div>
      )}

      {/* SECTION 2: Client Applications */}
      {(activeTab === "all" || activeTab === "clients") && (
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
                onChange={(e) => setSelectedClientId(e.target.value)}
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
                    onClick={() => selectInspectingById("client", activeClient.id)}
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
      )}

      {/* SECTION 3: UI Components */}
      {(activeTab === "all" || activeTab === "components") && (
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-bold text-foreground tracking-tight flex items-center gap-2">
              <Box className="h-4 w-4 text-primary" />
              UI Components
            </h3>
            <span className="text-xs text-muted-foreground">
              {ui_components.length} {ui_components.length === 1 ? "component" : "components"}
              {activeDSTitle ? ` in ${activeDSTitle}` : ""}
            </span>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            {ui_components.map((comp) => {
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
                                onClick={() =>
                                  setSelectedVariantByComp((prev) => ({
                                    ...prev,
                                    [comp.id]: v.name,
                                  }))
                                }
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
                              getSpecPathById(comp.id, data.specs)
                            )
                          : activeDSTitle || "—"}
                      </span>
                    )}

                    {hasSpecBodyOrChunk(comp.id, comp.body) && (
                      <button
                        type="button"
                        onClick={() => selectInspectingById("component", comp.id)}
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
      )}

      {/* SECTION 4: Screens & States */}
      {(activeTab === "all" || activeTab === "screens") && (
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
                  onClick={() => setSelectedScreenId(scr.id)}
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
                      onClick={() => selectInspectingById("screen", activeScreen.id)}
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
      )}

      {/* SECTION 5: User Flows & Journeys */}
      {(activeTab === "all" || activeTab === "flows") && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-sm font-bold text-foreground tracking-tight flex items-center gap-2">
              <Workflow className="h-4 w-4 text-purple-400" />
              User Flows &amp; Journeys
            </h3>
            <div className="flex flex-wrap items-center gap-3">
              {activeTab === "flows" && clients.length > 0 && (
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
                    onChange={(e) => setSelectedClientId(e.target.value)}
                    className="bg-card border border-border text-xs rounded-xl px-3 py-1.5 text-foreground focus:outline-none focus:ring-1 focus:ring-primary cursor-pointer"
                  >
                    {clients.map((c) => (
                      <option key={c.id} value={c.id}>
                        {formatDisplayTitle(c.title, c.id)}
                      </option>
                    ))}
                  </select>
                </div>
              )}
              <div className="flex items-center gap-1 bg-muted/40 p-0.5 rounded-lg border border-border/60 text-xs">
                <button
                  type="button"
                  onClick={() => setFlowsLayout("split")}
                  className={cn(
                    "px-2.5 py-0.5 rounded-md text-[11px] font-medium transition-colors cursor-pointer",
                    flowsLayout === "split"
                      ? "bg-card text-foreground shadow-xs font-semibold"
                      : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  2 Columns
                </button>
                <button
                  type="button"
                  onClick={() => setFlowsLayout("stacked")}
                  className={cn(
                    "px-2.5 py-0.5 rounded-md text-[11px] font-medium transition-colors cursor-pointer",
                    flowsLayout === "stacked"
                      ? "bg-card text-foreground shadow-xs font-semibold"
                      : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  Full Width
                </button>
              </div>
              <span className="text-xs text-muted-foreground hidden sm:inline">
                {flows.length} user {flows.length === 1 ? "journey" : "journeys"}
              </span>
            </div>
          </div>

          <div className={cn("grid gap-4", flowsLayout === "split" ? "grid-cols-1 lg:grid-cols-2" : "grid-cols-1")}>
            {/* Client Flows Panel */}
            <div id="clientFlowsPanel" className="space-y-3">
              <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                <Workflow className="h-4 w-4 text-primary" />
                Client Flows ({clientFlows.length})
              </h4>
              <div className="space-y-3">
                {clientFlows.length === 0 ? (
                  <div className="p-4 rounded-xl border border-dashed border-border/80 text-xs text-muted-foreground text-center">
                    No flows declared for this client.
                  </div>
                ) : (
                  clientFlows.map((flow) => (
                    <FlowCard
                      key={flow.id}
                      flow={flow}
                      badgeLabel={
                        flow.trigger ? humanizeToken(flow.trigger) : formatFlowType(flow.flow_type)
                      }
                      stepsHeading={`Journey Steps (${flow.steps?.length || 0})`}
                      stepAccent="primary"
                      outcomePrefix="↳ Outcome: "
                      diagramHeading="Flow Diagram"
                      diagramIdPrefix="flow"
                      minHeight="280px"
                      expandedHeight="520px"
                      darkMode={darkMode}
                      resetFullscreenSignal={initialSelectedNonce}
                      onOpenFullscreen={openFlowFullscreen}
                    />
                  ))
                )}
              </div>
            </div>

            {/* Cross-Client Flows Panel */}
            <div id="omnichannelFlowsPanel" className="space-y-3">
              <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                <Workflow className="h-4 w-4 text-purple-400" />
                Cross-Client Flows ({omnichannelFlows.length})
              </h4>
              <div className="space-y-3">
                {omnichannelFlows.length === 0 ? (
                  <div className="p-4 rounded-xl border border-dashed border-border/80 text-xs text-muted-foreground text-center">
                    No cross-client flows declared.
                  </div>
                ) : (
                  omnichannelFlows.map((flow) => (
                    <FlowCard
                      key={flow.id}
                      flow={flow}
                      badgeLabel={
                        flow.client
                          ? resolveEntityTitle(flow.client, labelIndex)
                          : formatFlowType(flow.flow_type || "cross_client")
                      }
                      stepsHeading="Sequence Steps"
                      stepAccent="purple"
                      outcomePrefix="↳ "
                      diagramHeading="Sequence Diagram"
                      diagramIdPrefix="omni-flow"
                      minHeight="360px"
                      expandedHeight="600px"
                      darkMode={darkMode}
                      resetFullscreenSignal={initialSelectedNonce}
                      onOpenFullscreen={openFlowFullscreen}
                    />
                  ))
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Native Top-Layer Full-Screen Flow Explorer (<dialog> via FullscreenDialog showModal) */}
      <FullscreenDialog
        id="flowFullscreenDialog"
        open={Boolean(fullscreenFlow)}
        onClose={() => clearFullscreenFlow(false)}
        title={
          fullscreenFlow
            ? formatDisplayTitle(fullscreenFlow.title, fullscreenFlow.id)
            : "User Flow"
        }
        closeAriaLabel="Exit full screen flow"
        headerIcon={<Workflow className="h-4 w-4 text-primary shrink-0" aria-hidden="true" />}
        headerBadge={
          fullscreenFlow ? (
            <Badge variant="outline" className="text-[10px] shrink-0">
              {fullscreenFlow.trigger
                ? humanizeToken(fullscreenFlow.trigger)
                : formatFlowType(fullscreenFlow.flow_type)}
            </Badge>
          ) : undefined
        }
        headerActions={
          fullscreenFlow ? (
            <>
              {Boolean(fullscreenFlow.steps && fullscreenFlow.steps.length > 0) && (
                <button
                  type="button"
                  aria-pressed={showFullscreenSteps}
                  onClick={() => setShowFullscreenSteps((prev) => !prev)}
                  className={cn(
                    "inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border transition-colors cursor-pointer",
                    showFullscreenSteps
                      ? "bg-primary/10 text-primary border-primary/30"
                      : "bg-muted/40 text-muted-foreground border-border hover:text-foreground"
                  )}
                >
                  <ListOrdered className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Steps ({fullscreenFlow.steps!.length})</span>
                </button>
              )}
              {hasSpecBodyOrChunk(fullscreenFlow.id, fullscreenFlow.body) && (
                <button
                  type="button"
                  onClick={() => {
                    const flowId = fullscreenFlow.id;
                    clearFullscreenFlow(false);
                    selectInspectingById("flow", flowId);
                  }}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-border bg-muted/40 text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                >
                  <FileText className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Read Spec</span>
                </button>
              )}
            </>
          ) : undefined
        }
      >
        {fullscreenFlow && (
          <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-hidden">
            {Boolean(fullscreenFlow.steps && fullscreenFlow.steps.length > 0) &&
              showFullscreenSteps && (
                <aside
                  aria-label="Flow steps"
                  className="w-full lg:w-80 xl:w-96 shrink-0 border-b lg:border-b-0 lg:border-r border-border/70 overflow-y-auto p-4 space-y-3 max-h-[35vh] lg:max-h-none"
                >
                  {fullscreenFlow.description && (
                    <p className="text-xs text-muted-foreground leading-relaxed pb-2 border-b border-border/60">
                      {fullscreenFlow.description}
                    </p>
                  )}
                  <FlowStepsList steps={fullscreenFlow.steps!} variant="ordered" />
                </aside>
              )}

            <div className="flex-1 min-w-0 min-h-0 p-3 flex flex-col">
              {fullscreenFlow.mermaid ? (
                <MermaidDiagram
                  id={`flow-fullscreen-${fullscreenFlow.id}`}
                  code={fullscreenFlow.mermaid}
                  darkMode={darkMode}
                  minHeight="100%"
                  expandedHeight="100%"
                  wheelZoom="always"
                  allowFullscreen={false}
                  className="flex-1 h-full border-0 bg-transparent rounded-none"
                />
              ) : (
                <div className="flex-1 flex items-center justify-center text-sm text-muted-foreground">
                  No flow diagram defined for this journey.
                </div>
              )}
            </div>
          </div>
        )}
      </FullscreenDialog>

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
