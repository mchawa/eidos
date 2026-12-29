// @vitest-environment jsdom
import * as React from "react";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

vi.mock("@/lib/mermaid", () => ({
  renderMermaidSvg: vi.fn(async () => ({
    svg: '<svg viewBox="0 0 200 100"><g class="node" id="flowchart-CNT_100-0"><text>CNT-100%</text></g></svg>',
  })),
  sanitizeMermaidCode: (src: string) => src,
}));

import { App, projectPortalData } from "@/App";
import { BusinessView } from "@/components/views/BusinessView";
import { capabilityMatchesQuery, domainMatchesQuery } from "@/components/views/business/businessHelpers";
import { CatalogView } from "@/components/views/CatalogView";
import { DeltasView } from "@/components/views/DeltasView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { HomeView } from "@/components/views/HomeView";
import {
  applyBlastRadiusSvgHighlight,
  resolveC4DiagramNode,
  sanitizeNodeSlug,
} from "@/components/views/architecture/c4NodeResolver";
import { applyC4HeatmapOverlay } from "@/lib/c4Highlight";
import { renderMarkdown } from "@/lib/markdown";
import { EntityLabelProvider } from "@/lib/presentation";
import { hydrateDeltaMutations, registerSpecChunks } from "@/lib/specChunks";
import { isSpecDocumentPath, resolveRelativeSpecPath, resolveSpecTarget } from "@/lib/specNav";
import type { PortalData } from "@/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function makeBasePortalData(overrides?: Partial<PortalData>): PortalData {
  return {
    overview: {
      system_id: "SYS-DEMO",
      system_title: "Demo System",
      total_specs: 3,
      valid_specs: 3,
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
      total_docs: 3,
      valid_docs: 3,
      schema_errors: {},
      broken_references: [],
      warnings: [],
      warning_count: 0,
    },
    components: [
      {
        id: "CNT-CORE",
        title: "Core Engine",
        container_type: "library",
        runtime: "Python",
        source_path: "src/core/",
        internal_components: [],
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: [], consumes: [] },
        invariants: [],
        decisions: [],
        description: "# Core Engine\n",
      },
    ],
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
      c4_context: "graph TD\n  SYS[Demo System]",
      c4_containers: "graph TD\n  CNT_CORE[Core Engine]",
      c4_components: {},
    },
    specs: [
      {
        id: "SYS-DEMO",
        title: "Demo System",
        type: "product/system",
        path: "eidos/system.md",
        body: "# Demo System\n",
        frontmatter: {},
      },
      {
        id: "CNT-CORE",
        title: "Core Engine",
        type: "tech/container",
        path: "eidos/architecture/containers/core.md",
        body: "# Core Engine\n",
        frontmatter: {},
      },
    ],
    ...overrides,
  };
}

function setInputValue(input: HTMLInputElement, value: string): void {
  const nativeSetter = Object.getOwnPropertyDescriptor(
    window.HTMLInputElement.prototype,
    "value"
  )?.set;
  nativeSetter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

describe("Wave D Living Web Portal frontend regressions (D1, D2, D7, D8, D9, D20)", () => {
  let container: HTMLDivElement;
  let root: Root | null = null;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    window.history.replaceState(null, "", "#");
    delete window.__EIDOS_DATA__;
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
    window.history.replaceState(null, "", "#");
    registerSpecChunks([]);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  // -------------------------------------------------------------------------
  // D1 (#44 #2): Defensive coercion for non-string YAML scalars
  // -------------------------------------------------------------------------

  test("D1: non-string YAML scalars do not white-screen <App /> or crash Business/Deltas/Explorations search", async () => {
    const hostileData = makeBasePortalData({
      overview: {
        ...makeBasePortalData().overview,
        system_title: 12345 as unknown as string,
      },
      decisions: [
        {
          id: "DEC-1",
          title: 400 as unknown as string,
          decision: 500 as unknown as string,
          rationale: true as unknown as string,
          source_id: "CNT-CORE",
        },
      ],
      domains: [
        {
          id: "DOM-1",
          title: 101 as unknown as string,
          mission: 102 as unknown as string,
          classification: true as unknown as string,
          boundaries: { responsibilities: [123 as unknown as string, false as unknown as string] },
        },
      ],
      capabilities: [
        {
          id: "CAP-1",
          title: 202 as unknown as string,
          domain: "DOM-1",
          summary: 203 as unknown as string,
          status: false as unknown as string,
          business: { jtbd: 204 as unknown as string },
        },
      ],
      personas: [
        {
          id: "PER-1",
          title: 999 as unknown as string,
          role: 888 as unknown as string,
          archetype: false as unknown as string,
          goals: [123 as unknown as string, true as unknown as string],
        },
      ],
      policies: [
        {
          id: "POL-1",
          title: 777 as unknown as string,
          category: 666 as unknown as string,
          severity: false as unknown as string,
          invariants: [{ id: "INV-1", rule: 555 as unknown as string }],
        },
      ],
      deltas: {
        proposed: [
          {
            id: "DLT-2026-001",
            title: 333 as unknown as string,
            status: false as unknown as string,
            kind: 444 as unknown as string,
            motivation: 555 as unknown as string,
            vcs: { branch: 666 as unknown as string },
            mutations: [{ operation: "modify", target: 777 as unknown as string }],
          },
        ],
        in_review: [],
        approved: [],
        applied: [],
      },
      explorations: [
        {
          id: "EXP-2026-001",
          title: 111 as unknown as string,
          status: false as unknown as string,
          hypothesis: 222 as unknown as string,
          findings: 333 as unknown as string,
          recommendation: 444 as unknown as string,
          resulting_deltas: [555 as unknown as string],
          decision: { outcome: 666 as unknown as string },
        },
      ],
    });

    // Helper functions survive non-string scalars directly
    expect(domainMatchesQuery(hostileData.domains[0], "true")).toBe(true);
    expect(domainMatchesQuery(hostileData.domains[0], "123")).toBe(true);
    expect(capabilityMatchesQuery(hostileData.capabilities[0], "false")).toBe(true);
    expect(capabilityMatchesQuery(hostileData.capabilities[0], "204")).toBe(true);

    // Mounting full <App /> with non-string scalars must not crash outside ViewErrorBoundary
    window.__EIDOS_DATA__ = hostileData;
    await act(async () => {
      root!.render(React.createElement(App));
    });
    expect(container.textContent).toContain("12345");
    expect(container.querySelector('[role="alert"]')).toBeNull();

    // BusinessView search must not throw on bool classification / numeric persona title / numeric goals
    await act(async () => {
      root!.render(
        React.createElement(
          EntityLabelProvider,
          { data: hostileData },
          React.createElement(BusinessView, { data: hostileData })
        )
      );
    });
    const bizInput = container.querySelector<HTMLInputElement>("#businessSearchInput");
    expect(bizInput).toBeTruthy();
    await act(async () => {
      setInputValue(bizInput!, "999");
    });
    expect(container.textContent).toContain("999");

    // DeltasView search must not throw on numeric motivation / bool status / numeric branch
    await act(async () => {
      root!.render(
        React.createElement(
          EntityLabelProvider,
          { data: hostileData },
          React.createElement(DeltasView, { data: hostileData })
        )
      );
    });
    const deltaInput = container.querySelector<HTMLInputElement>("input[type='text']");
    expect(deltaInput).toBeTruthy();
    await act(async () => {
      setInputValue(deltaInput!, "666");
    });
    expect(container.textContent).toContain("333");

    // ExplorationsView search must not throw on bool status / numeric hypothesis
    await act(async () => {
      root!.render(
        React.createElement(
          EntityLabelProvider,
          { data: hostileData },
          React.createElement(ExplorationsView, { data: hostileData })
        )
      );
    });
    const expInput = container.querySelector<HTMLInputElement>("input[type='text']");
    expect(expInput).toBeTruthy();
    await act(async () => {
      setInputValue(expInput!, "222");
    });
    expect(container.textContent).toContain("111");
  });

  // -------------------------------------------------------------------------
  // D2 (#44 #3): Chunked static build re-hydrates mutations[].details
  // -------------------------------------------------------------------------

  test("D2: DeltasView and projectPortalData re-hydrate mutations[].details when chunked ./specs/<id>.json loads", async () => {
    const chunkedData = makeBasePortalData({
      deltas: {
        proposed: [],
        in_review: [],
        approved: [],
        applied: [
          {
            id: "DLT-2026-227",
            title: "Split CLI Workspace",
            status: "applied",
            kind: "enabler",
            motivation: "Decompose workspace helpers.",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2026-227.md",
            body: "",
            // Simulates builder.py stripping details on historical deltas in portal-data-*.js
            mutations: [{ operation: "modify", target: "CNT-CORE", title: "Split module" }],
          },
        ],
      },
      specs: [
        ...makeBasePortalData().specs,
        {
          id: "DLT-2026-227",
          title: "Split CLI Workspace",
          type: "delta/mutation",
          path: "eidos/deltas/archive/dlt-2026-227.md",
          body: "",
          body_chunk: "specs/DLT-2026-227.json",
          frontmatter: { id: "DLT-2026-227", status: "applied" },
        },
      ],
    });

    // 1. projectPortalData re-hydrates mutations[].details once spec frontmatter carries mutations
    const projected = projectPortalData({
      ...chunkedData,
      specs: chunkedData.specs.map((s) =>
        s.id === "DLT-2026-227"
          ? {
              ...s,
              body: "# SpecDelta: Split CLI Workspace\n",
              frontmatter: {
                ...s.frontmatter,
                mutations: [
                  {
                    operation: "modify",
                    target: "CNT-CORE",
                    title: "Split module",
                    details: "Extracted workspace resolution into dedicated module.",
                  },
                ],
              },
            }
          : s
      ),
    });
    expect(projected.deltas.applied[0].mutations?.[0].details).toBe(
      "Extracted workspace resolution into dedicated module."
    );
    expect(hydrateDeltaMutations([], [{ operation: "ADD", target: "CNT-CORE", details: "Added" }])).toEqual([
      { operation: "add", target: "CNT-CORE", details: "Added" },
    ]);

    // 2. Mounting DeltasView directly with chunked bootstrap data fetches ./specs/DLT-2026-227.json and renders details
    registerSpecChunks(chunkedData.specs);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (String(url).includes("specs/DLT-2026-227.json")) {
          return {
            ok: true,
            json: async () => ({
              id: "DLT-2026-227",
              body: "# SpecDelta: Split CLI Workspace\n\nDecompose workspace helpers.\n",
              frontmatter: {
                id: "DLT-2026-227",
                status: "applied",
                mutations: [
                  {
                    operation: "modify",
                    target: "CNT-CORE",
                    title: "Split module",
                    details: "Extracted workspace resolution into dedicated module.",
                  },
                ],
              },
            }),
          };
        }
        return { ok: false, status: 404, json: async () => null };
      })
    );

    await act(async () => {
      root!.render(
        React.createElement(
          EntityLabelProvider,
          { data: chunkedData },
          React.createElement(DeltasView, {
            data: chunkedData,
            initialDeltaId: "DLT-2026-227",
            initialDeltaNonce: 1,
          })
        )
      );
    });
    // Flush async chunk fetch microtasks
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(document.body.textContent).toContain("Extracted workspace resolution into dedicated module.");
  });

  // -------------------------------------------------------------------------
  // D7 (#44 #7): HomeView excludes archived deltas from Active & Applied counts
  // -------------------------------------------------------------------------

  test("D7: HomeView excludes archived deltas from Active Changes and Applied counts to match DeltasView", async () => {
    const data = makeBasePortalData({
      overview: {
        ...makeBasePortalData().overview,
        deltas_count: 3,
      },
      deltas: {
        proposed: [
          {
            id: "DLT-2026-001",
            title: "Active Proposed",
            status: "proposed",
            kind: "feature",
            is_archived: false,
            path: "eidos/deltas/dlt-2026-001.md",
          },
          {
            id: "DLT-2026-002",
            title: "Archived Proposed",
            status: "proposed",
            kind: "feature",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2026-002.md",
          },
        ],
        in_review: [],
        approved: [],
        applied: [
          {
            id: "DLT-2026-003",
            title: "Archived Applied",
            status: "applied",
            kind: "enabler",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2026-003.md",
          },
        ],
      },
    });

    await act(async () => {
      root!.render(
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

    const cards = Array.from(container.querySelectorAll('[role="button"]'));
    const activeCard = cards.find((c) => c.textContent?.includes("Active Changes"));
    expect(activeCard).toBeTruthy();
    expect(activeCard!.textContent).toContain("1");
    expect(activeCard!.textContent).toContain("0 Applied • 3 Total");
    expect(activeCard!.textContent).not.toContain("1 Applied");
  });

  // -------------------------------------------------------------------------
  // D8 (#44 #8): %23 relative links, case-insensitive anchors, indented/list-nested code comments
  // -------------------------------------------------------------------------

  test("D8(1): specNav splits #fragment before decoding so %23 filenames resolve cleanly", () => {
    const specs = [
      { id: "DOM-BILLING", path: "eidos/domains/billing/domain.md" },
      { id: "CAP-HASH-1", path: "eidos/domains/billing/capabilities/cap #1.md" },
    ];
    expect(isSpecDocumentPath("../capabilities/cap%20%231.md")).toBe(true);
    expect(isSpecDocumentPath("./capabilities/cap%20%231.md#Overview")).toBe(true);
    expect(
      resolveRelativeSpecPath("./capabilities/cap%20%231.md#Overview", "eidos/domains/billing/domain.md")
    ).toBe("eidos/domains/billing/capabilities/cap #1.md");
    expect(
      resolveSpecTarget(specs, "./capabilities/cap%20%231.md", "eidos/domains/billing/domain.md")?.id
    ).toBe("CAP-HASH-1");
    expect(
      resolveSpecTarget(specs, "./capabilities/cap%20%231.md#section", "eidos/domains/billing/domain.md")?.id
    ).toBe("CAP-HASH-1");
    expect(
      resolveSpecTarget(specs, "../capabilities/cap%20%231.md", "eidos/domains/billing/notes/a.md")?.id
    ).toBe("CAP-HASH-1");
  });

  test("D8(2): markdown.ts resolves same-doc anchors case-insensitively and via slugify", async () => {
    const { html } = await renderMarkdown(
      [
        "## Overview",
        "",
        "## API & Auth",
        "",
        "Jump to [Overview](#Overview), [ExactCI](#SPEC-OVERVIEW), or [API](#API-Auth).",
      ].join("\n")
    );
    const tpl = document.createElement("template");
    tpl.innerHTML = html;
    const anchors = Array.from(tpl.content.querySelectorAll("p a"));
    expect(anchors.map((a) => a.getAttribute("href"))).toEqual([
      "#spec-overview",
      "#spec-overview",
      "#spec-api-auth",
    ]);
  });

  test("D8(3): preprocessMarkdown preserves HTML comments inside 4-space indented and list-nested fenced code blocks", async () => {
    const md = [
      "<!-- hidden top-level comment -->",
      "",
      "Intro paragraph.",
      "",
      "    <!-- kept in 4-space indented code block -->",
      "    const x = 1;",
      "",
      "- List item example:",
      "",
      "    ```html",
      "    <!-- kept in 4-space list-nested fence -->",
      "    <div>ok</div>",
      "    ```",
      "",
      "- Nested list:",
      "  - Inner:",
      "",
      "      ```html",
      "      <!-- kept in 6-space nested fence -->",
      "      ```",
      "",
      "Paragraph with <!-- hidden inline comment --> visible text.",
    ].join("\n");

    const { html } = await renderMarkdown(md);
    expect(html).not.toContain("hidden top-level comment");
    expect(html).not.toContain("hidden inline comment");
    expect(html).toContain("&lt;!-- kept in 4-space indented code block --&gt;");
    expect(html).toContain("&lt;!-- kept in 4-space list-nested fence --&gt;");
    expect(html).toContain("&lt;!-- kept in 6-space nested fence --&gt;");
    expect(html).toContain("visible text.");
  });

  // -------------------------------------------------------------------------
  // D9 (#44 #9): c4NodeResolver sanitizeNodeSlug parity with Python
  // -------------------------------------------------------------------------

  test("D9: sanitizeNodeSlug mirrors Python _sanitize_mermaid_node_id for C4 node click & highlight", () => {
    expect(sanitizeNodeSlug("CNT-100%")).toBe("CNT_100");
    expect(sanitizeNodeSlug("123-API")).toBe("n_123_API");
    expect(sanitizeNodeSlug("CNT-A--B")).toBe("CNT_A_B");
    expect(sanitizeNodeSlug("end")).toBe("n_end");
    expect(sanitizeNodeSlug("Subgraph")).toBe("n_Subgraph");
    expect(sanitizeNodeSlug("---")).toBe("node");

    const c4Data = makeBasePortalData({
      components: [
        {
          id: "CNT-100%",
          title: "100% Engine",
          container_type: "service",
          runtime: "Python",
          source_path: "src/e/",
          internal_components: [],
          dependencies: { internal_containers: ["123-API"], external_services: [] },
          contracts: { provides: [], consumes: [] },
        },
        {
          id: "123-API",
          title: "Numeric API",
          container_type: "service",
          runtime: "Go",
          source_path: "src/api/",
          internal_components: [],
          dependencies: { internal_containers: [], external_services: [] },
          contracts: { provides: [], consumes: [] },
        },
        {
          id: "CNT-A--B",
          title: "Double Dash",
          container_type: "library",
          runtime: "Rust",
          source_path: "src/ab/",
          internal_components: [],
          dependencies: { internal_containers: [], external_services: [] },
          contracts: { provides: [], consumes: [] },
        },
      ],
    });

    expect(
      resolveC4DiagramNode({ nodeId: "flowchart-CNT_100-0" }, c4Data, { level: 2 })?.entityId
    ).toBe("CNT-100%");
    expect(
      resolveC4DiagramNode({ nodeId: "flowchart-n_123_API-0" }, c4Data, { level: 2 })?.entityId
    ).toBe("123-API");
    expect(
      resolveC4DiagramNode({ nodeId: "flowchart-CNT_A_B-0" }, c4Data, { level: 2 })?.entityId
    ).toBe("CNT-A--B");

    // Highlight on Diagram matches the sanitized SVG node instead of dimming everything
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const node = document.createElementNS("http://www.w3.org/2000/svg", "g");
    node.setAttribute("class", "node");
    node.setAttribute("id", "flowchart-n_123_API-0");
    svg.appendChild(node);

    applyBlastRadiusSvgHighlight(
      svg,
      {
        targetId: "123-API",
        upstream1: [],
        downstream1: [],
        upstream2: [],
        downstream2: [],
        hop1: new Set(),
        hop2: new Set(),
        allImpacted: new Set(["123-API"]),
      },
      { edges: [], nodeIds: new Set(["n_123_API"]) }
    );
    expect(node.getAttribute("data-blast-hop")).toBe("target");
    expect(node.classList.contains("blast-radius-target")).toBe(true);

    const hmSvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const hmL2 = document.createElementNS("http://www.w3.org/2000/svg", "g");
    hmL2.setAttribute("class", "node");
    hmL2.setAttribute("id", "flowchart-CNT_A_B-0");
    const hmL2Num = document.createElementNS("http://www.w3.org/2000/svg", "g");
    hmL2Num.setAttribute("class", "node");
    hmL2Num.setAttribute("id", "flowchart-n_123_API-1");
    hmSvg.appendChild(hmL2);
    hmSvg.appendChild(hmL2Num);

    const styledL2 = applyC4HeatmapOverlay(hmSvg, {
      enabled: true,
      level: 2,
      hotspots: [
        { entity_id: "CMP-1", container_id: "CNT-A--B", risk_score: 72 },
        { entity_id: "CMP-2", container_id: "123-API", risk_score: 45 },
      ],
      knownNodeIds: new Set(["CNT_A_B", "n_123_API"]),
    });
    expect(styledL2).toBe(2);
    expect(hmL2.getAttribute("data-risk-level")).toBe("high");
    expect(hmL2Num.getAttribute("data-risk-level")).toBe("medium");
  });

  // -------------------------------------------------------------------------
  // D20(1) (#44 #11): CatalogView syncs window.location.hash on navigation
  // -------------------------------------------------------------------------

  test("D20(1): navigating between specs in CatalogView updates window.location.hash", async () => {
    const data = makeBasePortalData();
    window.history.replaceState(null, "", "#/catalog/SYS-DEMO");

    await act(async () => {
      root!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(CatalogView, {
            data,
            focusSpecId: "SYS-DEMO",
            focusNonce: 1,
          })
        )
      );
    });
    expect(window.location.hash).toBe("#/catalog/SYS-DEMO");

    const coreBtn = Array.from(container.querySelectorAll("aside button")).find((b) =>
      b.textContent?.includes("Core Engine")
    );
    expect(coreBtn).toBeTruthy();

    await act(async () => {
      coreBtn!.click();
    });
    expect(window.location.hash).toBe("#/catalog/CNT-CORE");
  });
});
