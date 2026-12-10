// @vitest-environment jsdom
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { delimiter, resolve } from "node:path";
import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";
import mermaid from "mermaid";
import { AsciiDocRenderer } from "@/components/ui/AsciiDocRenderer";
import {
  ArchitectureView,
  extractMermaidNodeCoreId,
  resolveC4DiagramNode,
} from "@/components/views/ArchitectureView";
import { CatalogView, findMatchingSpecs } from "@/components/views/CatalogView";
import { DeltasView } from "@/components/views/DeltasView";
import { DesignView } from "@/components/views/DesignView";
import {
  applyC4BlastRadiusEdges,
  applyC4ConnectionHighlight,
  parseMermaidEdges,
  resolveSvgNodeId,
} from "@/lib/c4Highlight";
import {
  EntityLabelProvider,
  buildEntityLabelIndex,
  resolveEntityTitle,
} from "@/lib/presentation";
import { SPEC_NAV_EVENT, type SpecNavDetail } from "@/lib/specNav";
import type { PortalData } from "@/types";

const REPO_ROOT = resolve(__dirname, "../../../../..");

function runEidosPython(pyScript: string): string {
  const candidates = [
    process.env.EIDOS_PYTHON,
    resolve(REPO_ROOT, ".venv/bin/python"),
    resolve(REPO_ROOT, ".venv/Scripts/python.exe"),
    "python3",
  ].filter((c): c is string => Boolean(c) && (c === "python3" || existsSync(c)));

  const srcPath = resolve(REPO_ROOT, "src");
  const pythonPath = process.env.PYTHONPATH
    ? `${srcPath}${delimiter}${process.env.PYTHONPATH}`
    : srcPath;
  let lastErr: unknown = null;
  for (const py of candidates) {
    try {
      return execFileSync(py, ["-c", pyScript], {
        cwd: REPO_ROOT,
        env: { ...process.env, PYTHONPATH: pythonPath },
        encoding: "utf-8",
        stdio: ["ignore", "pipe", "pipe"],
      });
    } catch (err) {
      lastErr = err;
    }
  }
  throw lastErr ?? new Error("No Python interpreter with eidos installed found (set EIDOS_PYTHON).");
}

function installMermaidJsdomPolyfills(): () => void {
  const g = globalThis as Record<string, unknown>;
  const origCSSStyleSheet = g.CSSStyleSheet;
  const svgProto = SVGElement.prototype as unknown as {
    getBBox?: () => { x: number; y: number; width: number; height: number };
    getComputedTextLength?: () => number;
  };
  const origGetBBox = svgProto.getBBox;
  const origGetComputedTextLength = svgProto.getComputedTextLength;

  if (!origCSSStyleSheet) {
    g.CSSStyleSheet = class {
      cssRules: Array<{ cssText: string }> = [];
      insertRule(rule: string) {
        this.cssRules.push({ cssText: rule });
      }
      replaceSync() {}
    };
  }
  svgProto.getBBox = () => ({ x: 0, y: 0, width: 120, height: 48 });
  svgProto.getComputedTextLength = () => 60;

  return () => {
    if (!origCSSStyleSheet) {
      delete g.CSSStyleSheet;
    } else {
      g.CSSStyleSheet = origCSSStyleSheet;
    }
    svgProto.getBBox = origGetBBox;
    svgProto.getComputedTextLength = origGetComputedTextLength;
  };
}

let customRenderMermaidSvg: ((id: string, rawCode: string, dark: boolean) => Promise<{ svg: string }>) | null =
  null;

vi.mock("@/lib/mermaid", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/mermaid")>();
  return {
    ...actual,
    renderMermaidSvg: async (id: string, rawCode: string, dark: boolean) => {
      if (customRenderMermaidSvg) {
        return customRenderMermaidSvg(id, rawCode, dark);
      }
      return actual.renderMermaidSvg(id, rawCode, dark);
    },
  };
});

let mountedContainer: HTMLDivElement | null = null;
let mountedRoot: Root | null = null;

async function mountElement(node: React.ReactElement): Promise<HTMLDivElement> {
  mountedContainer = document.createElement("div");
  document.body.appendChild(mountedContainer);
  mountedRoot = createRoot(mountedContainer);
  await React.act(async () => {
    mountedRoot!.render(node);
  });
  return mountedContainer;
}

afterEach(async () => {
  customRenderMermaidSvg = null;
  if (mountedRoot) {
    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
  }
  if (mountedContainer) {
    mountedContainer.remove();
    mountedContainer = null;
  }
  document.body.style.overflow = "";
  vi.restoreAllMocks();
});

const L2_MERMAID_SOURCE = `graph TD
  PER_DEV["<b>Platform Engineer</b><br/><i>Operator</i>"]
  subgraph SYS_BOUNDARY ["System Boundary: Acme Platform"]
    subgraph SUB_TIER_SERVICE ["Tier 1: Service Layer"]
      CNT_BILLING["<b>Billing Service</b><br/><i>Service</i>"]
      CNT_CORE["<b>Core Ledger</b><br/><i>Library</i>"]
    end
  end
  PER_DEV ==>|"Runs CLI"| CNT_BILLING
  CNT_BILLING -->|"REST HTTP • Orders Interface"| CNT_CORE
`;

const L3_MERMAID_SOURCE = `graph TD
  subgraph subgraph_CNT_BILLING ["Billing Service"]
    mod_CMP_LEDGER["<b>Ledger Engine</b>"]
    mod_CMP_ROUTER["<b>Payment Router</b>"]
    mod_CMP_ROUTER -.-> mod_CMP_LEDGER
  end
  peer_CNT_CORE["<b>Core Ledger</b><br/><i>Related Container</i>"]
  ctr_CTR_ORDERS_API["<b>Orders Interface</b><br/><i>Interface Contract</i>"]
  mod_CMP_LEDGER ==>|"Depends On"| peer_CNT_CORE
  mod_CMP_ROUTER -->|"Provides Interface"| ctr_CTR_ORDERS_API
`;

function buildV42PortalData(): PortalData {
  return {
    overview: {
      system_id: "SYS-ACME",
      system_title: "Acme Platform",
      total_specs: 14,
      valid_specs: 14,
      is_clean: true,
      domains_count: 2,
      capabilities_count: 2,
      policies_count: 0,
      personas_count: 2,
      components_count: 2,
      contracts_count: 1,
      deltas_count: 1,
      invariants_count: 0,
      decisions_count: 0,
    },
    specs: [
      {
        id: "SYS-ACME",
        title: "Acme Platform",
        type: "product/system",
        path: "eidos/system.adoc",
        is_valid: true,
        frontmatter: { id: "SYS-ACME", title: "Acme Platform" },
        body: "= Acme Platform\n",
      },
      {
        id: "DOM-BILLING",
        title: "Billing Operations",
        type: "product/domain",
        path: "eidos/domains/billing/domain.adoc",
        is_valid: true,
        frontmatter: { id: "DOM-BILLING", title: "Billing Operations" },
        body: "= Billing Operations\n",
      },
      {
        id: "DOM-IDENTITY",
        title: "Identity Access",
        type: "product/domain",
        path: "eidos/domains/identity/domain.adoc",
        is_valid: true,
        frontmatter: { id: "DOM-IDENTITY", title: "Identity Access" },
        body: "= Identity Access\n",
      },
      {
        id: "CAP-INVOICE",
        title: "Invoice Generation",
        type: "product/capability",
        path: "eidos/domains/billing/capabilities/invoice.adoc",
        is_valid: true,
        frontmatter: { id: "CAP-INVOICE", title: "Invoice Generation", domain: "../domain.adoc" },
        body: "= Invoice Generation\n",
      },
      {
        id: "CAP-TAX",
        title: "Tax Calculation",
        type: "product/capability",
        path: "eidos/domains/billing/capabilities/tax.adoc",
        is_valid: true,
        frontmatter: {
          id: "CAP-TAX",
          title: "Tax Calculation",
          domain: "domains/billing/domain.adoc",
        },
        body: "= Tax Calculation\n",
      },
      {
        id: "CNT-PORTAL-SVC",
        title: "Web Portal Container",
        type: "tech/container",
        path: "eidos/architecture/containers/portal.adoc",
        is_valid: true,
        frontmatter: { id: "CNT-PORTAL-SVC", title: "Web Portal Container" },
        body: "= Web Portal Container\n",
      },
      {
        id: "DS-ACME",
        title: "Acme Design System",
        type: "design/system",
        path: "eidos/design/systems/acme/system.adoc",
        is_valid: true,
        frontmatter: { id: "DS-ACME", title: "Acme Design System" },
        body: "= Acme Design System\n",
      },
      {
        id: "CLT-WEB",
        title: "Web Portal Client",
        type: "design/client",
        path: "eidos/design/clients/portal.adoc",
        is_valid: true,
        frontmatter: {
          id: "CLT-WEB",
          title: "Web Portal Client",
          screens: ["./screens/dashboard.adoc", "home.adoc"],
          flows: ["../flows/sync.adoc"],
        },
        body: "= Web Portal Client\n",
      },
      {
        id: "CLT-CLI",
        title: "Command Line Client",
        type: "design/client",
        path: "eidos/design/clients/cli.adoc",
        is_valid: true,
        frontmatter: {
          id: "CLT-CLI",
          title: "Command Line Client",
          screens: [],
          flows: ["../flows/sync.adoc"],
        },
        body: "= Command Line Client\n",
      },
      {
        id: "SCR-DASHBOARD",
        title: "Billing Dashboard",
        type: "design/screen",
        path: "eidos/design/clients/screens/dashboard.adoc",
        is_valid: true,
        frontmatter: { id: "SCR-DASHBOARD", title: "Billing Dashboard" },
        body: "= Billing Dashboard\n",
      },
      {
        id: "SCR-WELCOME-HOME",
        title: "Welcome Home Screen",
        type: "design/screen",
        path: "eidos/design/other/welcome-home.adoc",
        is_valid: true,
        frontmatter: { id: "SCR-WELCOME-HOME", title: "Welcome Home Screen" },
        body: "= Welcome Home Screen\n",
      },
      {
        id: "FLOW-SYNC",
        title: "Cross-Client Sync",
        type: "design/flow",
        path: "eidos/design/flows/sync.adoc",
        is_valid: true,
        frontmatter: {
          id: "FLOW-SYNC",
          title: "Cross-Client Sync",
          flow_type: "cross_client",
          steps: [
            { step: 1, client: "CLT-WEB", action: "Trigger sync" },
            { step: 2, client: "CLT-CLI", action: "Confirm sync" },
          ],
        },
        body: "= Cross-Client Sync\n",
      },
    ],
    domains: [
      {
        id: "DOM-BILLING",
        title: "Billing Operations",
        mission: "Handles invoicing and tax calculation.",
        path: "eidos/domains/billing/domain.adoc",
      },
      {
        id: "DOM-IDENTITY",
        title: "Identity Access",
        mission: "Handles user authentication.",
        path: "eidos/domains/identity/domain.adoc",
      },
    ],
    capabilities: [
      {
        id: "CAP-INVOICE",
        title: "Invoice Generation",
        domain: "DOM-BILLING",
        summary: "Generates invoices.",
        path: "eidos/domains/billing/capabilities/invoice.adoc",
      },
      {
        id: "CAP-TAX",
        title: "Tax Calculation",
        domain: "DOM-BILLING",
        summary: "Computes taxes.",
        path: "eidos/domains/billing/capabilities/tax.adoc",
      },
    ],
    policies: [],
    personas: [
      {
        id: "PER-DEV",
        title: "Acme Platform Engineer",
        role: "Billing Service Operator",
        archetype: "operator",
      },
      {
        id: "PER-ADMIN",
        title: "Platform Admin",
        role: "Administrator",
        archetype: "admin",
      },
    ],
    components: [
      {
        id: "CNT-BILLING",
        title: "Billing Service",
        container_type: "service",
        runtime: "Python 3.12",
        tier: "tier_service",
        tier_name: "Service Layer",
        source_path: "src/billing",
        internal_components: [
          {
            id: "CMP-LEDGER",
            title: "Ledger Engine",
            responsibility: "Records double-entry ledger mutations.",
          },
          {
            id: "CMP-ROUTER",
            title: "Payment Router",
            responsibility: "Routes incoming payment webhooks.",
          },
        ],
        dependencies: { internal_containers: ["CNT-CORE"], external_services: [] },
        contracts: { provides: ["CTR-ORDERS-API"], consumes: [] },
      },
      {
        id: "CNT-CORE",
        title: "Core Ledger",
        container_type: "library",
        runtime: "Python 3.12",
        tier: "tier_core",
        tier_name: "Core Layer",
        source_path: "src/core",
        internal_components: [],
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: [], consumes: ["CTR-ORDERS-API"] },
      },
    ],
    contracts: [
      {
        id: "CTR-ORDERS-API",
        title: "Orders Interface",
        protocol: "rest_http",
        container: "CNT-BILLING",
        specification_file: "openapi.yaml",
        description: "== Orders Interface\nPOST /v1/orders",
      },
    ],
    decisions: [],
    invariants: [],
    deltas: {
      proposed: [
        {
          id: "DLT-2026-001",
          title: "Refresh Checkout Theme",
          kind: "feature",
          status: "proposed",
          motivation: "Align dashboard visuals with updated tokens.",
          mutations: [{ operation: "modify", target: "SCR-DASHBOARD" }],
          blast_radius: {
            impact_level: "medium",
            impacted_containers: ["CNT-BILLING"],
            impacted_components: ["CMP-LEDGER"],
            impacted_design_systems: ["DS-ACME"],
            impacted_screens: ["SCR-DASHBOARD"],
            impacted_personas: ["PER-ADMIN"],
          },
        },
      ],
      in_review: [],
      approved: [],
      applied: [],
    },
    explorations: [],
    design_systems: [{ id: "DS-ACME", title: "Acme Design System", tokens: {} }],
    clients: [
      {
        id: "CLT-WEB",
        title: "Web Portal Client",
        platform: "web",
        design_system: "DS-ACME",
        screens: [],
      },
      {
        id: "CLT-CLI",
        title: "Command Line Client",
        platform: "cli",
        design_system: "DS-ACME",
        screens: [],
      },
    ],
    screens: [
      {
        id: "SCR-DASHBOARD",
        title: "Billing Dashboard",
        client: "CLT-WEB",
        route: "/dashboard",
        path: "eidos/design/clients/screens/dashboard.adoc",
      },
    ],
    ui_components: [],
    flows: [
      {
        id: "FLOW-SYNC",
        title: "Cross-Client Sync",
        flow_type: "cross_client",
        clients: ["CLT-WEB", "CLT-CLI"],
        steps: [
          { step: 1, client: "CLT-WEB", action: "Trigger sync" },
          { step: 2, client: "CLT-CLI", action: "Confirm sync" },
        ],
      },
    ],
    diagrams: {
      c4_context: "graph TD\n  SYS[Acme Platform]\n  PER_DEV[Acme Platform Engineer] ==> SYS",
      c4_containers: L2_MERMAID_SOURCE,
      c4_components: {
        "CNT-BILLING": L3_MERMAID_SOURCE,
        "CNT-CORE": 'graph TD\n  mod_CNT_CORE_main["Core Ledger"]',
      },
    },
    edges: [
      { source: "CNT-BILLING", target: "CNT-CORE", type: "depends_on" },
      { source: "CMP-LEDGER", target: "CNT-CORE", type: "depends_on" },
      { source: "CMP-ROUTER", target: "CMP-LEDGER", type: "consumes_api" },
    ],
  } as unknown as PortalData;
}

describe("v0.42 Portal Frontend Regression Suite (Bugs 1 - 8)", () => {
  test("Bug 1: extractMermaidNodeCoreId, resolveC4DiagramNode, and resolveSvgNodeId handle Mermaid v12 <uniqueId>-flowchart-* IDs", () => {
    const data = buildV42PortalData();

    expect(extractMermaidNodeCoreId("eidos-mermaid-c4-1-flowchart-peer_CNT_CORE-2")).toBe(
      "peer_CNT_CORE"
    );
    expect(extractMermaidNodeCoreId("eidos-mermaid-c4-12-flowchart-ctr_CTR_ORDERS_API-5")).toBe(
      "ctr_CTR_ORDERS_API"
    );
    expect(extractMermaidNodeCoreId("eidos-mermaid-c4-1-flowchart-PER_DEV-0")).toBe("PER_DEV");
    expect(extractMermaidNodeCoreId("flowchart-PER_DEV-0")).toBe("PER_DEV");

    // Level 3: peer container, contract, and subcomponent resolve from real Mermaid v12 IDs
    const peerMatch = resolveC4DiagramNode(
      { nodeId: "eidos-mermaid-c4-1-flowchart-peer_CNT_CORE-2", text: "Core Ledger\nRelated Container" },
      data,
      { level: 3, selectedContainerId: "CNT-BILLING" }
    );
    expect(peerMatch?.kind).toBe("container");
    expect(peerMatch?.entityId).toBe("CNT-CORE");
    expect(peerMatch?.kind === "container" && peerMatch.isPeer).toBe(true);

    const ctrMatch = resolveC4DiagramNode(
      { nodeId: "eidos-mermaid-c4-1-flowchart-ctr_CTR_ORDERS_API-3", text: "Orders Interface" },
      data,
      { level: 3, selectedContainerId: "CNT-BILLING" }
    );
    expect(ctrMatch?.kind).toBe("contract");
    expect(ctrMatch?.entityId).toBe("CTR-ORDERS-API");

    const subMatch = resolveC4DiagramNode(
      { nodeId: "eidos-mermaid-c4-1-flowchart-mod_CMP_LEDGER-0", text: "Ledger Engine" },
      data,
      { level: 3, selectedContainerId: "CNT-BILLING" }
    );
    expect(subMatch?.kind).toBe("subcomponent");
    expect(subMatch?.entityId).toBe("CMP-LEDGER");

    // Level 1 & Level 2 persona guards still block Persona/External nodes with prefixed Mermaid v12 IDs
    expect(
      resolveC4DiagramNode(
        { nodeId: "eidos-mermaid-c4-1-flowchart-PER_DEV-0", text: "Acme Platform Engineer" },
        data,
        { level: 1 }
      )
    ).toBeNull();
    expect(
      resolveC4DiagramNode(
        {
          nodeId: "eidos-mermaid-c4-1-flowchart-PER_DEV-0",
          text: "Billing Service Operator",
        },
        data,
        { level: 2 }
      )
    ).toBeNull();

    // resolveSvgNodeId works on Mermaid v12 node element with data-id=null
    const wrap = document.createElement("div");
    wrap.innerHTML =
      '<svg><g class="node" id="eidos-mermaid-c4-1-flowchart-peer_CNT_CORE-2"><rect /></g></svg>';
    const g = wrap.querySelector("g.node")!;
    expect(resolveSvgNodeId(g, new Set(["peer_CNT_CORE", "mod_CMP_LEDGER"]))).toBe("peer_CNT_CORE");
    expect(resolveSvgNodeId(g, new Set())).toBe("peer_CNT_CORE");
  });

  test("Bugs 1, 2, 3 (Real Mermaid v12 SVG): connection highlight, blast radius, cluster/edge exclusion, and Level 3 peer/contract click", async () => {
    const restorePolyfills = installMermaidJsdomPolyfills();
    try {
      mermaid.initialize({ startOnLoad: false, layout: "dagre", securityLevel: "strict" });
      const renderedL2 = await mermaid.render("eidos-mermaid-c4-101", L2_MERMAID_SOURCE);
      const renderedL3 = await mermaid.render("eidos-mermaid-c4-102", L3_MERMAID_SOURCE);

      // 1. Direct c4Highlight verification on real Mermaid v12 L2 SVG
      const l2Wrap = document.createElement("div");
      l2Wrap.innerHTML = renderedL2.svg;
      const l2Svg = l2Wrap.querySelector("svg")!;
      const parsedL2 = parseMermaidEdges(L2_MERMAID_SOURCE);

      // Verify real Mermaid v12 actually produces nested <span class="edgeLabel"> and child <g class="label" data-id>
      expect(l2Svg.querySelectorAll("span.edgeLabel").length).toBeGreaterThanOrEqual(2);
      expect(l2Svg.querySelectorAll(".edgeLabels > g.edgeLabel g.label[data-id]").length).toBe(2);

      // Connection highlight on CNT_CORE: PER_DEV->CNT_BILLING is dimmed; CNT_BILLING->CNT_CORE is incoming
      const hl = applyC4ConnectionHighlight(l2Svg, {
        selectedNodeId: "CNT_CORE",
        direction: "all",
        parsedEdges: parsedL2.edges,
        knownNodeIds: parsedL2.nodeIds,
      });
      expect(hl.incomingCount).toBe(1);
      expect(hl.outgoingCount).toBe(0);

      // Nested <span class="edgeLabel"> must NEVER be tagged with data-c4-edge-state
      l2Svg.querySelectorAll("span.edgeLabel").forEach((span) => {
        expect(span.getAttribute("data-c4-edge-state")).toBeNull();
        expect(span.classList.contains("c4-edge-label-dimmed")).toBe(false);
        expect(span.classList.contains("c4-edge-label-connected")).toBe(false);
      });

      // Top-level <g class="edgeLabel"> elements get exact state via child g.label[data-id]
      const gEdgeLabels = Array.from(l2Svg.querySelectorAll(".edgeLabels > g.edgeLabel"));
      expect(gEdgeLabels).toHaveLength(2);
      const labelStateById = new Map(
        gEdgeLabels.map((el) => [
          el.querySelector("g.label[data-id]")?.getAttribute("data-id") || "",
          el.getAttribute("data-c4-edge-state"),
        ])
      );
      expect(labelStateById.get("L_PER_DEV_CNT_BILLING_0")).toBe("dimmed");
      expect(labelStateById.get("L_CNT_BILLING_CNT_CORE_0")).toBe("incoming");

      // Reorder edgeLabels in DOM to verify applyC4BlastRadiusEdges resolves by child g.label[data-id] (not just index!)
      const edgeLabelsGroup = l2Svg.querySelector(".edgeLabels")!;
      edgeLabelsGroup.appendChild(gEdgeLabels[0]); // reverse order
      applyC4BlastRadiusEdges(l2Svg, {
        impactedNodeIds: new Set(["CNT_BILLING", "CNT_CORE"]),
        parsedEdges: parsedL2.edges,
        knownNodeIds: parsedL2.nodeIds,
      });
      const blastLabelStateById = new Map(
        Array.from(l2Svg.querySelectorAll(".edgeLabels > g.edgeLabel")).map((el) => [
          el.querySelector("g.label[data-id]")?.getAttribute("data-id") || "",
          el.getAttribute("data-c4-edge-state"),
        ])
      );
      expect(blastLabelStateById.get("L_CNT_BILLING_CNT_CORE_0")).toBe("outgoing");
      expect(blastLabelStateById.get("L_PER_DEV_CNT_BILLING_0")).toBe("dimmed");

      // 2. Full ArchitectureView mount using the REAL Mermaid v12 SVGs
      customRenderMermaidSvg = async (_id, rawCode) => {
        if (rawCode.includes("mod_CMP_LEDGER")) return { svg: renderedL3.svg };
        if (rawCode.includes("CNT_BILLING")) return { svg: renderedL2.svg };
        return { svg: renderedL2.svg };
      };

      const data = buildV42PortalData();
      await mountElement(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(ArchitectureView, { data })
        )
      );
      await React.act(async () => {
        await new Promise((r) => setTimeout(r, 30));
      });

      // Switch to Level 2 Containers
      await React.act(async () => {
        document.getElementById("btnC4Level2")!.click();
      });
      await React.act(async () => {
        await new Promise((r) => setTimeout(r, 40));
      });

      const activeDiag = document.getElementById("c4ActiveDiagram")!;
      // Bug 2: clusters and edge paths must NOT be decorated as clickable C4 entities
      const l2Clusters = Array.from(activeDiag.querySelectorAll("g.cluster"));
      expect(l2Clusters.length).toBeGreaterThanOrEqual(1);
      l2Clusters.forEach((cluster) => {
        expect(cluster.getAttribute("data-c4-entity")).toBeNull();
        expect(cluster.classList.contains("cursor-pointer")).toBe(false);
      });
      const l2EdgePaths = Array.from(activeDiag.querySelectorAll("path.flowchart-link"));
      expect(l2EdgePaths.length).toBe(2);
      l2EdgePaths.forEach((edgePath) => {
        expect(edgePath.getAttribute("data-c4-entity")).toBeNull();
        expect(edgePath.classList.contains("cursor-pointer")).toBe(false);
      });

      // Clicking a cluster or edge path must NOT drill down to Level 3
      await React.act(async () => {
        l2Clusters[0].dispatchEvent(new MouseEvent("click", { bubbles: true }));
        l2EdgePaths[0].dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(document.getElementById("c4ContainerSelect")).toBeNull();

      // Trigger Blast Radius on CNT-BILLING at Level 2
      const blastSelect = Array.from(document.querySelectorAll("select")).find((sel) =>
        Array.from(sel.options).some((opt) => opt.value === "CMP-LEDGER")
      ) as HTMLSelectElement | undefined;
      expect(blastSelect).toBeDefined();
      await React.act(async () => {
        const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
        setter?.call(blastSelect!, "CNT-BILLING");
        blastSelect!.dispatchEvent(new Event("change", { bubbles: true }));
      });

      // Bug 2: Blast Radius must NEVER set blast-radius-dimmed, data-blast-hop, or inline opacity/filter on clusters or edge paths
      activeDiag.querySelectorAll<SVGElement>("g.cluster, path.flowchart-link").forEach((el) => {
        expect(el.classList.contains("blast-radius-dimmed")).toBe(false);
        expect(el.getAttribute("data-blast-hop")).toBeNull();
        expect(el.style.opacity).toBe("");
        expect(el.style.filter).toBe("");
      });

      // Real nodes DO receive accurate Blast Radius hops
      const billingNode = activeDiag.querySelector('[id*="flowchart-CNT_BILLING-"]')!;
      const coreNode = activeDiag.querySelector('[id*="flowchart-CNT_CORE-"]')!;
      const perNode = activeDiag.querySelector('[id*="flowchart-PER_DEV-"]')!;
      expect(billingNode.getAttribute("data-blast-hop")).toBe("target");
      expect(coreNode.getAttribute("data-blast-hop")).toBe("1-hop");
      expect(perNode.getAttribute("data-blast-hop")).toBe("dimmed");

      // Switch to Level 3 (Components inside CNT-BILLING)
      await React.act(async () => {
        document.getElementById("btnC4Level3")!.click();
      });
      await React.act(async () => {
        await new Promise((r) => setTimeout(r, 40));
      });

      // Bug 2 at Level 3: clicking subgraph_CNT_BILLING cluster must NOT open inspector
      const l3Cluster = activeDiag.querySelector("g.cluster")!;
      expect(l3Cluster).not.toBeNull();
      expect(l3Cluster.getAttribute("data-c4-entity")).toBeNull();
      await React.act(async () => {
        l3Cluster.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(document.getElementById("c4InspectorDrawer")).toBeNull();

      // Bug 1 at Level 3: Blast Radius targeting CMP-LEDGER highlights mod_CMP_LEDGER + peer_CNT_CORE without touching cluster/edges
      const l3BlastSelect = Array.from(document.querySelectorAll("select")).find((sel) =>
        Array.from(sel.options).some((opt) => opt.value === "CMP-LEDGER")
      ) as HTMLSelectElement | undefined;
      expect(l3BlastSelect).toBeDefined();
      await React.act(async () => {
        const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
        setter?.call(l3BlastSelect!, "CMP-LEDGER");
        l3BlastSelect!.dispatchEvent(new Event("change", { bubbles: true }));
      });
      const l3LedgerNode = activeDiag.querySelector('[id*="flowchart-mod_CMP_LEDGER-"]')!;
      const l3PeerBlastNode = activeDiag.querySelector('[id*="flowchart-peer_CNT_CORE-"]')!;
      const l3RouterNode = activeDiag.querySelector('[id*="flowchart-mod_CMP_ROUTER-"]')!;
      expect(l3LedgerNode.getAttribute("data-blast-hop")).toBe("target");
      expect(l3PeerBlastNode.getAttribute("data-blast-hop")).toBe("1-hop");
      expect(l3RouterNode.getAttribute("data-blast-hop")).toBe("1-hop");
      activeDiag.querySelectorAll<SVGElement>("g.cluster, path.flowchart-link").forEach((el) => {
        expect(el.classList.contains("blast-radius-dimmed")).toBe(false);
        expect(el.getAttribute("data-blast-hop")).toBeNull();
        expect(el.style.opacity).toBe("");
        expect(el.style.filter).toBe("");
      });
      // Clear Blast Radius before click assertions
      await React.act(async () => {
        const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
        setter?.call(l3BlastSelect!, "");
        l3BlastSelect!.dispatchEvent(new Event("change", { bubbles: true }));
      });

      // Bug 1 at Level 3: clicking real Mermaid v12 contract node opens Contract inspector
      const ctrNode = activeDiag.querySelector('[id*="flowchart-ctr_CTR_ORDERS_API-"]')!;
      expect(ctrNode).not.toBeNull();
      expect(ctrNode.getAttribute("data-c4-entity")).toBe("CTR-ORDERS-API");
      await React.act(async () => {
        ctrNode.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(document.body.textContent).toContain("Orders Interface");
      expect(document.body.textContent).toContain("POST /v1/orders");

      // Bug 1 at Level 3: clicking real Mermaid v12 peer container node drills down to CNT-CORE
      const peerNode = activeDiag.querySelector('[id*="flowchart-peer_CNT_CORE-"]')!;
      expect(peerNode).not.toBeNull();
      expect(peerNode.getAttribute("data-c4-entity")).toBe("CNT-CORE");
      await React.act(async () => {
        peerNode.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      const containerSelect = document.getElementById("c4ContainerSelect") as HTMLSelectElement;
      expect(containerSelect.value).toBe("CNT-CORE");
    } finally {
      restorePolyfills();
    }
  });

  test("Bugs 4 & 5 (e2e Mermaid v12): escaped C4 contract edges and sanitized sequenceDiagram aliases parse and render without HTML injection", async () => {
    const restorePolyfills = installMermaidJsdomPolyfills();
    try {
      const pyScript = [
        "import json",
        "from eidos.portal.mermaid import _generate_c4_containers_mermaid, _humanize_explicit_mermaid_block",
        "c4 = _generate_c4_containers_mermaid(",
        "  [",
        "    {'id': 'CNT-WEB', 'title': 'Web', 'container_type': 'web_app', 'dependencies': {'internal_containers': ['CNT-API']}, 'contracts': {'provides': [], 'consumes': ['CTR-ORD']}},",
        "    {'id': 'CNT-API', 'title': 'API', 'container_type': 'service', 'dependencies': {'internal_containers': []}, 'contracts': {'provides': ['CTR-ORD'], 'consumes': []}},",
        "  ],",
        "  contracts=[{'id': 'CTR-ORD', 'title': 'Orders <img src=x onerror=alert(1)> <a href=\"https://evil.test\">x</a> <v2>', 'protocol': 'other', 'custom_protocol': 'gRPC <v2>'}],",
        ")",
        "seq = _humanize_explicit_mermaid_block(",
        "  'sequenceDiagram\\n  participant CLT_WEB as CLT-WEB\\n  actor PER_DEV as PER-DEV\\n  PER_DEV->>CLT_WEB: Ping',",
        "  {'CLT-WEB': 'Ops; Admin #1 <v2> \"Portal\"\\nLine2', 'PER-DEV': 'Lead; Dev <Team>'},",
        ")",
        "print(json.dumps({'c4': c4, 'seq': seq}))",
      ].join("\n");

      const { c4, seq } = JSON.parse(runEidosPython(pyScript)) as { c4: string; seq: string };
      mermaid.initialize({ startOnLoad: false, layout: "dagre", securityLevel: "strict" });

      await expect(mermaid.parse(c4)).resolves.toBeTruthy();
      await expect(mermaid.parse(seq)).resolves.toBeTruthy();

      const { svg: c4Svg } = await mermaid.render("eidos-mermaid-v42-b4", c4);
      const w1 = document.createElement("div");
      w1.innerHTML = c4Svg;
      expect(w1.querySelectorAll("img")).toHaveLength(0);
      expect(w1.querySelectorAll("a")).toHaveLength(0);
      const contractEdgeLabel =
        w1.querySelector('g.edgeLabel:has(g.label[data-id="L_CNT_WEB_CNT_API_0"])') ||
        Array.from(w1.querySelectorAll("g.edgeLabel")).find((el) =>
          (el.textContent || "").includes("Orders")
        );
      expect(contractEdgeLabel).toBeDefined();
      const labelText = contractEdgeLabel?.textContent || "";
      expect(labelText).toContain("<v2>");
      expect(labelText).toContain("<img src=x onerror=alert(1)>");
      expect(labelText).toContain('<a href=\'https://evil.test\'>x</a>');
      expect(labelText).not.toContain("&&x27;");

      const { svg: seqSvg } = await mermaid.render("eidos-mermaid-v42-b5", seq);
      const w2 = document.createElement("div");
      w2.innerHTML = seqSvg;
      const allSeqText = Array.from(w2.querySelectorAll("text"))
        .map((t) => t.textContent || "")
        .join(" | ");
      expect(allSeqText).toContain('Ops; Admin #1 <v2> "Portal" Line2');
      expect(allSeqText).toContain("Lead; Dev <Team>");
    } finally {
      restorePolyfills();
    }
  });

  test("Bug 6: resolveEntityTitle, buildEntityLabelIndex, and AsciiDocRenderer handle .html xrefs, #fragments, and colliding basenames", async () => {
    const data = buildV42PortalData();
    const index = buildEntityLabelIndex(data);

    // Colliding basenames (`domain.adoc`, `portal.adoc`, `system.adoc`) must NOT overwrite each other
    expect(index.has("domain.adoc")).toBe(false);
    expect(index.has("domain")).toBe(false);
    expect(index.has("portal.adoc")).toBe(false);
    expect(index.has("system.adoc")).toBe(false);

    // Longest path suffix disambiguates colliding basenames and normalizes .html + strips #fragment
    expect(resolveEntityTitle("domains/billing/domain.html#vision", index)).toBe("Billing Operations");
    expect(resolveEntityTitle("../../domains/identity/domain.html", index)).toBe("Identity Access");
    expect(resolveEntityTitle("../containers/portal.html#boundary", index)).toBe("Web Portal Container");
    expect(resolveEntityTitle("../clients/portal.adoc", index)).toBe("Web Portal Client");
    expect(resolveEntityTitle("../design/systems/acme/system.html#tokens", index)).toBe(
      "Acme Design System"
    );
    expect(resolveEntityTitle("eidos/system.html", index)).toBe("Acme Platform");

    // Ambiguous bare relative path falls back to clean stem instead of returning the wrong entity's title
    expect(resolveEntityTitle("../domain.html", index)).toBe("Domain");
    expect(resolveEntityTitle("../domain.html", index)).not.toBe("Identity Access");

    // Unindexed .html#fragment path strips both #fragment and .html cleanly
    expect(resolveEntityTitle("domains/billing/missing-spec.html#sec", index)).toBe("Missing Spec");

    // AsciiDocRenderer replaces auto-generated .html xref text (with and without #fragment) while preserving custom labels
    const container = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(AsciiDocRenderer, {
          content: [
            "== Cross References",
            "",
            "Auto fragment: xref:domains/billing/domain.adoc#vision[].",
            "Auto plain: xref:../containers/portal.adoc[].",
            "Custom text: xref:domains/identity/domain.adoc#overview[Custom Identity Link].",
          ].join("\n"),
        })
      )
    );
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 60));
    });

    const links = Array.from(container.querySelectorAll<HTMLAnchorElement>("a[data-spec-ref]"));
    expect(links).toHaveLength(3);
    expect(links[0].textContent).toBe("Billing Operations");
    expect(links[1].textContent).toBe("Web Portal Container");
    expect(links[2].textContent).toBe("Custom Identity Link");
    expect(container.textContent).not.toContain(".html");
  });

  test("Bug 8a: DesignView filters client screens to activeClient.id when activeClient.screens is empty", async () => {
    const data = buildV42PortalData();
    const container = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(DesignView, { data })
      )
    );

    const clientSelect = container.querySelector("#designClientSelect") as HTMLSelectElement;
    expect(clientSelect).not.toBeNull();

    // Initially CLT-WEB is selected: screens: [] filters to SCR-DASHBOARD (client === "CLT-WEB")
    const details = () => container.querySelector("#activeClientDetails")!.textContent || "";
    expect(details()).toContain("Supported Screens (1)");
    expect(details()).toContain("Billing Dashboard");

    // Switch to CLT-CLI (screens: [], no screens have client === "CLT-CLI") -> MUST show (0), never CLT-WEB's screens
    await React.act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
      setter?.call(clientSelect, "CLT-CLI");
      clientSelect.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(details()).toContain("Supported Screens (0)");
    expect(details()).not.toContain("Billing Dashboard");
  });

  test("Bug 8b: DeltasView renders impacted_design_systems, impacted_screens, and impacted_personas as clickable pills", async () => {
    const data = buildV42PortalData();
    const navEvents: SpecNavDetail[] = [];
    const onNav = (ev: Event) => navEvents.push((ev as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNav);

    try {
      await mountElement(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(DeltasView, {
            data,
            initialDeltaId: "DLT-2026-001",
            initialDeltaNonce: 1,
          })
        )
      );

      // Expand the "Affected Areas & Blast Radius" disclosure
      const detailsEls = Array.from(document.querySelectorAll("details"));
      const blastDetails = detailsEls.find((d) =>
        d.textContent?.includes("Affected Areas & Blast Radius")
      );
      expect(blastDetails).toBeDefined();
      blastDetails!.open = true;

      const text = blastDetails!.textContent || "";
      expect(text).toContain("Design Systems:");
      expect(text).toContain("Acme Design System");
      expect(text).toContain("Screens:");
      expect(text).toContain("Billing Dashboard");
      expect(text).toContain("Personas:");
      expect(text).toContain("Platform Admin");

      // Click each pill and verify navigation targets
      const findBtn = (label: string) =>
        Array.from(blastDetails!.querySelectorAll("button")).find(
          (b) => b.textContent?.trim() === label
        );

      const dsBtn = findBtn("Acme Design System");
      expect(dsBtn).toBeDefined();
      await React.act(async () => {
        dsBtn!.click();
      });
      expect(navEvents).toContainEqual({ target: "DS-ACME" });

      // Re-open delta to click screen and persona pills
      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(DeltasView, {
              data,
              initialDeltaId: "DLT-2026-001",
              initialDeltaNonce: 2,
            })
          )
        );
      });
      const blastDetails2 = Array.from(document.querySelectorAll("details")).find((d) =>
        d.textContent?.includes("Affected Areas & Blast Radius")
      )!;
      const scrBtn = Array.from(blastDetails2.querySelectorAll("button")).find(
        (b) => b.textContent?.trim() === "Billing Dashboard"
      );
      expect(scrBtn).toBeDefined();
      await React.act(async () => {
        scrBtn!.click();
      });
      expect(navEvents).toContainEqual({ target: "SCR-DASHBOARD" });

      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(DeltasView, {
              data,
              initialDeltaId: "DLT-2026-001",
              initialDeltaNonce: 3,
            })
          )
        );
      });
      const blastDetails3 = Array.from(document.querySelectorAll("details")).find((d) =>
        d.textContent?.includes("Affected Areas & Blast Radius")
      )!;
      const perBtn = Array.from(blastDetails3.querySelectorAll("button")).find(
        (b) => b.textContent?.trim() === "Platform Admin"
      );
      expect(perBtn).toBeDefined();
      await React.act(async () => {
        perBtn!.click();
      });
      expect(navEvents).toContainEqual({ target: "PER-ADMIN" });
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNav);
    }
  });

  test("Bug 8d: CatalogView resolves relative .adoc refs for domains/screens/flows and deduplicates cross-client branch counts", async () => {
    const data = buildV42PortalData();

    // Unit verification of findMatchingSpecs boundary safety
    const domains = data.specs.filter((s) => s.type === "product/domain");
    expect(
      findMatchingSpecs("../domain.adoc", domains, "eidos/domains/billing/capabilities/invoice.adoc").map(
        (m) => m.id
      )
    ).toEqual(["DOM-BILLING"]);
    expect(
      findMatchingSpecs(
        "domains/billing/domain.adoc",
        domains,
        "eidos/domains/billing/capabilities/tax.adoc"
      ).map((m) => m.id)
    ).toEqual(["DOM-BILLING"]);

    const screens = data.specs.filter((s) => s.type === "design/screen");
    // `home.adoc` MUST NOT match `welcome-home.adoc` (segment boundary required)
    expect(
      findMatchingSpecs("home.adoc", screens, "eidos/design/clients/portal.adoc").map((m) => m.id)
    ).toEqual([]);
    expect(
      findMatchingSpecs("./screens/dashboard.adoc", screens, "eidos/design/clients/portal.adoc").map(
        (m) => m.id
      )
    ).toEqual(["SCR-DASHBOARD"]);

    // Mount CatalogView and verify Domains grouping & deduplicated Design branch count
    const container = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(CatalogView, { data })
      )
    );

    const aside = container.querySelector("aside")!;
    const asideText = aside.textContent || "";
    // Both CAP-INVOICE (../domain.adoc) and CAP-TAX (domains/billing/domain.adoc) group under Billing Operations, NOT Other Capabilities
    expect(asideText).toContain("Billing Operations");
    expect(asideText).toContain("Invoice Generation");
    expect(asideText).toContain("Tax Calculation");
    expect(asideText).not.toContain("Other Capabilities");

    // Design Systems & Experience has 6 unique specs: DS-ACME, CLT-WEB, CLT-CLI, SCR-DASHBOARD, SCR-WELCOME-HOME, FLOW-SYNC.
    // Even though FLOW-SYNC appears under both CLT-WEB and CLT-CLI, the branch count must be 6 (NOT 7!).
    const designBranchBtn = Array.from(aside.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Design Systems & Experience")
    );
    expect(designBranchBtn).toBeDefined();
    expect(designBranchBtn!.textContent).toContain("6");
    expect(designBranchBtn!.textContent).not.toContain("7");
  });

  test("Review Findings 8, 9, 11: explicit relative findMatchingSpecs isolation, '..' stack pop in resolveEntityTitle, and non-greedy flowchart prefix strip", () => {
    const data = buildV42PortalData();

    // Finding 8: explicit relative multi-segment refs MUST NOT cross-attach unrelated client specs
    const clientScreens = [
      { id: "SCR-MOBILE-SETTINGS", path: "eidos/design/clients/mobile/screens/settings.adoc" },
    ];
    expect(
      findMatchingSpecs(
        "./screens/settings.adoc",
        clientScreens,
        "eidos/design/clients/web/client.adoc"
      )
    ).toEqual([]);

    const bothScreens = [
      { id: "SCR-WEB-SETTINGS", path: "eidos/design/clients/web/screens/settings.adoc" },
      { id: "SCR-MOBILE-SETTINGS", path: "eidos/design/clients/mobile/screens/settings.adoc" },
    ];
    expect(
      findMatchingSpecs(
        "./screens/settings.adoc",
        bothScreens,
        "eidos/design/clients/web/client.adoc"
      ).map((m) => m.id)
    ).toEqual(["SCR-WEB-SETTINGS"]);

    const otherFlows = [{ id: "FLOW-OTHER", path: "eidos/design/other/flows/checkout.adoc" }];
    expect(
      findMatchingSpecs(
        "../flows/checkout.adoc",
        otherFlows,
        "eidos/design/clients/web/client.adoc"
      )
    ).toEqual([]);

    // Finding 9: cleanSpecPathSegments pops previous segment on '..' instead of dropping '..'
    const index = buildEntityLabelIndex(data);
    expect(resolveEntityTitle("eidos/domains/billing/capabilities/../domain.adoc", index)).toBe(
      "Billing Operations"
    );
    expect(resolveEntityTitle("domains/identity/../billing/domain.html#vision", index)).toBe(
      "Billing Operations"
    );
    expect(resolveEntityTitle("../../domains/identity/domain.html", index)).toBe("Identity Access");

    // Finding 11: non-greedy flowchart prefix strip preserves custom node IDs containing '-flowchart-'
    expect(extractMermaidNodeCoreId("eidos-mermaid-c4-1-flowchart-my-flowchart-node-0")).toBe(
      "my-flowchart-node"
    );
    expect(extractMermaidNodeCoreId("flowchart-my-flowchart-node-0")).toBe("my-flowchart-node");

    const wrap = document.createElement("div");
    wrap.innerHTML = [
      '<svg>',
      '<g class="node" id="eidos-mermaid-c4-1-flowchart-my-flowchart-node-0"><rect /></g>',
      '<g class="node" id="flowchart-my-flowchart-node-0"><rect /></g>',
      '<g class="node" id="my-flowchart-node"><rect /></g>',
      "</svg>",
    ].join("");
    const nodes = Array.from(wrap.querySelectorAll("g.node"));
    const known = new Set(["my-flowchart-node"]);
    expect(resolveSvgNodeId(nodes[0], known)).toBe("my-flowchart-node");
    expect(resolveSvgNodeId(nodes[0], new Set())).toBe("my-flowchart-node");
    expect(resolveSvgNodeId(nodes[1], known)).toBe("my-flowchart-node");
    expect(resolveSvgNodeId(nodes[1], new Set())).toBe("my-flowchart-node");
    expect(resolveSvgNodeId(nodes[2], known)).toBe("my-flowchart-node");
  });
});
