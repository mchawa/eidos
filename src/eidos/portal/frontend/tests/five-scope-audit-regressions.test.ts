import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test } from "vitest";
import { parseMermaidEdges, matchSvgEdgeEndpoints } from "@/lib/c4Highlight";
import {
  buildHighlightOptions,
  computeBlastRadiusReport,
} from "@/components/views/architecture/c4NodeResolver";
import { DesignView } from "@/components/views/DesignView";
import { CatalogView } from "@/components/views/CatalogView";
import { BusinessView } from "@/components/views/BusinessView";
import { EntityLabelProvider } from "@/lib/presentation";
import type { PortalData } from "@/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let mountedContainer: HTMLDivElement | null = null;
let mountedRoot: Root | null = null;

afterEach(async () => {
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
});

function makeBasePortalData(): PortalData {
  return {
    overview: {
      system_id: "SYS-AUDIT",
      system_title: "Audit Portal",
      total_specs: 0,
      valid_specs: 0,
      is_clean: true,
      domains_count: 0,
      capabilities_count: 0,
      policies_count: 0,
      personas_count: 0,
      components_count: 0,
      contracts_count: 0,
      deltas_count: 0,
      invariants_count: 0,
      decisions_count: 0,
    },
    specs: [],
    components: [],
    contracts: [],
    domains: [],
    capabilities: [],
    personas: [],
    policies: [],
    invariants: [],
    decisions: [],
    deltas: { proposed: [], in_review: [], approved: [], applied: [] },
    design_systems: [],
    clients: [],
    screens: [],
    ui_components: [],
    flows: [],
    memories: [],
    graph: { nodes: [], edges: [] },
    c4: { context_mermaid: "", containers_mermaid: "", components_mermaid: {} },
  };
}

describe("Scope 5 frontend audit regressions", () => {
  test("Bug #18: parseMermaidEdges handles chained edges, double/quoted brackets, hex-color semicolons, and matchSvgEdgeEndpoints handles prefixed L- IDs", () => {
    const chained = parseMermaidEdges("graph TD\n  A --> B --> C");
    expect(chained.edges).toEqual([
      { source: "A", target: "B" },
      { source: "B", target: "C" },
    ]);
    expect(Array.from(chained.nodeIds).sort()).toEqual(["A", "B", "C"]);

    const doubleDelim = parseMermaidEdges("graph TD\n  A[[Sub]] --> B");
    expect(doubleDelim.edges).toEqual([{ source: "A", target: "B" }]);

    const quotedBracket = parseMermaidEdges('graph TD\n  A["API [v2]"] --> B');
    expect(quotedBracket.edges).toEqual([{ source: "A", target: "B" }]);

    const styleFirst = parseMermaidEdges("graph TD\n  style A fill:#000; A --> B");
    expect(styleFirst.edges).toEqual([{ source: "A", target: "B" }]);

    const styleMid = parseMermaidEdges("graph TD\n  A[foo]; style A fill:#000; A --> B");
    expect(styleMid.edges).toEqual([{ source: "A", target: "B" }]);

    const svgEdge = document.createElementNS("http://www.w3.org/2000/svg", "path");
    svgEdge.setAttribute("data-id", "mermaid-1-L-CNT_CLI-CNT_CORE-0");
    const ep = matchSvgEdgeEndpoints(
      svgEdge,
      new Set(["CNT_CLI", "CNT_CORE"]),
      [{ source: "CNT_CLI", target: "CNT_CORE" }],
      -1
    );
    expect(ep).toEqual({ source: "CNT_CLI", target: "CNT_CORE" });
  });

  test("Bugs #19 & #20: computeBlastRadiusReport excludes hop1 from hop2 on cycles and buildHighlightOptions decodes entities & preserves parens", () => {
    const report = computeBlastRadiusReport("TARGET", [
      { source: "TARGET", target: "A", type: "depends_on" },
      { source: "A", target: "B", type: "depends_on" },
      { source: "B", target: "TARGET", type: "depends_on" },
    ]);
    expect(report).not.toBeNull();
    expect(Array.from(report!.hop1).sort()).toEqual(["A", "B"]);
    expect(report!.hop2.size).toBe(0);

    const data = makeBasePortalData();
    const diagram = [
      "flowchart LR",
      `  ACTOR_USERS["<div style='padding:6px 10px;'><b>System Users &amp; Clients</b><br/><i>Primary Users</i></div>"]:::actor`,
      `  EXT_1["<div style='padding:6px;'><b>Auth0 &amp; Okta (OAuth2)</b><br/><i>OIDC</i></div>"]:::external`,
    ].join("\n");
    const opts = buildHighlightOptions(["ACTOR_USERS", "EXT_1"], diagram, data);
    expect(opts.map((o) => o.label)).toEqual(["Auth0 & Okta (OAuth2)", "System Users & Clients"]);
  });

  test("Bugs #8, #21, #22: DesignView handles W3C DTCG object $value tokens, derives spacing width dynamically, and syncs activeClient/activeScreen", async () => {
    const data = makeBasePortalData();
    data.design_systems = [
      {
        id: "DS-DTCG",
        title: "DTCG Design System",
        status: "active",
        brand_name: "DTCG",
        tokens: {
          color: {
            brand: {
              primary: { $value: { colorSpace: "srgb", components: [0.2, 0.4, 0.8] }, $description: "Brand blue" },
            },
          },
          spacing: {
            sm: { $value: { value: 12, unit: "px" } },
          },
          border: {
            radius: {
              md: { $value: { value: 10, unit: "px" } },
            },
          },
          typography: {
            font_family: {
              sans: { $value: ["Inter", "sans-serif"] },
              mono: { $value: ["JetBrains Mono", "monospace"] },
            },
          },
        },
        body: "= DTCG",
      },
    ];
    data.clients = [
      { id: "CLT-WEB", title: "Web App", status: "active", client_type: "web", framework: "React", body: "= Web" },
    ];
    data.screens = [
      { id: "SCR-HOME", title: "Home", status: "active", route: "/", states: ["idle"], body: "= Home" },
    ];

    const html = renderToStaticMarkup(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(DesignView, { data })
      )
    );
    expect(html).toContain("#3366cc");
    expect(html).toContain("12px");
    // Bar width derived from 12px (12 * 3.5 = 42px), not hardcoded 8px / 28px
    expect(html).toContain("width:42px");
    expect(html).not.toContain(">8px<");
    expect(html).toContain("Inter, sans-serif");

    // Mount with empty clients/screens first, then live-update with new client & screen
    mountedContainer = document.createElement("div");
    document.body.appendChild(mountedContainer);
    mountedRoot = createRoot(mountedContainer);

    const emptyData = makeBasePortalData();
    emptyData.design_systems = data.design_systems;
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data: emptyData },
          React.createElement(DesignView, { data: emptyData })
        )
      );
    });
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(DesignView, { data })
        )
      );
    });
    const selectEl = mountedContainer.querySelector("#designClientSelect") as HTMLSelectElement | null;
    expect(selectEl?.value).toBe("CLT-WEB");
    const pressedPills = Array.from(mountedContainer.querySelectorAll('button[aria-pressed="true"]'));
    expect(pressedPills.some((btn) => btn.textContent?.includes("Home"))).toBe(true);
  });

  test("Bugs #9, #23, #24: CatalogView survives non-string delta status, prevents design/client duplication, and expands collapsed branch after xref", async () => {
    const data = makeBasePortalData();
    data.specs = [
      {
        id: "DS-BASE",
        title: "Core DS",
        type: "design/system",
        path: "eidos/design/system.adoc",
        is_valid: true,
        frontmatter: { type: "design/system", id: "DS-BASE", status: "active" },
        body: "= Core DS",
      },
      {
        id: "DS-MOBILE",
        title: "Mobile DS",
        type: "design/system",
        path: "eidos/design/mobile/system.adoc",
        is_valid: true,
        frontmatter: { type: "design/system", id: "DS-MOBILE", status: "active" },
        body: "= Mobile DS",
      },
      {
        id: "UIC-TAB",
        title: "Mobile Tab",
        type: "design/ui-component",
        path: "eidos/design/mobile/components/tab.adoc",
        is_valid: true,
        frontmatter: { type: "design/ui-component", id: "UIC-TAB", design_system: "DS-MOBILE", status: "active" },
        body: "= Mobile Tab",
      },
      {
        id: "CMP-CORE",
        title: "Core Engine",
        type: "tech/component",
        path: "eidos/architecture/components/core.adoc",
        is_valid: true,
        frontmatter: { type: "tech/component", id: "CMP-CORE", status: "active" },
        body: "= Core Engine",
      },
      {
        id: "DLT-2026-BAD",
        title: "Malformed Status Delta",
        type: "delta/mutation",
        path: "eidos/deltas/dlt-2026-bad.adoc",
        is_valid: false,
        frontmatter: { type: "delta/mutation", id: "DLT-2026-BAD", status: true as unknown as string },
        body: "= Bad Delta",
      },
    ];

    // Bug #9: Must render without throwing on boolean status
    mountedContainer = document.createElement("div");
    document.body.appendChild(mountedContainer);
    mountedRoot = createRoot(mountedContainer);

    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(CatalogView, { data })
        )
      );
    });
    // Bug #23: UIC-TAB appears once in sidebar nav (under DS-MOBILE only, not duplicated under DS-BASE)
    const sidebarEl = mountedContainer.querySelector("aside, nav") || mountedContainer;
    const sidebarMatches = (sidebarEl.textContent || "").split("Mobile Tab").length - 1;
    expect(sidebarMatches).toBe(1);
    // Filter down via search input so DLT-2026-BAD is filtered out
    const searchInput = mountedContainer.querySelector('input[type="text"], input[type="search"]') as HTMLInputElement | null;
    if (searchInput) {
      await React.act(async () => {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
        setter?.call(searchInput, "Core Engine");
        searchInput.dispatchEvent(new Event("input", { bubbles: true }));
      });
    }
    // Now focus the SpecDelta via xref
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(CatalogView, { data, focusSpecId: "DLT-2026-BAD", focusNonce: 1 })
        )
      );
    });
    expect(mountedContainer.textContent).toContain("Malformed Status Delta");
  });

  test("Bug #25: BusinessView never renders stray literal '0' for empty arrays and renders Persona interaction_modes", async () => {
    const data = makeBasePortalData();
    data.domains = [
      {
        id: "DOM-EMPTY",
        title: "Empty Boundaries Domain",
        status: "active",
        mission: "Keep scope clean",
        boundaries: { responsibilities: [], out_of_scope: [] },
        body: "= Domain",
      },
    ];
    data.personas = [
      {
        id: "PER-EMPTY",
        title: "Empty Persona",
        status: "active",
        role_type: "end_user",
        goals: [],
        pain_points: [],
        interaction_modes: [],
        body: "= Empty Persona",
      },
      {
        id: "PER-MODES",
        title: "CLI Persona",
        status: "active",
        role_type: "developer",
        goals: [],
        pain_points: [],
        interaction_modes: ["CLI", "IDE"],
        body: "= CLI Persona",
      },
    ];

    mountedContainer = document.createElement("div");
    document.body.appendChild(mountedContainer);
    mountedRoot = createRoot(mountedContainer);

    // Open DOM-EMPTY drawer
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(BusinessView, { data, initialSelectedId: "DOM-EMPTY", initialSelectedNonce: 1 })
        )
      );
    });
    const findDrawerBody = (needle: string) =>
      Array.from(document.body.querySelectorAll("div.space-y-5")).find((el) =>
        el.textContent?.includes(needle)
      ) as HTMLElement | undefined;

    const domDrawer = findDrawerBody("Keep scope clean");
    expect(domDrawer).toBeDefined();
    // Ensure no direct text node "0" was rendered inside the Domain drawer from `0 && <details>`
    const domZeroNodes = Array.from(domDrawer!.childNodes).filter(
      (n) => n.nodeType === Node.TEXT_NODE && n.textContent?.trim() === "0"
    );
    expect(domZeroNodes).toEqual([]);

    // Open PER-EMPTY drawer
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(BusinessView, { data, initialSelectedId: "PER-EMPTY", initialSelectedNonce: 2 })
        )
      );
    });
    const perEmptyDrawer = findDrawerBody("Persona Profile");
    expect(perEmptyDrawer).toBeDefined();
    const perZeroNodes = Array.from(perEmptyDrawer!.childNodes).filter(
      (n) => n.nodeType === Node.TEXT_NODE && n.textContent?.trim() === "0"
    );
    expect(perZeroNodes).toEqual([]);

    // Open PER-MODES drawer: interaction_modes rendered inside section
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(BusinessView, { data, initialSelectedId: "PER-MODES", initialSelectedNonce: 3 })
        )
      );
    });
    const perModesDrawer = findDrawerBody("Persona Profile");
    expect(perModesDrawer?.textContent).toContain("Interaction Modes");
    expect(perModesDrawer?.textContent).toContain("CLI");
    expect(perModesDrawer?.textContent).toContain("IDE");
  });
});
