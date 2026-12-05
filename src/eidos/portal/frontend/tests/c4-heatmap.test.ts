// @vitest-environment jsdom
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";
import { ArchitectureView } from "@/components/views/ArchitectureView";
import { HomeView } from "@/components/views/HomeView";
import {
  aggregateContainerRiskScores,
  applyC4ConnectionHighlight,
  applyC4HeatmapOverlay,
  clearC4HeatmapOverlay,
  parseMermaidEdges,
  restoreC4SvgStyles,
} from "@/lib/c4Highlight";
import { EntityLabelProvider } from "@/lib/presentation";
import type { PortalData } from "@/types";

const LEVEL2_MERMAID = `graph TD
  CNT_BILLING_SVC["Billing Service"] --> CNT_LEDGER_DB["Ledger Store"]
  CNT_IDENTITY_SVC["Identity Service"] --> CNT_LEDGER_DB`;

const LEVEL3_MERMAID = `graph TD
  mod_CMP_INVOICE_ENGINE["Invoice Engine"] --> mod_CMP_TAX_CALC["Tax Calculator"]
  mod_CMP_INVOICE_ENGINE --> peer_CNT_LEDGER_DB["Ledger Store"]`;

vi.mock("@/lib/mermaid", () => ({
  getConfiguredMermaid: async () => ({
    render: async () => ({ svg: "<svg></svg>" }),
  }),
  renderMermaidSvg: async (_id: string, rawCode: string) => {
    if (rawCode.includes("mod_CMP_INVOICE_ENGINE")) {
      return {
        svg: `<svg viewBox="0 0 600 300">
          <g class="node" id="flowchart-mod_CMP_INVOICE_ENGINE-1" data-id="mod_CMP_INVOICE_ENGINE"><rect width="120" height="40"/></g>
          <g class="node" id="flowchart-mod_CMP_TAX_CALC-2" data-id="mod_CMP_TAX_CALC"><rect width="120" height="40"/></g>
          <g class="node" id="flowchart-peer_CNT_LEDGER_DB-3" data-id="peer_CNT_LEDGER_DB"><rect width="120" height="40"/></g>
        </svg>`,
      };
    }
    if (rawCode.includes("CNT_BILLING_SVC")) {
      return {
        svg: `<svg viewBox="0 0 600 300">
          <g class="node" id="flowchart-CNT_BILLING_SVC-1" data-id="CNT_BILLING_SVC"><rect width="120" height="40"/></g>
          <g class="node" id="flowchart-CNT_IDENTITY_SVC-2" data-id="CNT_IDENTITY_SVC"><rect width="120" height="40"/></g>
          <g class="node" id="flowchart-CNT_LEDGER_DB-3" data-id="CNT_LEDGER_DB"><rect width="120" height="40"/></g>
          <path class="flowchart-link" data-edge="true" data-id="L_CNT_BILLING_SVC_CNT_LEDGER_DB_0" d="M0,0 L10,10"/>
          <path class="flowchart-link" data-edge="true" data-id="L_CNT_IDENTITY_SVC_CNT_LEDGER_DB_1" d="M0,0 L10,10"/>
        </svg>`,
      };
    }
    return {
      svg: `<svg viewBox="0 0 400 200"><g class="node" id="flowchart-SYS_ACME-0" data-id="SYS_ACME"><rect width="100" height="40"/></g></svg>`,
    };
  },
  sanitizeMermaidCode: (src: string) => src,
}));

const RAW_ENTITY_ID_RE =
  /\b(?:SYS|DOM|CAP|POL|PER|INV|DEC|CNT|CMP|CTR|DS|CLT|SCR|UIC|FLOW|DLT|EXP)-[A-Z0-9_-]+\b/i;

function buildHeatmapPortalFixture(): PortalData {
  return {
    overview: {
      system_id: "SYS-ACME",
      system_title: "Acme Finance Platform",
      total_specs: 6,
      valid_specs: 6,
      is_clean: true,
      domains_count: 1,
      capabilities_count: 1,
      policies_count: 0,
      personas_count: 0,
      components_count: 3,
      contracts_count: 0,
      deltas_count: 0,
      invariants_count: 0,
      decisions_count: 0,
    },
    validation: {
      is_clean: true,
      total_docs: 6,
      valid_docs: 6,
      schema_errors: {},
      broken_references: [],
      warnings: [],
      warning_count: 0,
    },
    governance_health: {
      source_ownership: {
        total_code_files: 12,
        owned_code_files: 12,
        coverage_pct: 100,
        unowned_files: [],
      },
      public_surface: {
        total_components: 3,
        documented_components: 3,
        total_containers: 3,
        documented_containers: 3,
        total_entities: 6,
        documented_entities: 6,
        coverage_pct: 100,
      },
      contracts: { total_active: 0, verified_with_spec_file: 0, coverage_pct: 100 },
      capabilities: {
        total_active: 1,
        with_bound_invariants: 1,
        total_invariants: 2,
        bound_invariants: 2,
        coverage_pct: 100,
      },
      validation: { is_clean: true, error_count: 0, warning_count: 0 },
      ratchet_debt: { entry_count: 0, total_max_imports: 0 },
      hotspots: [
        {
          entity_id: "CMP-INVOICE-ENGINE",
          title: "Invoice Engine",
          container_id: "CNT-BILLING-SVC",
          container_title: "Billing Service",
          risk_score: 78.5,
          risk_level: "high",
          commit_count: 24,
          weighted_commits: 18.2,
          incoming_fan_in: 6,
          incoming_ref_count: 19,
          invariant_count: 0,
          ratchet_debt_count: 1,
          file_count: 3,
        },
        {
          entity_id: "CMP-TAX-CALC",
          title: "Tax Calculator",
          container_id: "CNT-BILLING-SVC",
          container_title: "Billing Service",
          risk_score: 22.0,
          risk_level: "low",
          commit_count: 3,
          weighted_commits: 2.0,
          incoming_fan_in: 1,
          incoming_ref_count: 2,
          invariant_count: 2,
          ratchet_debt_count: 0,
          file_count: 1,
        },
        {
          entity_id: "CMP-TOKEN-SIGNER",
          title: "Token Signer",
          container_id: "CNT-IDENTITY-SVC",
          container_title: "Identity Service",
          risk_score: 48.0,
          risk_level: "medium",
          commit_count: 9,
          weighted_commits: 6.4,
          incoming_fan_in: 3,
          incoming_ref_count: 5,
          invariant_count: 1,
          ratchet_debt_count: 0,
          file_count: 2,
        },
      ],
      shadow_boundary_violations: [
        {
          container_a: "CNT-BILLING-SVC",
          container_b: "CNT-IDENTITY-SVC",
          container_a_title: "Billing Service",
          container_b_title: "Identity Service",
          rule_a_to_b: "ARCH-ACME.tier_rules.billing.deny(identity)",
          rule_b_to_a: "ARCH-ACME.tier_rules.identity.deny(billing)",
          support: 5,
          confidence: 0.72,
          lift: 2.8,
          file_pair_count: 2,
          sample_file_pairs: [
            {
              file_a: "src/billing/invoice.py",
              file_b: "src/identity/session.py",
              cochange_count: 5,
              confidence: 0.72,
              lift: 2.8,
            },
          ],
        },
      ],
    },
    edges: [
      { source: "CNT-BILLING-SVC", target: "CNT-LEDGER-DB", type: "depends_on" },
      { source: "CNT-IDENTITY-SVC", target: "CNT-LEDGER-DB", type: "depends_on" },
    ],
    components: [
      {
        id: "CNT-BILLING-SVC",
        title: "Billing Service",
        container_type: "service",
        runtime: "Python",
        source_path: "src/billing",
        domain: "DOM-FINANCE",
        responsibility: "Computes invoices and tax totals.",
        tier: "tier_service",
        tier_name: "Service Layer",
        internal_components: [
          { id: "CMP-INVOICE-ENGINE", title: "Invoice Engine", responsibility: "Generates invoices." },
          { id: "CMP-TAX-CALC", title: "Tax Calculator", responsibility: "Applies tax rules." },
        ],
      },
      {
        id: "CNT-IDENTITY-SVC",
        title: "Identity Service",
        container_type: "service",
        runtime: "Python",
        source_path: "src/identity",
        domain: "DOM-FINANCE",
        responsibility: "Signs session tokens.",
        tier: "tier_service",
        tier_name: "Service Layer",
        internal_components: [
          { id: "CMP-TOKEN-SIGNER", title: "Token Signer", responsibility: "Issues tokens." },
        ],
      },
      {
        id: "CNT-LEDGER-DB",
        title: "Ledger Store",
        container_type: "database",
        runtime: "SQLite",
        source_path: "src/ledger",
        domain: "DOM-FINANCE",
        responsibility: "Stores immutable entries.",
        tier: "tier_persistence",
        tier_name: "Persistence Layer",
        internal_components: [],
      },
    ],
    contracts: [],
    domains: [],
    capabilities: [],
    personas: [],
    policies: [],
    invariants: [],
    deltas: { proposed: [], in_review: [], approved: [], applied: [] },
    design_systems: [],
    ui_components: [],
    clients: [],
    flows: [],
    screens: [],
    explorations: [],
    diagrams: {
      c4_context: `graph TD\nSYS_ACME["Acme Finance Platform"]`,
      c4_containers: LEVEL2_MERMAID,
      c4_components: {
        "CNT-BILLING-SVC": LEVEL3_MERMAID,
      },
    },
    specs: [],
  };
}

let mountedRoot: Root | null = null;
let mountedContainer: HTMLElement | null = null;

afterEach(async () => {
  if (mountedRoot) {
    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
  }
  if (mountedContainer && mountedContainer.parentNode) {
    mountedContainer.parentNode.removeChild(mountedContainer);
  }
  mountedContainer = null;
});

describe("C4 governance risk heatmap overlay", () => {
  test("aggregates max(component.risk_score) onto containers and keeps restoreC4SvgStyles orthogonal", () => {
    const fixture = buildHeatmapPortalFixture();
    const hotspots = fixture.governance_health!.hotspots!;
    const agg = aggregateContainerRiskScores(hotspots);
    expect(agg.get("CNT-BILLING-SVC")).toEqual({ score: 78.5, level: "high" });
    expect(agg.get("CNT-IDENTITY-SVC")).toEqual({ score: 48.0, level: "medium" });

    const wrapper = document.createElement("div");
    wrapper.innerHTML = `<svg>
      <g class="node" id="flowchart-CNT_BILLING_SVC-1" data-id="CNT_BILLING_SVC"><rect /></g>
      <g class="node" id="flowchart-CNT_IDENTITY_SVC-2" data-id="CNT_IDENTITY_SVC"><rect /></g>
      <g class="node" id="flowchart-CNT_LEDGER_DB-3" data-id="CNT_LEDGER_DB"><rect /></g>
      <path class="flowchart-link" data-edge="true" data-id="L_CNT_BILLING_SVC_CNT_LEDGER_DB_0" d="M0,0 L10,10"/>
    </svg>`;
    const svg = wrapper.querySelector("svg")!;
    const parsed = parseMermaidEdges(LEVEL2_MERMAID);

    // Level 1 must clear and return 0
    expect(
      applyC4HeatmapOverlay(svg, { enabled: true, level: 1, hotspots, knownNodeIds: parsed.nodeIds })
    ).toBe(0);

    // Level 2 applies orthogonal classes & attributes without touching data-orig-stroke
    const count = applyC4HeatmapOverlay(svg, {
      enabled: true,
      level: 2,
      hotspots,
      knownNodeIds: parsed.nodeIds,
    });
    expect(count).toBe(2);

    const billingNode = svg.querySelector('[data-id="CNT_BILLING_SVC"]')!;
    const identityNode = svg.querySelector('[data-id="CNT_IDENTITY_SVC"]')!;
    const rect = billingNode.querySelector("rect")!;
    expect(billingNode.classList.contains("c4-heatmap-node")).toBe(true);
    expect(billingNode.getAttribute("data-risk-level")).toBe("high");
    expect(identityNode.getAttribute("data-risk-level")).toBe("medium");
    expect(rect.getAttribute("data-orig-stroke")).toBeNull();

    // Connection highlight + restoreC4SvgStyles must leave heatmap classes/attributes completely intact
    applyC4ConnectionHighlight(svg, {
      selectedNodeId: "CNT_BILLING_SVC",
      direction: "all",
      parsedEdges: parsed.edges,
      knownNodeIds: parsed.nodeIds,
    });
    restoreC4SvgStyles(svg);
    expect(billingNode.classList.contains("c4-heatmap-node")).toBe(true);
    expect(billingNode.getAttribute("data-risk-level")).toBe("high");
    expect(identityNode.classList.contains("c4-heatmap-node")).toBe(true);

    // Explicit clear removes heatmap attributes
    clearC4HeatmapOverlay(svg);
    expect(billingNode.classList.contains("c4-heatmap-node")).toBe(false);
    expect(billingNode.getAttribute("data-risk-level")).toBeNull();
  });

  test("ArchitectureView hides #c4HeatmapToggle at Level 1, shades Level 2/3, and renders human titles only", async () => {
    const data = buildHeatmapPortalFixture();
    // Blank container_a_title to verify EntityLabelProvider labelIndex fallback without raw IDs
    data.governance_health!.shadow_boundary_violations![0].container_a_title = "";
    mountedContainer = document.createElement("div");
    document.body.appendChild(mountedContainer);
    mountedRoot = createRoot(mountedContainer);

    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(ArchitectureView, { data })
        )
      );
    });
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });

    // Level 1: heatmap toggle is hidden
    expect(document.getElementById("c4HeatmapToggle")).toBeNull();

    // Switch to Level 2
    await React.act(async () => {
      document.getElementById("btnC4Level2")!.click();
    });
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });

    const toggle = document.getElementById("c4HeatmapToggle") as HTMLButtonElement;
    expect(toggle).not.toBeNull();
    expect(toggle.getAttribute("aria-pressed")).toBe("false");

    // Shadow boundary panel renders human titles ONLY (no raw IDs or file paths)
    const shadowPanel = document.getElementById("c4ShadowBoundariesPanel")!;
    expect(shadowPanel).not.toBeNull();
    const shadowText = shadowPanel.textContent || "";
    expect(shadowText).toContain("Billing Service");
    expect(shadowText).toContain("Identity Service");
    expect(shadowText).not.toMatch(RAW_ENTITY_ID_RE);
    expect(shadowText).not.toContain("src/billing/invoice.py");

    // Toggle Heatmap ON at Level 2
    await React.act(async () => {
      toggle.click();
    });
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    expect(document.getElementById("c4HeatmapLegend")).not.toBeNull();
    const l2Billing = document.querySelector('#c4ActiveDiagram [data-id="CNT_BILLING_SVC"]')!;
    expect(l2Billing.classList.contains("c4-heatmap-node")).toBe(true);
    expect(l2Billing.getAttribute("data-risk-level")).toBe("high");

    // Switch to Level 3 (Components inside Billing Service)
    await React.act(async () => {
      document.getElementById("btnC4Level3")!.click();
    });
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    const l3Invoice = document.querySelector('#c4ActiveDiagram [data-id="mod_CMP_INVOICE_ENGINE"]')!;
    const l3Tax = document.querySelector('#c4ActiveDiagram [data-id="mod_CMP_TAX_CALC"]')!;
    const l3Peer = document.querySelector('#c4ActiveDiagram [data-id="peer_CNT_LEDGER_DB"]')!;
    expect(l3Invoice.getAttribute("data-risk-level")).toBe("high");
    expect(l3Tax.getAttribute("data-risk-level")).toBe("low");
    expect(l3Peer.getAttribute("data-risk-level")).toBeNull();
  });

  test("HomeView Governance Health card renders hotspot and shadow boundary human titles without raw IDs or paths", async () => {
    const data = buildHeatmapPortalFixture();
    // Exercise empty container_title fallback and singular commit pluralization
    data.governance_health!.hotspots![0].container_title = "";
    data.governance_health!.hotspots![0].commit_count = 1;
    data.governance_health!.hotspots![0].title = "CMP-INVOICE-ENGINE";
    mountedContainer = document.createElement("div");
    document.body.appendChild(mountedContainer);
    mountedRoot = createRoot(mountedContainer);

    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(HomeView, {
            data,
            onNavigateTab: () => {},
            onInspectSpec: () => {},
          })
        )
      );
    });

    const card = document.getElementById("governanceHealthCard")!;
    expect(card).not.toBeNull();
    const text = card.textContent || "";
    expect(text).toContain("Invoice Engine");
    expect(text).toContain("1 commit");
    expect(text).not.toContain("1 commits");
    expect(text).toContain("Billing Service");
    expect(text).toContain("Identity Service");
    expect(text).not.toMatch(RAW_ENTITY_ID_RE);
    expect(text).not.toContain("src/billing/invoice.py");
    expect(text).not.toContain("src/identity/session.py");
  });
});
