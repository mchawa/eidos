import * as React from "react";
import { Workflow, Maximize, ListOrdered, FileText } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { FullscreenDialog } from "@/components/ui/FullscreenDialog";
import { MermaidDiagram } from "@/components/ui/MermaidDiagram";
import { hasSpecBodyOrChunk } from "@/lib/specChunks";
import {
  formatDisplayTitle,
  formatFlowType,
  humanizeToken,
  resolveEntityTitle,
} from "@/lib/presentation";
import { cn } from "@/lib/utils";
import type { SpecClient, SpecFlow, SpecFlowStep } from "@/types";
import type { DesignSubTab } from "./designHelpers";

function toSafeDisplayText(val: unknown): string {
  if (val === null || val === undefined) return "";
  if (typeof val === "string") return val;
  if (typeof val === "number" || typeof val === "boolean") return String(val);
  return "";
}

export function FlowStepsList({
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
        {safeSteps.map((st, idx) => {
          const stepLabel = toSafeDisplayText(st.step) || String(idx + 1);
          const stepTitle = toSafeDisplayText(st.title);
          const stepAction = toSafeDisplayText(st.action);
          const stepOutcome = toSafeDisplayText(st.outcome);
          return (
            <li key={`${stepLabel}-${idx}`} className="py-2.5 first:pt-0 flex items-start gap-2.5 text-xs">
              <span className="h-5 w-5 rounded-full bg-primary/15 text-primary font-bold text-[10px] flex items-center justify-center shrink-0 mt-0.5">
                {stepLabel}
              </span>
              <div className="space-y-0.5 min-w-0">
                <p className="font-semibold text-foreground leading-snug">{stepTitle || stepAction}</p>
                {stepAction && stepTitle && (
                  <p className="text-[11px] text-muted-foreground leading-relaxed">{stepAction}</p>
                )}
                {stepOutcome && (
                  <p className="text-[11px] text-emerald-500 dark:text-emerald-400">
                    {outcomePrefix}
                    {stepOutcome}
                  </p>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    );
  }

  return (
    <div className="space-y-1.5">
      {safeSteps.map((st, idx) => {
        const stepLabel = toSafeDisplayText(st.step) || String(idx + 1);
        const stepTitle = toSafeDisplayText(st.title);
        const stepAction = toSafeDisplayText(st.action);
        const stepOutcome = toSafeDisplayText(st.outcome);
        return (
          <div
            key={`${stepLabel}-${idx}`}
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
              {stepLabel}
            </span>
            <div className="space-y-0.5">
              <span className="font-semibold text-foreground text-[11px]">
                {stepTitle || stepAction}
              </span>
              {stepAction && stepTitle && (
                <p className="text-[10px] text-muted-foreground">{stepAction}</p>
              )}
              {stepOutcome && (
                <p className="text-[10px] text-emerald-400">
                  {outcomePrefix}
                  {stepOutcome}
                </p>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function FlowCard({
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
  const flowDescription = toSafeDisplayText(flow.description);
  const flowSteps = Array.isArray(flow.steps) ? flow.steps : [];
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
      {flowDescription && <p className="text-[11px] text-muted-foreground">{flowDescription}</p>}

      {flowSteps.length > 0 && (
        <div className="space-y-1.5 pt-2 border-t border-border/60">
          <span className="text-[10px] font-bold text-foreground uppercase tracking-wider block">
            {stepsHeading}
          </span>
          <FlowStepsList
            steps={flowSteps}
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

export interface DesignFlowsSectionProps {
  activeTab: DesignSubTab;
  clients: SpecClient[];
  activeClient: SpecClient | undefined;
  flows: SpecFlow[];
  clientFlows: SpecFlow[];
  omnichannelFlows: SpecFlow[];
  flowsLayout: "split" | "stacked";
  onFlowsLayoutChange: (layout: "split" | "stacked") => void;
  onSelectClient: (id: string) => void;
  onOpenFullscreen: (flow: SpecFlow) => void;
  darkMode?: boolean;
  initialSelectedNonce?: number;
  labelIndex: Map<string, string>;
}

export function DesignFlowsSection({
  activeTab,
  clients,
  activeClient,
  flows,
  clientFlows,
  omnichannelFlows,
  flowsLayout,
  onFlowsLayoutChange,
  onSelectClient,
  onOpenFullscreen,
  darkMode,
  initialSelectedNonce,
  labelIndex,
}: DesignFlowsSectionProps) {
  return (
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
                onChange={(e) => onSelectClient(e.target.value)}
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
              onClick={() => onFlowsLayoutChange("split")}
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
              onClick={() => onFlowsLayoutChange("stacked")}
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
                  onOpenFullscreen={onOpenFullscreen}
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
                  onOpenFullscreen={onOpenFullscreen}
                />
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

export interface FlowFullscreenDialogProps {
  fullscreenFlow: SpecFlow | null;
  showFullscreenSteps: boolean;
  onToggleSteps: () => void;
  onClose: () => void;
  onReadSpec: (flowId: string) => void;
  darkMode?: boolean;
}

export function FlowFullscreenDialog({
  fullscreenFlow,
  showFullscreenSteps,
  onToggleSteps,
  onClose,
  onReadSpec,
  darkMode,
}: FlowFullscreenDialogProps) {
  const fullscreenSteps = Array.isArray(fullscreenFlow?.steps) ? fullscreenFlow.steps : [];
  const fullscreenDescription = toSafeDisplayText(fullscreenFlow?.description);
  return (
    <FullscreenDialog
      id="flowFullscreenDialog"
      open={Boolean(fullscreenFlow)}
      onClose={onClose}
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
            {fullscreenSteps.length > 0 && (
              <button
                type="button"
                aria-pressed={showFullscreenSteps}
                onClick={onToggleSteps}
                className={cn(
                  "inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border transition-colors cursor-pointer",
                  showFullscreenSteps
                    ? "bg-primary/10 text-primary border-primary/30"
                    : "bg-muted/40 text-muted-foreground border-border hover:text-foreground"
                )}
              >
                <ListOrdered className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Steps ({fullscreenSteps.length})</span>
              </button>
            )}
            {hasSpecBodyOrChunk(fullscreenFlow.id, fullscreenFlow.body) && (
              <button
                type="button"
                onClick={() => onReadSpec(fullscreenFlow.id)}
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
          {fullscreenSteps.length > 0 && showFullscreenSteps && (
            <aside
              aria-label="Flow steps"
              className="w-full lg:w-80 xl:w-96 shrink-0 border-b lg:border-b-0 lg:border-r border-border/70 overflow-y-auto p-4 space-y-3 max-h-[35vh] lg:max-h-none"
            >
              {fullscreenDescription && (
                <p className="text-xs text-muted-foreground leading-relaxed pb-2 border-b border-border/60">
                  {fullscreenDescription}
                </p>
              )}
              <FlowStepsList steps={fullscreenSteps} variant="ordered" />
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
  );
}
