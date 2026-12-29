// @vitest-environment jsdom
import * as React from "react";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

vi.mock("@/lib/mermaid", () => ({
  renderMermaidSvg: vi.fn(async () => ({
    svg: '<svg viewBox="0 0 240 120"><g class="node" id="flowchart-CNT_100-0"><text>CNT-100%</text></g></svg>',
  })),
  sanitizeMermaidCode: (src: string) => src,
}));

import { App, projectPortalData } from "@/App";
import {
  applyBlastRadiusSvgHighlight,
  resolveC4DiagramNode,
  sanitizeNodeSlug as resolverSanitizeNodeSlug,
} from "@/components/views/architecture/c4NodeResolver";
import { BusinessView } from "@/components/views/BusinessView";
import { DeltasView } from "@/components/views/DeltasView";
import { HomeView } from "@/components/views/HomeView";
import {
  applyC4ConnectionHighlight,
  applyC4HeatmapOverlay,
  parseMermaidEdges,
  sanitizeNodeSlug as highlightSanitizeNodeSlug,
} from "@/lib/c4Highlight";
import { EntityLabelProvider } from "@/lib/presentation";
import { registerSpecChunks } from "@/lib/specChunks";
import type { PortalData } from "@/types";

import fs from "node:fs";
import path from "node:path";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

interface SharedSlugVector {
  raw_id: string;
  expected_slug: string;
}

const SLUG_VECTORS_PATH = path.resolve(
  process.cwd(),
  "../../../../tests/fixtures/mermaid_node_slug_vectors.json"
);

// Shared C4 node slug parity vectors loaded directly from tests/fixtures/mermaid_node_slug_vectors.json
// (read identically by tests/test_phase2_portal_contract.py and tests/test_phase3_portal_lockdown.py).
const C4_NODE_SLUG_PARITY_VECTORS: ReadonlyArray<readonly [string, string]> = (
  JSON.parse(fs.readFileSync(SLUG_VECTORS_PATH, "utf-8")) as { vectors: SharedSlugVector[] }
).vectors.map((entry) => [entry.raw_id, entry.expected_slug] as const);

function makeSchemaConformingPortalData(overrides?: Partial<PortalData>): PortalData {
  return {
    overview: {
      system_id: "SYS-DEMO",
      system_title: "Demo Commerce Platform",
      total_specs: 6,
      valid_specs: 6,
      is_clean: true,
      domains_count: 1,
      capabilities_count: 1,
      policies_count: 1,
      personas_count: 1,
      components_count: 1,
      contracts_count: 0,
      deltas_count: 1,
      invariants_count: 1,
      design_systems_count: 0,
      ui_components_count: 0,
      screens_count: 0,
      clients_count: 0,
      flows_count: 0,
      explorations_count: 1,
      memories_count: 0,
      active_memories_count: 0,
      decisions_count: 1,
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
        total_code_files: 4,
        owned_code_files: 4,
        coverage_pct: 100,
        unowned_files: [],
      },
      public_surface: {
        total_components: 1,
        documented_components: 1,
        total_containers: 1,
        documented_containers: 1,
        total_entities: 2,
        documented_entities: 2,
        coverage_pct: 100,
      },
      contracts: {
        total_active: 0,
        verified_with_spec_file: 0,
        coverage_pct: 100,
      },
      capabilities: {
        total_active: 1,
        with_bound_invariants: 1,
        total_invariants: 1,
        bound_invariants: 1,
        coverage_pct: 100,
      },
      validation: {
        is_clean: true,
        error_count: 0,
        warning_count: 0,
      },
      ratchet_debt: {
        entry_count: 0,
        total_max_imports: 0,
      },
      hotspots: [],
      shadow_boundary_violations: [],
    },
    edges: [{ source: "CAP-INVOICING", target: "DOM-BILLING", type: "realizes" }],
    components: [
      {
        id: "CNT-CORE",
        title: "Core Billing Service",
        container_type: "service",
        runtime: "Python 3.12",
        source_path: "src/billing/",
        domain: "DOM-BILLING",
        responsibility: "Processes ledger transactions.",
        summary: "Processes ledger transactions.",
        tier: "tier_service",
        tier_name: "Service & Processing Layer",
        internal_components: [],
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: [], consumes: [] },
        invariants: [],
        decisions: [
          {
            id: "DEC-DEMO-LEDGER",
            title: "101",
            decision: "true",
            rationale: "3.14",
          },
        ],
      },
    ],
    contracts: [],
    domains: [
      {
        id: "DOM-BILLING",
        title: "101",
        mission: "Handles invoice settlement and tax ledgers.",
        classification: "true",
        capabilities: ["CAP-INVOICING"],
        boundaries: {
          responsibilities: ["3.14", "Ledger reconciliation"],
          out_of_scope: ["false"],
        },
        path: "eidos/domains/billing.md",
      },
    ],
    capabilities: [
      {
        id: "CAP-INVOICING",
        title: "Automated Invoicing",
        domain: "DOM-BILLING",
        summary: "Generate compliant invoices automatically.",
        status: "active",
        version: "1.0.0",
        business: {
          jtbd: "Emit accurate invoices at billing close.",
          personas: ["PER-OPERATOR"],
          policies: ["POL-AUDIT"],
        },
        technical: {
          containers: ["CNT-CORE"],
          components: [],
          contracts: [],
          invariants: [
            {
              id: "INV-DEMO-AUDIT", // eidos:fixture
              rule: "All ledger postings must be balanced.",
              test_binding: "tests/test_billing.py::test_balanced",
            },
          ],
        },
        invariants: [
          {
            id: "INV-DEMO-AUDIT", // eidos:fixture
            rule: "All ledger postings must be balanced.",
            test_binding: "tests/test_billing.py::test_balanced",
          },
        ],
        path: "eidos/domains/billing/capabilities/invoicing.md",
      },
    ],
    personas: [
      {
        id: "PER-OPERATOR",
        title: "Billing Operator",
        role: "Human Operator",
        role_type: "human_operator",
        archetype: "human_operator",
        goals: ["101", "true", "Reconcile invoices"],
        path: "eidos/personas/operator.md",
      },
    ],
    policies: [
      {
        id: "POL-AUDIT",
        title: "Ledger Audit Policy",
        category: "governance",
        severity: "blocking",
        status: "active",
        invariants: [
          {
            id: "INV-DEMO-AUDIT", // eidos:fixture
            rule: "All ledger postings must be balanced.",
            test_binding: "tests/test_billing.py::test_balanced",
          },
        ],
        decisions: [],
        path: "eidos/policies/audit.md",
      },
    ],
    invariants: [
      {
        id: "INV-DEMO-AUDIT", // eidos:fixture
        title: "Demo Audit",
        rule: "All ledger postings must be balanced.",
        category: "governance",
        severity: "blocking",
        source_type: "policy (POL-AUDIT)",
        source_title: "Ledger Audit Policy",
        test_binding: "tests/test_billing.py::test_balanced",
      },
    ],
    decisions: [
      {
        id: "DEC-DEMO-LEDGER",
        title: "101",
        decision: "true",
        rationale: "3.14",
        source_entity: "CNT-CORE",
        source_id: "CNT-CORE",
        source_type: "container",
      },
    ],
    deltas: {
      proposed: [],
      in_review: [],
      approved: [],
      applied: [
        {
          id: "DLT-2026-001",
          title: "Normalize Billing Ledger",
          status: "applied",
          kind: "enabler",
          motivation: "Keep ledger writes deterministic.",
          is_archived: true,
          path: "eidos/deltas/archive/dlt-2026-001.md",
          mutations: [
            {
              operation: "modify",
              target: "CNT-CORE",
              title: "Core Billing Service",
              details: "Enforced strict decimal ledger rounding.",
            },
          ],
          affects: { containers: ["CNT-CORE"] },
          blast_radius: { impacted_containers: ["CNT-CORE"] },
          vcs: { branch: "feat/ledger-rounding" },
        },
      ],
      rejected: [],
    },
    design_systems: [],
    ui_components: [],
    clients: [],
    flows: [],
    screens: [],
    explorations: [
      {
        id: "EXP-2026-001",
        title: "Batch Settlement Spike",
        status: "adopted",
        is_archived: false,
        hypothesis: "Batching cuts settlement latency.",
        exit_criteria: ["p99 latency under 50ms"],
        findings: "Achieved 18ms p99.",
        recommendation: "Adopt batching in core.",
        resulting_deltas: ["DLT-2026-001"],
        decision: { outcome: "adopted", resulting_deltas: ["DLT-2026-001"] },
        path: "eidos/explorations/exp-2026-001.md",
      },
    ],
    memories: [],
    memory_audit: {
      total: 0,
      active: 0,
      draft: 0,
      promoted: 0,
      archived: 0,
      fresh: 0,
      stale: 0,
      expired: 0,
      unverifiable: 0,
      untargeted: 0,
      stale_memories: [],
      expired_memories: [],
      unverifiable_memories: [],
      untargeted_memories: [],
      duplicate_pairs: [],
      spec_overlaps: [],
    },
    diagrams: {
      c4_context: "graph TD\n  SYS[Demo Commerce Platform]",
      c4_containers: "graph TD\n  CNT_CORE[Core Billing Service]",
      c4_components: { "CNT-CORE": "graph TD\n  mod_CNT_CORE_main[Core Billing Service]" },
    },
    specs: [
      {
        id: "SYS-DEMO",
        title: "Demo Commerce Platform",
        type: "product/system",
        schema: "schemas/v1/product/system.schema.yaml",
        path: "eidos/system.md",
        filename: "system.md",
        frontmatter: { type: "product/system", id: "SYS-DEMO", title: "Demo Commerce Platform" },
        body: "# System: Demo Commerce Platform\n",
        is_valid: true,
        errors: [],
      },
      {
        id: "CNT-CORE",
        title: "Core Billing Service",
        type: "tech/container",
        schema: "schemas/v1/tech/container.schema.yaml",
        path: "eidos/architecture/containers/core.md",
        filename: "core.md",
        frontmatter: { type: "tech/container", id: "CNT-CORE", title: "Core Billing Service" },
        body: "# Container: Core Billing Service\n\n## Architectural Boundary\nProcesses ledger transactions.\n",
        is_valid: true,
        errors: [],
      },
      {
        id: "DOM-BILLING",
        title: "101",
        type: "product/domain",
        schema: "schemas/v1/product/domain.schema.yaml",
        path: "eidos/domains/billing.md",
        filename: "billing.md",
        frontmatter: { type: "product/domain", id: "DOM-BILLING", title: "101" },
        body: "# Domain: 101\n",
        is_valid: true,
        errors: [],
      },
      {
        id: "CAP-INVOICING",
        title: "Automated Invoicing",
        type: "product/capability",
        schema: "schemas/v1/product/capability.schema.yaml",
        path: "eidos/domains/billing/capabilities/invoicing.md",
        filename: "invoicing.md",
        frontmatter: { type: "product/capability", id: "CAP-INVOICING", title: "Automated Invoicing" },
        body: "# Capability: Automated Invoicing\n",
        is_valid: true,
        errors: [],
      },
      {
        id: "PER-OPERATOR",
        title: "Billing Operator",
        type: "product/persona",
        schema: "schemas/v1/product/persona.schema.yaml",
        path: "eidos/personas/operator.md",
        filename: "operator.md",
        frontmatter: { type: "product/persona", id: "PER-OPERATOR", title: "Billing Operator" },
        body: "# Persona: Billing Operator\n",
        is_valid: true,
        errors: [],
      },
      {
        id: "DLT-2026-001",
        title: "Normalize Billing Ledger",
        type: "delta/mutation",
        schema: "schemas/v1/delta/delta.schema.yaml",
        path: "eidos/deltas/archive/dlt-2026-001.md",
        filename: "dlt-2026-001.md",
        frontmatter: {
          type: "delta/mutation",
          id: "DLT-2026-001",
          status: "applied",
          mutations: [
            {
              operation: "modify",
              target: "CNT-CORE",
              title: "Core Billing Service",
              details: "Enforced strict decimal ledger rounding.",
            },
          ],
        },
        body: "# SpecDelta: Normalize Billing Ledger\n\nKeep ledger writes deterministic.\n",
        is_valid: true,
        errors: [],
      },
    ],
    ...overrides,
  };
}

function setInputValue(input: HTMLInputElement, value: string): void {
  const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")?.set;
  nativeSetter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

describe("INV-PORTAL-SCHEMA-CONTRACT: portal-data.v1.schema.yaml frontend contract consumption", () => {
  let container: HTMLDivElement;
  let root: Root | null = null;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    window.history.replaceState(null, "", "#/");
    delete window.__EIDOS_DATA__;
    registerSpecChunks([]);
  });

  afterEach(async () => {
    if (root) {
      await act(async () => {
        root!.unmount();
      });
      root = null;
    }
    container.remove();
    delete window.__EIDOS_DATA__;
    window.history.replaceState(null, "", "#/");
    registerSpecChunks([]);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test("renders chunked bootstrap payload and hydrates full frontmatter.mutations[].details from specs/<id>.json", async () => {
    const base = makeSchemaConformingPortalData();
    const chunkedData: PortalData = {
      ...base,
      deltas: {
        ...base.deltas,
        applied: [
          {
            ...base.deltas.applied[0],
            // Mirrors builder.py compacting historical delta mutations in portal-data-*.js
            mutations: [
              {
                operation: "modify",
                target: "CNT-CORE",
                title: "Core Billing Service",
              },
            ],
          },
        ],
      },
      specs: base.specs.map((spec) => ({
        ...spec,
        body: "",
        body_chunk: `specs/${spec.id}.json`,
        frontmatter:
          spec.id === "DLT-2026-001"
            ? { type: "delta/mutation", id: "DLT-2026-001", status: "applied" }
            : spec.frontmatter,
      })),
    };

    const chunkPayload = {
      id: "DLT-2026-001",
      body: "# SpecDelta: Normalize Billing Ledger\n\nKeep ledger writes deterministic.\n",
      frontmatter: {
        type: "delta/mutation",
        id: "DLT-2026-001",
        status: "applied",
        mutations: [
          {
            operation: "modify",
            target: "CNT-CORE",
            title: "Core Billing Service",
            details: "Chunk-hydrated archived mutation detail restored from lazy chunk.",
          },
        ],
      },
    };

    const fetchMock = vi.fn(async (url: string) => {
      if (String(url).includes("specs/DLT-2026-001.json")) {
        return { ok: true, json: async () => chunkPayload };
      }
      return { ok: false, status: 404, json: async () => null };
    });
    vi.stubGlobal("fetch", fetchMock);

    window.__EIDOS_DATA__ = chunkedData;
    window.history.replaceState(null, "", "#/deltas/DLT-2026-001");

    await act(async () => {
      root!.render(React.createElement(App));
    });
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(container.querySelector('[role="alert"]')).toBeNull();
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("specs/DLT-2026-001.json"))).toBe(true);
    expect(document.body.textContent).toContain(
      "Chunk-hydrated archived mutation detail restored from lazy chunk."
    );
    expect(document.body.textContent).not.toContain("= SpecDelta:");
  });

  test("renders single-file deduplicated payload cleanly across App, BusinessView, and projectPortalData", async () => {
    const singleFileData = makeSchemaConformingPortalData();
    // Single-file data.json omits duplicated body/description on entities when specs[] carries canonical prose
    const projected = projectPortalData(singleFileData);
    expect(projected.components[0].description).toContain("Processes ledger transactions.");
    expect(projected.deltas.applied[0].body).toMatch(/^# SpecDelta:/);
    expect(projected.deltas.applied[0].mutations?.[0].details).toBe(
      "Enforced strict decimal ledger rounding."
    );

    window.__EIDOS_DATA__ = singleFileData;
    await act(async () => {
      root!.render(React.createElement(App));
    });
    expect(container.querySelector('[role="alert"]')).toBeNull();
    expect(container.textContent).toContain("Demo Commerce Platform");

    // BusinessView renders coerced scalar strings ("101", "3.14", "true") and filters without errors
    await act(async () => {
      root!.render(
        React.createElement(
          EntityLabelProvider,
          { data: projected },
          React.createElement(BusinessView, { data: projected })
        )
      );
    });
    const searchInput = container.querySelector<HTMLInputElement>("#businessSearchInput");
    expect(searchInput).toBeTruthy();
    await act(async () => {
      setInputValue(searchInput!, "3.14");
    });
    expect(container.textContent).toContain("101");
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  test("archived vs active delta counts stay consistent between HomeView and DeltasView", async () => {
    const base = makeSchemaConformingPortalData();
    const mixedDeltasData: PortalData = {
      ...base,
      overview: {
        ...base.overview,
        deltas_count: 6,
      },
      deltas: {
        proposed: [
          {
            id: "DLT-2026-010",
            title: "Active Proposed Change",
            status: "proposed",
            kind: "feature",
            motivation: "Ship new endpoint.",
            is_archived: false,
            path: "eidos/deltas/dlt-2026-010.md",
            mutations: [],
          },
          {
            id: "DLT-2026-011",
            title: "Archived Proposed Change",
            status: "proposed",
            kind: "feature",
            motivation: "Superseded draft.",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2026-011.md",
            mutations: [],
          },
        ],
        in_review: [
          {
            id: "DLT-2026-012",
            title: "Active Review Change",
            status: "in_review",
            kind: "enabler",
            motivation: "Refine schema contract.",
            is_archived: false,
            path: "eidos/deltas/dlt-2026-012.md",
            mutations: [],
          },
        ],
        approved: [],
        applied: [
          {
            id: "DLT-2026-013",
            title: "Recent Applied Change",
            status: "applied",
            kind: "bug",
            motivation: "Fix rounding issue.",
            is_archived: false,
            path: "eidos/deltas/dlt-2026-013.md",
            mutations: [],
          },
          {
            id: "DLT-2026-014",
            title: "Archived Applied Change One",
            status: "applied",
            kind: "enabler",
            motivation: "Legacy migration one.",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2026-014.md",
            mutations: [],
          },
          {
            id: "DLT-2026-015",
            title: "Archived Applied Change Two",
            status: "applied",
            kind: "enabler",
            motivation: "Legacy migration two.",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2026-015.md",
            mutations: [],
          },
        ],
        rejected: [],
      },
    };

    // 1. Render HomeView and inspect Active Changes card
    await act(async () => {
      root!.render(
        React.createElement(
          EntityLabelProvider,
          { data: mixedDeltasData },
          React.createElement(HomeView, {
            data: mixedDeltasData,
            onNavigateTab: () => {},
            onInspectSpec: () => {},
          })
        )
      );
    });
    const activeCard = Array.from(container.querySelectorAll('[role="button"]')).find((el) =>
      el.textContent?.includes("Active Changes")
    );
    expect(activeCard).toBeTruthy();
    expect(activeCard!.textContent).toContain("2");
    expect(activeCard!.textContent).toContain("1 Applied • 6 Total");

    // 2. Render DeltasView on the identical payload and verify bucket counts agree 1:1
    await act(async () => {
      root!.render(
        React.createElement(
          EntityLabelProvider,
          { data: mixedDeltasData },
          React.createElement(DeltasView, { data: mixedDeltasData })
        )
      );
    });
    const statusButtonTexts = Array.from(container.querySelectorAll("header button")).map((b) =>
      (b.textContent || "").replace(/\s+/g, " ").trim()
    );
    expect(statusButtonTexts).toContain("All (6)");
    expect(statusButtonTexts).toContain("Proposed(1)");
    expect(statusButtonTexts).toContain("In Review(1)");
    expect(statusButtonTexts).toContain("Approved(0)");
    expect(statusButtonTexts).toContain("Applied(1)");
    expect(statusButtonTexts).toContain("Archived(3)");
  });

  test("C4 node slug parity vectors match Python sanitizer across c4NodeResolver and c4Highlight", () => {
    for (const [rawId, expectedSlug] of C4_NODE_SLUG_PARITY_VECTORS) {
      expect(highlightSanitizeNodeSlug(rawId)).toBe(expectedSlug);
      expect(resolverSanitizeNodeSlug(rawId)).toBe(expectedSlug);
    }

    const adversarialVectors = C4_NODE_SLUG_PARITY_VECTORS.slice(0, 6);
    const c4Data = makeSchemaConformingPortalData({
      components: adversarialVectors.map(([rawId], idx) => ({
        id: rawId,
        title: `Container ${idx + 1}`,
        container_type: "service",
        runtime: "Python 3.12",
        source_path: `src/svc_${idx + 1}/`,
        internal_components: [],
        dependencies: {
          internal_containers: idx === 0 ? [adversarialVectors[1][0]] : [],
          external_services: [],
        },
        contracts: { provides: [], consumes: [] },
      })),
    });

    // 1. Every sanitized flowchart SVG node ID resolves back to its original entity ID
    for (const [rawId, expectedSlug] of adversarialVectors) {
      const resolved = resolveC4DiagramNode({ nodeId: `flowchart-${expectedSlug}-0` }, c4Data, { level: 2 });
      expect(resolved?.kind).toBe("container");
      expect(resolved?.entityId).toBe(rawId);
    }

    // 2. Connection highlight, blast radius, and heatmap overlays target the exact sanitized SVG nodes
    const diagramSource = [
      "graph TD",
      ...adversarialVectors.map(([rawId, slug]) => `  ${slug}["${rawId}"]`),
      "  CNT_100 -->|Calls| n_123_API",
    ].join("\n");
    const parsed = parseMermaidEdges(diagramSource);

    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const nodeEls = new Map<string, SVGGElement>();
    for (const [, slug] of adversarialVectors) {
      const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
      g.setAttribute("class", "node");
      g.setAttribute("id", `flowchart-${slug}-0`);
      svg.appendChild(g);
      nodeEls.set(slug, g);
    }
    const edgePath = document.createElementNS("http://www.w3.org/2000/svg", "path");
    edgePath.setAttribute("data-edge", "true");
    edgePath.setAttribute("data-id", "L_CNT_100_n_123_API_0");
    svg.appendChild(edgePath);

    const highlightRes = applyC4ConnectionHighlight(svg, {
      selectedNodeId: "CNT_100",
      direction: "outgoing",
      parsedEdges: parsed.edges,
      knownNodeIds: parsed.nodeIds,
    });
    expect(highlightRes.outgoingNodeIds).toEqual(["n_123_API"]);
    expect(nodeEls.get("CNT_100")!.getAttribute("data-c4-highlight")).toBe("selected");
    expect(nodeEls.get("n_123_API")!.getAttribute("data-c4-highlight")).toBe("outgoing");
    expect(edgePath.getAttribute("data-c4-edge-state")).toBe("outgoing");

    applyBlastRadiusSvgHighlight(
      svg,
      {
        targetId: "123-API",
        upstream1: ["CNT-100%"],
        downstream1: [],
        upstream2: [],
        downstream2: [],
        hop1: new Set(["CNT-100%"]),
        hop2: new Set(),
        allImpacted: new Set(["123-API", "CNT-100%"]),
      },
      parsed
    );
    expect(nodeEls.get("n_123_API")!.getAttribute("data-blast-hop")).toBe("target");
    expect(nodeEls.get("CNT_100")!.getAttribute("data-blast-hop")).toBe("1-hop");

    const styled = applyC4HeatmapOverlay(svg, {
      enabled: true,
      level: 2,
      hotspots: [
        { entity_id: "CMP-A", container_id: "CNT-A--B", risk_score: 75 },
        { entity_id: "CMP-B", container_id: "style", risk_score: 42 },
      ],
      knownNodeIds: parsed.nodeIds,
    });
    expect(styled).toBe(2);
    expect(nodeEls.get("CNT_A_B")!.getAttribute("data-risk-level")).toBe("high");
    expect(nodeEls.get("n_style")!.getAttribute("data-risk-level")).toBe("medium");
  });
});
