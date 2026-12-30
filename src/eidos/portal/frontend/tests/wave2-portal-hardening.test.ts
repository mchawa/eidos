// @vitest-environment jsdom
import * as React from "react";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, describe, expect, test, vi } from "vitest";

import { BusinessView } from "@/components/views/BusinessView";
import {
  FlowCard,
  FlowFullscreenDialog,
  FlowStepsList,
} from "@/components/views/design/DesignFlowsSection";
import {
  buildMermaidConfig,
  loadMermaid,
  renderMermaidSvg,
} from "@/lib/mermaid";
import { EntityLabelProvider } from "@/lib/presentation";
import type { PortalData, SpecFlow } from "@/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

beforeAll(() => {
  if (typeof SVGElement !== "undefined") {
    const proto = SVGElement.prototype as unknown as {
      getBBox?: () => { x: number; y: number; width: number; height: number };
      getComputedTextLength?: () => number;
    };
    if (!proto.getBBox) {
      proto.getBBox = () => ({ x: 0, y: 0, width: 100, height: 40 });
    }
    if (!proto.getComputedTextLength) {
      proto.getComputedTextLength = () => 80;
    }
  }
});

function parseRenderedSvg(svgHtml: string): DocumentFragment {
  const tpl = document.createElement("template");
  tpl.innerHTML = svgHtml;
  return tpl.content;
}

function makePortalData(overrides?: Partial<PortalData>): PortalData {
  return {
    overview: {
      system_id: "SYS-WAVE2",
      system_title: "Wave 2 Hardening System",
      total_specs: 4,
      valid_specs: 4,
      is_clean: true,
      components_count: 1,
      deltas_count: 0,
      design_systems_count: 0,
      ui_components_count: 0,
      screens_count: 0,
      clients_count: 0,
      flows_count: 0,
      explorations_count: 0,
    },
    validation: {
      is_clean: true,
      total_docs: 4,
      valid_docs: 4,
      schema_errors: {},
      broken_references: [],
      warnings: [],
      warning_count: 0,
    },
    components: [],
    contracts: [],
    domains: [],
    capabilities: [],
    personas: [],
    policies: [],
    invariants: [],
    decisions: [],
    deltas: { proposed: [], in_review: [], approved: [], applied: [], rejected: [] },
    design_systems: [],
    ui_components: [],
    clients: [],
    flows: [],
    screens: [],
    explorations: [],
    diagrams: {
      c4_context: "graph TD\n  SYS[Wave 2]",
      c4_containers: "graph TD\n  CNT[Core]",
      c4_components: {},
    },
    specs: [],
    ...overrides,
  };
}

describe("Wave 2 Portal Hardening (PORTAL-1..6)", () => {
  let container: HTMLDivElement;
  let root: Root | null = null;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    if (root) {
      await act(async () => {
        root!.unmount();
      });
      root = null;
    }
    container.remove();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  // -------------------------------------------------------------------------
  // PORTAL-1: CSS child combinator `>` preserved in sequenceDiagram & classDef
  // -------------------------------------------------------------------------
  test("PORTAL-1: preserves CSS child combinator `>` for real Mermaid sequenceDiagram actor text and flowchart classDef >*", async () => {
    const seq = [
      "sequenceDiagram",
      "  participant User",
      "  participant Portal",
      "  User->>Portal: Open dashboard",
      "  Portal-->>User: Render view",
    ].join("\n");

    const seqRes = await renderMermaidSvg("w2-portal1-seq", seq, false);
    const seqFrag = parseRenderedSvg(seqRes.svg);
    const seqCss = seqFrag.querySelector("style")?.textContent || "";
    expect(seqCss).toMatch(/text\.actor\s*>\s*tspan\s*\{[^}]*stroke:\s*none/i);

    const flow = [
      "flowchart LR",
      "  A[Gateway]:::accent --> B[Worker]",
      "  classDef accent fill:#1d5fd1,stroke:#0b3b8c,color:#ffffff",
    ].join("\n");

    const flowRes = await renderMermaidSvg("w2-portal1-classdef", flow, false);
    const flowFrag = parseRenderedSvg(flowRes.svg);
    const flowCss = flowFrag.querySelector("style")?.textContent || "";
    expect(flowCss).toMatch(/\.accent\s*>\s*\*\s*\{[^}]*fill:\s*(?:#1d5fd1|rgb\(\s*29,\s*95,\s*209\s*\))/i);
    expect(flowCss).toMatch(/\.accent\s+span\s*\{[^}]*color:\s*(?:#ffffff|rgb\(\s*255,\s*255,\s*255\s*\))/i);
  });

  // -------------------------------------------------------------------------
  // PORTAL-2: Native Mermaid `secure` directive lockdown
  // -------------------------------------------------------------------------
  test("PORTAL-2: locks Mermaid secure keys so directives cannot override themeCSS or fontFamily", async () => {
    const cfgLight = buildMermaidConfig(false);
    const cfgDark = buildMermaidConfig(true);
    for (const cfg of [cfgLight, cfgDark]) {
      expect(Array.isArray(cfg.secure)).toBe(true);
      for (const key of [
        "secure",
        "securityLevel",
        "maxTextSize",
        "maxEdges",
        "themeCSS",
        "fontFamily",
        "theme",
        "themeVariables",
        "htmlLabels",
        "flowchart",
        "dompurifyConfig",
      ]) {
        expect(cfg.secure).toContain(key);
      }
    }

    // Native Mermaid `secure` array denies themeCSS & fontFamily overrides via %%{init}%%
    const mermaid = await loadMermaid();
    mermaid.initialize(buildMermaidConfig(false));
    const directRes = await mermaid.render(
      "w2-portal2-secure-direct",
      '%%{init: {"themeCSS": ".node { background-image: url(https://example.invalid/direct.png); }", "fontFamily": "EvilFont"}}%%\ngraph TD\n  A[Safe] --> B[End]',
    );
    expect(directRes.svg).not.toContain("direct.png");
    expect(directRes.svg).not.toContain("EvilFont");
    document.getElementById("dw2-portal2-secure-direct")?.remove();
  });

  // -------------------------------------------------------------------------
  // PORTAL-3: renderQueue timeout guard
  // -------------------------------------------------------------------------
  test("PORTAL-3: renderQueue timeout guard aborts hanging mermaid.render and allows subsequent renders", async () => {
    const mermaid = await loadMermaid();
    const renderSpy = vi.spyOn(mermaid, "render");
    renderSpy.mockImplementationOnce(
      () =>
        new Promise<{ svg: string; diagramType: string }>(() => {
          // Never resolves — simulates hung decode/layout
        }),
    );

    await expect(
      renderMermaidSvg("w2-portal3-hang", "graph TD\n  A --> B", false, { timeoutMs: 30 }),
    ).rejects.toThrow(/timed out/i);

    renderSpy.mockRestore();

    // Subsequent diagram on the same global renderQueue must succeed immediately
    const recovered = await renderMermaidSvg("w2-portal3-recover", "graph TD\n  A[OK] --> B[Done]", false);
    expect(recovered.svg).toContain("<svg");
    expect(recovered.svg).toContain("OK");
  });

  // -------------------------------------------------------------------------
  // PORTAL-5: BusinessView & BusinessInspectorDrawer survive malformed arrays
  // -------------------------------------------------------------------------
  test("PORTAL-5: BusinessView and BusinessInspectorDrawer render cleanly when policies/personas/boundaries/invariants are non-arrays", async () => {
    const malformedData = makePortalData({
      domains: [
        {
          id: "DOM-BAD",
          title: "Malformed Domain",
          mission: "Domain with non-array boundaries",
          boundaries: {
            responsibilities: "not-an-array" as unknown as string[],
            out_of_scope: 123 as unknown as string[],
          },
        },
      ],
      capabilities: [
        {
          id: "CAP-BAD",
          title: "Malformed Capability",
          domain: "DOM-BAD",
          summary: "Draft capability with scalar policies/personas",
          business: {
            jtbd: { nested: 1 } as unknown as string,
            policies: "POL-001" as unknown as string[],
            personas: "PER-001" as unknown as string[],
          },
          technical: "bad-tech" as unknown as NonNullable<PortalData["capabilities"][number]["technical"]>,
          invariants: "not-an-array" as unknown as PortalData["invariants"],
        },
      ],
      policies: [
        {
          id: "POL-001",
          title: "Strict Policy",
          category: "governance",
          invariants: null as unknown as PortalData["invariants"],
        },
      ],
      personas: [
        {
          id: "PER-001",
          title: "Draft Persona",
          role: "Reviewer",
          archetype: "human",
          goals: "not-an-array" as unknown as string[],
          pain_points: 42 as unknown as string[],
          interaction_modes: {} as unknown as string[],
        },
      ],
    });

    await act(async () => {
      root!.render(
        React.createElement(
          EntityLabelProvider,
          { data: malformedData },
          React.createElement(BusinessView, { data: malformedData }),
        ),
      );
    });
    expect(container.textContent).toContain("Malformed Domain");
    expect(container.textContent).toContain("Strict Policy");

    // Open each entity drawer to exercise BusinessInspectorDrawer guards
    for (const label of ["Strict Policy", "Malformed Domain", "Malformed Capability", "Draft Persona"]) {
      const btn = Array.from(container.querySelectorAll("button")).find((b) =>
        b.textContent?.includes(label),
      );
      expect(btn).toBeTruthy();
      await act(async () => {
        btn!.click();
      });
      expect(document.body.textContent).toContain(label);
    }
  });

  // -------------------------------------------------------------------------
  // PORTAL-6: DesignFlowsSection safely renders object/malformed flow steps
  // -------------------------------------------------------------------------
  test("PORTAL-6: FlowStepsList, FlowCard, and FlowFullscreenDialog safely render malformed object step fields", async () => {
    const malformedFlow = {
      id: "FLOW-BAD",
      title: "Malformed Checkout Flow",
      status: "draft",
      flow_type: "client_internal",
      client: null,
      clients: [],
      capabilities: [],
      description: { unexpected: "object" } as unknown as string,
      steps: [
        {
          step: { nested: 1 } as unknown as number,
          title: { bad: true } as unknown as string,
          action: "Click Pay",
          outcome: { obj: 2 } as unknown as string,
        },
      ],
      mermaid: "",
    } as SpecFlow;

    await act(async () => {
      root!.render(
        React.createElement(
          "div",
          null,
          React.createElement(FlowStepsList, { steps: malformedFlow.steps!, variant: "card" }),
          React.createElement(FlowStepsList, { steps: malformedFlow.steps!, variant: "ordered" }),
          React.createElement(FlowCard, {
            flow: malformedFlow,
            badgeLabel: "Flow",
            stepsHeading: "Steps",
            diagramHeading: "Diagram",
            diagramIdPrefix: "flow",
            minHeight: "200px",
            expandedHeight: "400px",
            onOpenFullscreen: () => {},
          }),
          React.createElement(FlowFullscreenDialog, {
            fullscreenFlow: malformedFlow,
            showFullscreenSteps: true,
            onToggleSteps: () => {},
            onClose: () => {},
            onReadSpec: () => {},
          }),
        ),
      );
    });

    expect(container.textContent).toContain("Click Pay");
    expect(container.textContent).toContain("Malformed Checkout Flow");
  });
});
