// @vitest-environment jsdom
import fs from "node:fs";
import path from "node:path";
import * as React from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import {
  applyC4BlastRadiusEdges,
  applyC4ConnectionHighlight,
  applyC4HeatmapOverlay,
  computeCenterPanForNode,
  computeFullPageZoom,
  getSvgNodeBoxInRootSpace,
  matchSvgEdgeEndpoints,
  parseMermaidEdges,
  resolveSvgNodeId,
  restoreC4SvgStyles,
  sanitizeNodeSlug as highlightSanitizeNodeSlug,
} from "@/lib/c4Highlight";
import {
  ArchitectureView,
  extractContainerDepIds,
  extractMermaidNodeCoreId,
  resolveC4DiagramNode,
} from "@/components/views/ArchitectureView";
import {
  applyBlastRadiusSvgHighlight,
  buildHighlightOptions,
  computeBlastRadiusReport,
  sanitizeNodeSlug as resolverSanitizeNodeSlug,
} from "@/components/views/architecture/c4NodeResolver";
import { EntityLabelProvider, buildEntityLabelIndex } from "@/lib/presentation";
import type { PortalData } from "@/types";
import {
  flushUi,
  installMermaidJsdomPolyfills,
  makePortalData,
  mountElement,
  setSelectValue,
  unmountAllMounted,
  waitUi,
} from "./helpers";

const SAMPLE_L2_MERMAID = `graph TD
  subgraph tier_presentation["Presentation Layer"]
    CNT_ACME_CLI["Acme CLI"]
    CNT_ACME_PORTAL["Living Web Portal"]
  end
  subgraph tier_core["Core Layer"]
    CNT_ACME_CORE["Acme Core Engine"]
  end
  PER_ARCHITECT["Software Architect"] -->|"runs commands"| CNT_ACME_CLI
  CNT_ACME_CLI -->|"invokes"| CNT_ACME_CORE
  CNT_ACME_PORTAL -.->|"reads specs"| CNT_ACME_CORE
  CNT_ACME_CORE ==>|"writes"| EXT_SQLITE["SQLite Index"]
`;

const SAMPLE_L3_MERMAID = `graph TD
  mod_CMP_PORTAL_ASSETS["Portal Assets"]
  mod_CMP_PORTAL_SERVER["Portal Server"]
  peer_CNT_ACME_CORE["Acme Core Engine"]
  ctr_CTR_ACME_PORTAL["Portal HTTP API"]
  mod_CMP_PORTAL_SERVER -->|"loads bundle"| mod_CMP_PORTAL_ASSETS
  mod_CMP_PORTAL_SERVER -->|"queries"| peer_CNT_ACME_CORE
  mod_CMP_PORTAL_SERVER -->|"provides"| ctr_CTR_ACME_PORTAL
`;

const MOCK_SVG = `<svg viewBox="0 0 800 400">
  <g class="edgePaths">
    <path data-edge="true" data-id="L_PER_ARCHITECT_CNT_ACME_CLI_0" class="flowchart-link" d="M0,0 L10,10" />
    <path data-edge="true" data-id="L_CNT_ACME_CLI_CNT_ACME_CORE_1" class="flowchart-link" d="M0,0 L10,10" />
    <path data-edge="true" data-id="L_CNT_ACME_PORTAL_CNT_ACME_CORE_2" class="flowchart-link" d="M0,0 L10,10" />
    <path data-edge="true" data-id="L_CNT_ACME_CORE_EXT_SQLITE_3" class="flowchart-link" d="M0,0 L10,10" />
  </g>
  <g class="edgeLabels">
    <g class="edgeLabel"><text>runs commands</text></g>
    <g class="edgeLabel"><text>invokes</text></g>
    <g class="edgeLabel"><text>reads specs</text></g>
    <g class="edgeLabel"><text>writes</text></g>
  </g>
  <g class="nodes">
    <g class="node" id="flowchart-PER_ARCHITECT-0" data-id="PER_ARCHITECT"><rect /></g>
    <g class="node" id="flowchart-CNT_ACME_CLI-1" data-id="CNT_ACME_CLI"><rect /></g>
    <g class="node" id="flowchart-CNT_ACME_PORTAL-2" data-id="CNT_ACME_PORTAL"><rect /></g>
    <g class="node" id="flowchart-CNT_ACME_CORE-3" data-id="CNT_ACME_CORE"><rect /></g>
    <g class="node" id="flowchart-EXT_SQLITE-4" data-id="EXT_SQLITE"><rect /></g>
  </g>
</svg>`;

let customRenderMermaidSvg:
  | ((id: string, rawCode: string, dark: boolean) => Promise<{ svg: string }> | { svg: string })
  | null = null;

vi.mock("@/lib/mermaid", async () => {
  const { createMermaidMockModule } = await import("./helpers");
  return createMermaidMockModule({
    renderSvg: (id, rawCode, dark) =>
      customRenderMermaidSvg ? customRenderMermaidSvg(id, rawCode, dark) : { svg: MOCK_SVG },
  });
});

interface SharedSlugVector {
  raw_id: string;
  expected_slug: string;
}

const SLUG_VECTORS_PATH = path.resolve(
  import.meta.dirname,
  "../../../../../tests/fixtures/mermaid_node_slug_vectors.json",
);

const C4_NODE_SLUG_PARITY_VECTORS: ReadonlyArray<readonly [string, string]> = (
  JSON.parse(fs.readFileSync(SLUG_VECTORS_PATH, "utf-8")) as { vectors: SharedSlugVector[] }
).vectors.map((entry) => [entry.raw_id, entry.expected_slug] as const);

function createSvgElement(markup: string): SVGElement {
  const wrapper = document.createElement("div");
  wrapper.innerHTML = markup;
  return wrapper.querySelector("svg")!;
}

afterEach(async () => {
  customRenderMermaidSvg = null;
  await unmountAllMounted();
  document.body.style.overflow = "";
  vi.restoreAllMocks();
});

describe("INV-PORTAL-C4-FULLPAGE-AND-CONNECTION-HIGHLIGHT: pure SVG highlight engine & zoom", () => {
  test("parses directed edges and handles underscore-containing node IDs without split('_') bugs", () => {
    const parsed = parseMermaidEdges(SAMPLE_L2_MERMAID);
    expect(parsed.edges).toEqual([
      { source: "PER_ARCHITECT", target: "CNT_ACME_CLI", label: "runs commands" },
      { source: "CNT_ACME_CLI", target: "CNT_ACME_CORE", label: "invokes" },
      { source: "CNT_ACME_PORTAL", target: "CNT_ACME_CORE", label: "reads specs" },
      { source: "CNT_ACME_CORE", target: "EXT_SQLITE", label: "writes" },
    ]);
    expect(parsed.nodeIds.has("CNT_ACME_CLI")).toBe(true);
    expect(parsed.nodeIds.has("PER_ARCHITECT")).toBe(true);
    expect(parsed.nodeIds.has("EXT_SQLITE")).toBe(true);

    const parsedL3 = parseMermaidEdges(SAMPLE_L3_MERMAID);
    expect(parsedL3.edges).toHaveLength(3);
    expect(parsedL3.nodeIds.has("mod_CMP_PORTAL_ASSETS")).toBe(true);
    expect(parsedL3.nodeIds.has("peer_CNT_ACME_CORE")).toBe(true);
    expect(parsedL3.nodeIds.has("ctr_CTR_ACME_PORTAL")).toBe(true);

    const svg = createSvgElement(MOCK_SVG);
    const cliNode = svg.querySelector("#flowchart-CNT_ACME_CLI-1")!;
    expect(resolveSvgNodeId(cliNode, parsed.nodeIds)).toBe("CNT_ACME_CLI");

    // Verify matching when data-id is absent and only flowchart-<id>-<n> exists
    cliNode.removeAttribute("data-id");
    expect(resolveSvgNodeId(cliNode, parsed.nodeIds)).toBe("CNT_ACME_CLI");

    const edgePaths = Array.from(svg.querySelectorAll('path[data-edge="true"]'));
    expect(matchSvgEdgeEndpoints(edgePaths[1], parsed.nodeIds, parsed.edges, 1)).toEqual({
      source: "CNT_ACME_CLI",
      target: "CNT_ACME_CORE",
    });
    expect(matchSvgEdgeEndpoints(edgePaths[3], parsed.nodeIds, parsed.edges, 3)).toEqual({
      source: "CNT_ACME_CORE",
      target: "EXT_SQLITE",
    });
  });

  test("applies all / incoming / outgoing connection highlight states and restores cleanly on clear", () => {
    const parsed = parseMermaidEdges(SAMPLE_L2_MERMAID);
    const svg = createSvgElement(MOCK_SVG);

    // Focus CNT_ACME_CORE with direction='all' (2 incoming: CLI & PORTAL; 1 outgoing: EXT_SQLITE; PER_ARCHITECT dimmed)
    const allRes = applyC4ConnectionHighlight(svg, {
      selectedNodeId: "CNT_ACME_CORE",
      direction: "all",
      parsedEdges: parsed.edges,
      knownNodeIds: parsed.nodeIds,
    });
    expect(allRes.incomingCount).toBe(2);
    expect(allRes.outgoingCount).toBe(1);
    expect(svg.querySelector("#flowchart-CNT_ACME_CORE-3")!.getAttribute("data-c4-highlight")).toBe("selected");
    expect(svg.querySelector("#flowchart-CNT_ACME_CLI-1")!.getAttribute("data-c4-highlight")).toBe("incoming");
    expect(svg.querySelector("#flowchart-CNT_ACME_PORTAL-2")!.getAttribute("data-c4-highlight")).toBe("incoming");
    expect(svg.querySelector("#flowchart-EXT_SQLITE-4")!.getAttribute("data-c4-highlight")).toBe("outgoing");
    expect(svg.querySelector("#flowchart-PER_ARCHITECT-0")!.getAttribute("data-c4-highlight")).toBe("dimmed");

    const edges = Array.from(svg.querySelectorAll('path[data-edge="true"]'));
    const labels = Array.from(svg.querySelectorAll(".edgeLabel"));
    expect(edges[0].getAttribute("data-c4-edge-state")).toBe("dimmed");
    expect(edges[1].getAttribute("data-c4-edge-state")).toBe("incoming");
    expect(edges[2].getAttribute("data-c4-edge-state")).toBe("incoming");
    expect(edges[3].getAttribute("data-c4-edge-state")).toBe("outgoing");
    expect(labels[0].classList.contains("c4-edge-label-dimmed")).toBe(true);
    expect(labels[1].classList.contains("c4-edge-label-connected")).toBe(true);
    expect(labels[3].classList.contains("c4-edge-label-connected")).toBe(true);

    // Direction='outgoing' dims incoming neighbors and incoming edges
    applyC4ConnectionHighlight(svg, {
      selectedNodeId: "CNT_ACME_CORE",
      direction: "outgoing",
      parsedEdges: parsed.edges,
      knownNodeIds: parsed.nodeIds,
    });
    expect(svg.querySelector("#flowchart-CNT_ACME_CLI-1")!.getAttribute("data-c4-highlight")).toBe("dimmed");
    expect(svg.querySelector("#flowchart-EXT_SQLITE-4")!.getAttribute("data-c4-highlight")).toBe("outgoing");
    expect(edges[1].getAttribute("data-c4-edge-state")).toBe("dimmed");
    expect(edges[3].getAttribute("data-c4-edge-state")).toBe("outgoing");

    // Direction='incoming' dims outgoing neighbor and outgoing edge
    applyC4ConnectionHighlight(svg, {
      selectedNodeId: "CNT_ACME_CORE",
      direction: "incoming",
      parsedEdges: parsed.edges,
      knownNodeIds: parsed.nodeIds,
    });
    expect(svg.querySelector("#flowchart-CNT_ACME_CLI-1")!.getAttribute("data-c4-highlight")).toBe("incoming");
    expect(svg.querySelector("#flowchart-EXT_SQLITE-4")!.getAttribute("data-c4-highlight")).toBe("dimmed");
    expect(edges[1].getAttribute("data-c4-edge-state")).toBe("incoming");
    expect(edges[3].getAttribute("data-c4-edge-state")).toBe("dimmed");

    // Clearing restores all highlight attributes/classes cleanly
    const cleared = applyC4ConnectionHighlight(svg, {
      selectedNodeId: null,
      direction: "all",
      parsedEdges: parsed.edges,
      knownNodeIds: parsed.nodeIds,
    });
    expect(cleared.selectedNodeId).toBeNull();
    expect(svg.querySelectorAll("[data-c4-highlight], [data-c4-edge-state]")).toHaveLength(0);

    // Blast radius edge helper highlights edges between impacted hops and restores cleanly
    applyC4BlastRadiusEdges(svg, {
      impactedNodeIds: new Set(["CNT_ACME_CLI", "CNT_ACME_CORE"]),
      parsedEdges: parsed.edges,
      knownNodeIds: parsed.nodeIds,
    });
    expect(edges[1].getAttribute("data-c4-edge-state")).toBe("outgoing");
    expect(edges[0].getAttribute("data-c4-edge-state")).toBe("dimmed");
    restoreC4SvgStyles(svg);
    expect(svg.querySelectorAll("[data-c4-edge-state]")).toHaveLength(0);
    // Null SVG safety
    expect(applyC4ConnectionHighlight(null, {
      selectedNodeId: "CNT_ACME_CORE",
      direction: "all",
      parsedEdges: parsed.edges,
      knownNodeIds: parsed.nodeIds,
    }).incomingCount).toBe(0);
  });

  test("computeFullPageZoom guarantees readable >= 1.0x up to 1.5x zoom with invalid-size fallback", () => {
    // Huge diagram: optimalScale < 1.0 still opens at 1.0x (never cramped 0.35x)
    expect(computeFullPageZoom({ width: 3200, height: 1800 }, { width: 1280, height: 800 })).toBe(1.0);
    // Compact diagram: zooms in comfortably up to 1.5x cap
    expect(computeFullPageZoom({ width: 400, height: 250 }, { width: 1440, height: 900 })).toBe(1.5);
    // Medium diagram: intermediate scale between 1.0 and 1.5
    const mid = computeFullPageZoom({ width: 1000, height: 600 }, { width: 1400, height: 900 });
    expect(mid).toBeGreaterThanOrEqual(1.0);
    expect(mid).toBeLessThanOrEqual(1.5);
    // Invalid/zero dimensions fall back cleanly
    expect(computeFullPageZoom({ width: 0, height: 0 }, { width: 1200, height: 800 })).toBe(1.15);
    // Centering helper returns deterministic offset
    expect(computeCenterPanForNode({ width: 800, height: 400 }, { x: 600, y: 100, width: 100, height: 100 }, 1.2)).toEqual({
      x: -300,
      y: 60,
    });
  });

  test("ArchitectureView promotes #c4DiagramContainer in-place into z-[45] Full Page dialog and highlights connections", async () => {
    const data = makePortalData({
      overview: {
        system_id: "SYS-ACME",
        system_title: "Acme Platform",
        total_specs: 3,
        valid_specs: 3,
        domains_count: 1,
        capabilities_count: 1,
        personas_count: 1,
        components_count: 3,
      },
      personas: [
        {
          id: "PER-ARCHITECT",
          title: "Software Architect",
          role: "Architect",
          archetype: "human_architect",
        },
      ],
      components: [
        {
          id: "CNT-ACME-CLI",
          title: "Acme CLI",
          container_type: "cli_app",
          runtime: "Python",
          tier: "tier_presentation",
          tier_name: "Presentation",
          source_path: "src/acme/cli",
          internal_components: [],
          dependencies: { internal_containers: ["CNT-ACME-CORE"], external_services: [] },
          contracts: { provides: [], consumes: [] },
        },
        {
          id: "CNT-ACME-PORTAL",
          title: "Living Web Portal",
          container_type: "web_app",
          runtime: "React",
          tier: "tier_presentation",
          tier_name: "Presentation",
          source_path: "src/acme/portal",
          internal_components: [],
          dependencies: { internal_containers: ["CNT-ACME-CORE"], external_services: [] },
          contracts: { provides: [], consumes: [] },
        },
        {
          id: "CNT-ACME-CORE",
          title: "Acme Core Engine",
          container_type: "library",
          runtime: "Python",
          tier: "tier_core",
          tier_name: "Core",
          source_path: "src/acme/core",
          internal_components: [],
          dependencies: { internal_containers: [], external_services: [] },
          contracts: { provides: [], consumes: [] },
        },
      ],
      diagrams: {
        c4_context: SAMPLE_L2_MERMAID,
        c4_containers: SAMPLE_L2_MERMAID,
        c4_components: {},
      },
      edges: [
        { source: "CNT-ACME-CLI", target: "CNT-ACME-CORE", type: "depends_on" },
        { source: "CNT-ACME-PORTAL", target: "CNT-ACME-CORE", type: "depends_on" },
      ],
    });

    const labelIndex = buildEntityLabelIndex(data);
    await mountElement(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(ArchitectureView, { data })
      )
    );
    await flushUi();

    // Switch to Level 2 Containers
    const btnL2 = document.getElementById("btnC4Level2")!;
    await React.act(async () => {
      btnL2.click();
    });
    await flushUi();

    // Enter Full Page mode
    const btnFullPage = document.getElementById("btnC4FullPage")!;
    expect(btnFullPage).not.toBeNull();
    await React.act(async () => {
      btnFullPage.click();
    });
    const stage = document.getElementById("c4DiagramStage")!;
    expect(stage.getAttribute("role")).toBe("dialog");
    expect(stage.getAttribute("aria-modal")).toBe("true");
    expect(stage.className).toContain("z-[45]");
    expect(document.body.style.overflow).toBe("hidden");

    // Highlight CNT_ACME_CORE via #c4HighlightSelect
    const select = document.getElementById("c4HighlightSelect") as HTMLSelectElement;
    expect(select).not.toBeNull();
    await React.act(async () => {
      const nativeSetter = Object.getOwnPropertyDescriptor(
        HTMLSelectElement.prototype,
        "value"
      )?.set;
      nativeSetter?.call(select, "CNT_ACME_CORE");
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const pill = document.querySelector('[data-c4-connection-pill="true"]');
    expect(pill).not.toBeNull();
    expect(pill!.textContent).toContain("Acme Core Engine");
    expect(pill!.textContent).toContain("2 incoming");
    expect(pill!.textContent).toContain("1 outgoing");

    // Escape closes full-page stage cleanly
    await React.act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });
    expect(stage.getAttribute("role")).toBeNull();
    expect(document.body.style.overflow).toBe("");
  });

  test("parseMermaidEdges & matchSvgEdgeEndpoints handle apostrophes, quoted pipes, hex-color semicolons, &amp; entities, compact arrows, B&C splits, and prefixed L- IDs", () => {
    const ampParsed = parseMermaidEdges(
      'graph TD\n  CNT_API["API"] -->|"Queries &amp; Stores Data"| CNT_DB["DB"]\n',
    );
    expect(ampParsed.edges).toEqual([
      { source: "CNT_API", target: "CNT_DB", label: "Queries &amp; Stores Data" },
    ]);
    expect(ampParsed.nodeIds.has("Stores")).toBe(false);

    const apostropheParsed = parseMermaidEdges("graph TD\n  A[User's App] --> B[API]; B --> C[DB]");
    expect(apostropheParsed.edges).toEqual([
      { source: "A", target: "B" },
      { source: "B", target: "C" },
    ]);
    expect(Array.from(apostropheParsed.nodeIds).sort()).toEqual(["A", "B", "C"]);

    const pipeParsed = parseMermaidEdges(
      [
        "graph TD",
        '  CNT_WEB -->|"REST HTTP • Auth | Billing API"| CNT_API',
        '  CNT_API ==>|"gRPC | Protobuf | v2"| CNT_LEDGER',
        '  CNT_API -.->|"Async | Events"| CNT_BUS',
        "  PER_USER -->|Interacts With| CNT_WEB",
      ].join("\n"),
    );
    expect(pipeParsed.edges).toEqual([
      { source: "CNT_WEB", target: "CNT_API", label: "REST HTTP • Auth | Billing API" },
      { source: "CNT_API", target: "CNT_LEDGER", label: "gRPC | Protobuf | v2" },
      { source: "CNT_API", target: "CNT_BUS", label: "Async | Events" },
      { source: "PER_USER", target: "CNT_WEB", label: "Interacts With" },
    ]);
    expect(pipeParsed.nodeIds.has("Billing")).toBe(false);
    expect(pipeParsed.nodeIds.has("Protobuf")).toBe(false);
    expect(pipeParsed.nodeIds.has("Events")).toBe(false);

    expect(parseMermaidEdges("graph TD\n  A --> B --> C").edges).toEqual([
      { source: "A", target: "B" },
      { source: "B", target: "C" },
    ]);
    expect(parseMermaidEdges("graph TD\n  A[[Sub]] --> B").edges).toEqual([
      { source: "A", target: "B" },
    ]);
    expect(parseMermaidEdges('graph TD\n  A["API [v2]"] --> B').edges).toEqual([
      { source: "A", target: "B" },
    ]);
    expect(parseMermaidEdges("graph TD\n  style A fill:#000; A --> B").edges).toEqual([
      { source: "A", target: "B" },
    ]);
    expect(parseMermaidEdges("graph TD\n  A[foo]; style A fill:#000; A --> B").edges).toEqual([
      { source: "A", target: "B" },
    ]);

    const compact = parseMermaidEdges(
      [
        "graph TD",
        "  A-->B",
        "  CNT-API-->CNT-DB",
        "  A-.->B",
        '  A-->|"calls"|B',
        "  X-->Y-->Z",
        '  P-- "uses" -->Q',
        '  R-. "async" .->S',
        "  T:::cls-->U",
      ].join("\n"),
    );
    expect(compact.edges).toEqual([
      { source: "A", target: "B" },
      { source: "CNT-API", target: "CNT-DB" },
      { source: "A", target: "B" },
      { source: "A", target: "B", label: "calls" },
      { source: "X", target: "Y" },
      { source: "Y", target: "Z" },
      { source: "P", target: "Q", label: "uses" },
      { source: "R", target: "S", label: "async" },
      { source: "T", target: "U" },
    ]);

    expect(
      parseMermaidEdges("graph TD\n  A --> B&C; C --> D\n  E[Foo &amp; Bar]; E --> F").edges,
    ).toEqual([
      { source: "A", target: "B" },
      { source: "C", target: "D" },
      { source: "E", target: "F" },
    ]);

    const svgEdge = document.createElementNS("http://www.w3.org/2000/svg", "path");
    svgEdge.setAttribute("data-id", "mermaid-1-L-CNT_CLI-CNT_CORE-0");
    expect(
      matchSvgEdgeEndpoints(
        svgEdge,
        new Set(["CNT_CLI", "CNT_CORE"]),
        [{ source: "CNT_CLI", target: "CNT_CORE" }],
        -1,
      ),
    ).toEqual({ source: "CNT_CLI", target: "CNT_CORE" });

    svgEdge.setAttribute("data-id", "dia-L-API-L-CACHE-0");
    expect(
      matchSvgEdgeEndpoints(
        svgEdge,
        new Set(["API", "L-CACHE"]),
        [{ source: "API", target: "L-CACHE" }],
        -1,
      ),
    ).toEqual({ source: "API", target: "L-CACHE" });

    svgEdge.setAttribute("data-id", "mermaid-L-9-L-API-DB-0");
    expect(
      matchSvgEdgeEndpoints(svgEdge, new Set(["API", "DB"]), [{ source: "API", target: "DB" }], -1),
    ).toEqual({ source: "API", target: "DB" });
  });

  test("resolveC4DiagramNode, extractMermaidNodeCoreId, resolveSvgNodeId, and extractContainerDepIds prioritize exact IDs, guard Persona/External nodes, and handle Mermaid v12 prefixes", () => {
    expect(
      extractContainerDepIds(["CNT-AUTH", { container: "CNT-BILLING" }, { id: "CNT-CACHE" }]),
    ).toEqual(["CNT-AUTH", "CNT-BILLING", "CNT-CACHE"]);

    const data = makePortalData({
      overview: { system_id: "SYS-ACME", system_title: "Acme Platform" },
      personas: [
        { id: "PER-API-ADMIN", title: "API Administrator", role: "Operator", archetype: "operator" },
        { id: "PER-SYS-ADMIN", title: "Sys Admin", role: "Admin", archetype: "admin" },
        { id: "PER-DEV", title: "Acme Platform Engineer", role: "Billing Service Operator", archetype: "operator" },
      ],
      components: [
        {
          id: "CNT-API",
          title: "API",
          container_type: "service",
          runtime: "Python",
          source_path: "src/api",
          internal_components: [
            { id: "CMP-AUTH", title: "Auth", responsibility: "Core auth primitives." },
            { id: "CMP-AUTH-JWT", title: "Auth JWT", responsibility: "Signs JWT bearer tokens." },
          ],
          dependencies: { internal_containers: ["CNT-API-GATEWAY"], external_services: [] },
          contracts: { provides: ["CTR-API-HTTP"], consumes: [] },
        },
        {
          id: "CNT-API-GATEWAY",
          title: "API Gateway",
          container_type: "gateway",
          runtime: "Go",
          source_path: "src/gw",
          internal_components: [],
          dependencies: {},
          contracts: { provides: [], consumes: ["CTR-API-HTTP"] },
        },
      ],
      contracts: [
        {
          id: "CTR-API-HTTP",
          title: "Public HTTP Interface",
          protocol: "rest_http",
          container: "CNT-API",
          specification_file: "openapi.yaml",
        },
      ],
    });

    // Prefix collision avoidance: CNT_API_GATEWAY must not match CNT-API, PER_SYS_ADMIN must not match SYS
    const gwMatch = resolveC4DiagramNode(
      { nodeId: "flowchart-CNT_API_GATEWAY-12", text: "API GatewayService" },
      data,
      { level: 2 },
    );
    expect(gwMatch).toMatchObject({ kind: "container", entityId: "CNT-API-GATEWAY" });
    expect(resolveC4DiagramNode({ nodeId: "PER_SYS_ADMIN" }, data)).toMatchObject({
      kind: "persona",
      entityId: "PER-SYS-ADMIN",
    });
    expect(
      resolveC4DiagramNode({ nodeId: "flowchart-PER_SYS_ADMIN-4", text: "PER-SYS-ADMIN" }, data, { level: 1 }),
    ).toBeNull();

    // Persona / External / Actor nodes whose text overlaps container or system titles must stay null
    for (const [nodeId, text, level] of [
      ["flowchart-PER_API_ADMIN-0", "API Administrator", 2],
      ["flowchart-EXT_API_STORE-3", "API Store", 2],
      ["flowchart-ACTOR_USERS-1", "API Users", 2],
      ["flowchart-PER_ACME_ADMIN-1", "Acme Platform Operator", 1],
      ["flowchart-EXT_1-2", "Acme Platform Backup", 1],
      ["eidos-mermaid-c4-1-flowchart-PER_DEV-0", "Acme Platform Engineer", 1],
      ["eidos-mermaid-c4-1-flowchart-PER_DEV-0", "API Operator", 2],
    ] as const) {
      expect(resolveC4DiagramNode({ nodeId, text }, data, { level })).toBeNull();
    }

    expect(resolveC4DiagramNode({ nodeId: "flowchart-SYS-0", text: "Acme Platform" }, data, { level: 1 })?.kind).toBe("system");

    // Level 3 exact ID match & longest-title text fallback
    expect(
      resolveC4DiagramNode(
        { nodeId: "flowchart-mod_CMP_AUTH_JWT-7", text: "Auth JWT\nSigns JWT bearer tokens." },
        data,
        { level: 3, selectedContainerId: "CNT-API" },
      ),
    ).toMatchObject({ kind: "subcomponent", entityId: "CMP-AUTH-JWT" });
    expect(
      resolveC4DiagramNode({ nodeId: "", text: "Auth JWT\nSigns tokens" }, data, {
        level: 3,
        selectedContainerId: "CNT-API",
      }),
    ).toMatchObject({ kind: "subcomponent", entityId: "CMP-AUTH-JWT" });

    // Mermaid v12 <uniqueId>-flowchart-* IDs & non-greedy `-flowchart-` strip
    expect(extractMermaidNodeCoreId("eidos-mermaid-c4-1-flowchart-peer_CNT_API_GATEWAY-2")).toBe(
      "peer_CNT_API_GATEWAY",
    );
    expect(extractMermaidNodeCoreId("eidos-mermaid-c4-12-flowchart-ctr_CTR_API_HTTP-5")).toBe(
      "ctr_CTR_API_HTTP",
    );
    expect(extractMermaidNodeCoreId("eidos-mermaid-c4-1-flowchart-my-flowchart-node-0")).toBe(
      "my-flowchart-node",
    );
    expect(extractMermaidNodeCoreId("flowchart-my-flowchart-node-0")).toBe("my-flowchart-node");

    expect(
      resolveC4DiagramNode(
        { nodeId: "eidos-mermaid-c4-1-flowchart-peer_CNT_API_GATEWAY-2", text: "API Gateway" },
        data,
        { level: 3, selectedContainerId: "CNT-API" },
      ),
    ).toMatchObject({ kind: "container", entityId: "CNT-API-GATEWAY", isPeer: true });
    expect(
      resolveC4DiagramNode(
        { nodeId: "eidos-mermaid-c4-1-flowchart-ctr_CTR_API_HTTP-3", text: "Public HTTP Interface" },
        data,
        { level: 3, selectedContainerId: "CNT-API" },
      ),
    ).toMatchObject({ kind: "contract", entityId: "CTR-API-HTTP" });

    const svg = createSvgElement(
      '<svg><g class="node" id="eidos-mermaid-c4-1-flowchart-my-flowchart-node-0"><rect /></g><g class="node" id="flowchart-my-flowchart-node-0"><rect /></g><g class="node" id="my-flowchart-node"><rect /></g></svg>',
    );
    const nodes = Array.from(svg.querySelectorAll("g.node"));
    const known = new Set(["my-flowchart-node"]);
    expect(resolveSvgNodeId(nodes[0], known)).toBe("my-flowchart-node");
    expect(resolveSvgNodeId(nodes[0], new Set())).toBe("my-flowchart-node");
    expect(resolveSvgNodeId(nodes[1], known)).toBe("my-flowchart-node");
    expect(resolveSvgNodeId(nodes[1], new Set())).toBe("my-flowchart-node");
    expect(resolveSvgNodeId(nodes[2], known)).toBe("my-flowchart-node");
  });

  test("computeBlastRadiusReport excludes hop1 from hop2 on cycles and buildHighlightOptions decodes entities & guards hyphenated node boundaries", () => {
    const report = computeBlastRadiusReport("TARGET", [
      { source: "TARGET", target: "A", type: "depends_on" },
      { source: "A", target: "B", type: "depends_on" },
      { source: "B", target: "TARGET", type: "depends_on" },
    ]);
    expect(report).not.toBeNull();
    expect(Array.from(report!.hop1).sort()).toEqual(["A", "B"]);
    expect(report!.hop2.size).toBe(0);

    const data = makePortalData();
    const diagram = [
      "flowchart LR",
      `  ACTOR_USERS["<div style='padding:6px 10px;'><b>System Users &amp; Clients</b><br/><i>Primary Users</i></div>"]:::actor`,
      `  EXT_1["<div style='padding:6px;'><b>Auth0 &amp; Okta (OAuth2)</b><br/><i>OIDC</i></div>"]:::external`,
      '  NODE_BAD["Bad &#99999999; and &#x110000; ok &#65;"]',
      '  EXT-API["External API"] --> API["Core API"]',
    ].join("\n");
    const opts = buildHighlightOptions(
      ["ACTOR_USERS", "EXT_1", "NODE_BAD", "API", "EXT-API"],
      diagram,
      data,
    );
    const byId = Object.fromEntries(opts.map((o) => [o.nodeId, o.label]));
    expect(byId.ACTOR_USERS).toBe("System Users & Clients");
    expect(byId.EXT_1).toBe("Auth0 & Okta (OAuth2)");
    expect(byId.NODE_BAD).toBe("Bad &#99999999; and &#x110000; ok A");
    expect(byId.API).toBe("Core API");
    expect(byId["EXT-API"]).toBe("External API");
  });

  test("getSvgNodeBoxInRootSpace accounts for node/ancestor transforms, viewBox minX/minY, CTM, and centers Full-Page C4 view", async () => {
    const svgEl = createSvgElement(`<svg viewBox="-8 -8 816 416">
      <g class="root" transform="translate(20, 10)">
        <g class="node" id="flowchart-CNT_GW-1" transform="translate(630, 310)">
          <rect x="-50" y="-30" width="100" height="60" />
        </g>
      </g>
    </svg>`) as SVGSVGElement;
    const nodeEl = svgEl.querySelector("#flowchart-CNT_GW-1") as SVGGraphicsElement;
    nodeEl.getBBox = () => ({ x: -50, y: -30, width: 100, height: 60 } as DOMRect);

    const box = getSvgNodeBoxInRootSpace(svgEl, nodeEl);
    expect(box).toEqual({ x: 608, y: 298, width: 100, height: 60 });
    expect(computeCenterPanForNode({ width: 816, height: 416 }, box!, 1.2)).toEqual({
      x: -300,
      y: -144,
    });

    svgEl.getScreenCTM = () => ({ a: 2, b: 0, c: 0, d: 2, e: 116, f: 66 } as DOMMatrix);
    nodeEl.getScreenCTM = () =>
      ({ a: 2, b: 0, c: 0, d: 2, e: 116 + 2 * 650, f: 66 + 2 * 320 } as DOMMatrix);
    expect(getSvgNodeBoxInRootSpace(svgEl, nodeEl)).toEqual({ x: 608, y: 298, width: 100, height: 60 });

    customRenderMermaidSvg = () => ({
      svg: `<svg viewBox="0 0 800 400">
        <g class="nodes">
          <g class="node" id="flowchart-CNT_API-0" data-id="CNT_API" transform="translate(150, 100)">
            <rect x="-50" y="-30" width="100" height="60" />
          </g>
          <g class="node" id="flowchart-CNT_API_GATEWAY-1" data-id="CNT_API_GATEWAY" transform="translate(650, 320)">
            <rect x="-50" y="-30" width="100" height="60" />
          </g>
        </g>
      </svg>`,
    });

    const data = makePortalData({
      overview: { system_id: "SYS-ACME", system_title: "Acme Platform", components_count: 2 },
      components: [
        {
          id: "CNT-API",
          title: "API",
          container_type: "service",
          runtime: "Python",
          source_path: "src/api",
          internal_components: [],
          dependencies: { internal_containers: ["CNT-API-GATEWAY"] },
          contracts: {},
        },
        {
          id: "CNT-API-GATEWAY",
          title: "API Gateway",
          container_type: "gateway",
          runtime: "Go",
          source_path: "src/gw",
          internal_components: [],
          dependencies: {},
          contracts: {},
        },
      ],
      diagrams: {
        c4_context: "graph TD\n  SYS[Acme Platform]",
        c4_containers: 'graph TD\n  CNT_API["API"] -->|"Calls"| CNT_API_GATEWAY["API Gateway"]',
        c4_components: {},
      },
      edges: [{ source: "CNT-API", target: "CNT-API-GATEWAY", type: "depends_on" }],
    });

    await mountElement(
      React.createElement(EntityLabelProvider, { data }, React.createElement(ArchitectureView, { data })),
    );
    await waitUi(30);

    await React.act(async () => {
      document.getElementById("btnC4Level2")!.click();
    });
    await waitUi(30);

    const select = document.getElementById("c4HighlightSelect") as HTMLSelectElement;
    await React.act(async () => {
      setSelectValue(select, "CNT_API_GATEWAY");
    });

    await React.act(async () => {
      document.getElementById("btnC4FullPage")!.click();
    });
    await waitUi(60);

    const transform = document.getElementById("c4ActiveDiagram")!.style.transform;
    const trMatch = /translate\((-?\d+(?:\.\d+)?)px,\s*(-?\d+(?:\.\d+)?)px\)/.exec(transform);
    expect(trMatch).not.toBeNull();
    expect(Number(trMatch![1])).toBeLessThan(0);
    expect(Number(trMatch![2])).toBeLessThan(0);
  });

  test("Real Mermaid v12 SVG: connection highlight, blast radius, cluster/edge exclusion, and Level 3 peer/contract click", async () => {
    const restorePolyfills = installMermaidJsdomPolyfills();
    try {
      const mermaid = (await import("mermaid")).default;
      mermaid.initialize({ startOnLoad: false, layout: "dagre", securityLevel: "strict" });

      const l2Source = `graph TD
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
      const l3Source = `graph TD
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

      const renderedL2 = await mermaid.render("eidos-mermaid-c4-101", l2Source);
      const renderedL3 = await mermaid.render("eidos-mermaid-c4-102", l3Source);

      const l2Svg = createSvgElement(renderedL2.svg);
      const parsedL2 = parseMermaidEdges(l2Source);

      expect(l2Svg.querySelectorAll("span.edgeLabel").length).toBeGreaterThanOrEqual(2);
      expect(l2Svg.querySelectorAll(".edgeLabels > g.edgeLabel g.label[data-id]").length).toBe(2);

      const hl = applyC4ConnectionHighlight(l2Svg, {
        selectedNodeId: "CNT_CORE",
        direction: "all",
        parsedEdges: parsedL2.edges,
        knownNodeIds: parsedL2.nodeIds,
      });
      expect(hl.incomingCount).toBe(1);
      expect(hl.outgoingCount).toBe(0);

      l2Svg.querySelectorAll("span.edgeLabel").forEach((span) => {
        expect(span.getAttribute("data-c4-edge-state")).toBeNull();
        expect(span.classList.contains("c4-edge-label-dimmed")).toBe(false);
        expect(span.classList.contains("c4-edge-label-connected")).toBe(false);
      });

      const gEdgeLabels = Array.from(l2Svg.querySelectorAll(".edgeLabels > g.edgeLabel"));
      expect(gEdgeLabels).toHaveLength(2);
      const labelStateById = new Map(
        gEdgeLabels.map((el) => [
          el.querySelector("g.label[data-id]")?.getAttribute("data-id") || "",
          el.getAttribute("data-c4-edge-state"),
        ]),
      );
      expect(labelStateById.get("L_PER_DEV_CNT_BILLING_0")).toBe("dimmed");
      expect(labelStateById.get("L_CNT_BILLING_CNT_CORE_0")).toBe("incoming");

      // Reorder edgeLabels in DOM to verify applyC4BlastRadiusEdges resolves by child g.label[data-id]
      l2Svg.querySelector(".edgeLabels")!.appendChild(gEdgeLabels[0]);
      applyC4BlastRadiusEdges(l2Svg, {
        impactedNodeIds: new Set(["CNT_BILLING", "CNT_CORE"]),
        parsedEdges: parsedL2.edges,
        knownNodeIds: parsedL2.nodeIds,
      });
      const blastLabelStateById = new Map(
        Array.from(l2Svg.querySelectorAll(".edgeLabels > g.edgeLabel")).map((el) => [
          el.querySelector("g.label[data-id]")?.getAttribute("data-id") || "",
          el.getAttribute("data-c4-edge-state"),
        ]),
      );
      expect(blastLabelStateById.get("L_CNT_BILLING_CNT_CORE_0")).toBe("outgoing");
      expect(blastLabelStateById.get("L_PER_DEV_CNT_BILLING_0")).toBe("dimmed");

      // Mount ArchitectureView with real Mermaid v12 SVGs
      customRenderMermaidSvg = (_id, rawCode) =>
        rawCode.includes("mod_CMP_LEDGER") ? { svg: renderedL3.svg } : { svg: renderedL2.svg };

      const data = makePortalData({
        overview: { system_id: "SYS-ACME", system_title: "Acme Platform", components_count: 2 },
        personas: [
          { id: "PER-DEV", title: "Acme Platform Engineer", role: "Operator", archetype: "operator" },
        ],
        components: [
          {
            id: "CNT-BILLING",
            title: "Billing Service",
            container_type: "service",
            runtime: "Python",
            source_path: "src/billing",
            internal_components: [
              { id: "CMP-LEDGER", title: "Ledger Engine", responsibility: "Records ledger mutations." },
              { id: "CMP-ROUTER", title: "Payment Router", responsibility: "Routes webhooks." },
            ],
            dependencies: { internal_containers: ["CNT-CORE"] },
            contracts: { provides: ["CTR-ORDERS-API"], consumes: [] },
          },
          {
            id: "CNT-CORE",
            title: "Core Ledger",
            container_type: "library",
            runtime: "Python",
            source_path: "src/core",
            internal_components: [],
            dependencies: {},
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
            description: "## Orders Interface\nPOST /v1/orders",
          },
        ],
        diagrams: {
          c4_context: "graph TD\n  SYS[Acme Platform]\n  PER_DEV[Acme Platform Engineer] ==> SYS",
          c4_containers: l2Source,
          c4_components: {
            "CNT-BILLING": l3Source,
            "CNT-CORE": 'graph TD\n  mod_CNT_CORE_main["Core Ledger"]',
          },
        },
        edges: [
          { source: "CNT-BILLING", target: "CNT-CORE", type: "depends_on" },
          { source: "CMP-LEDGER", target: "CNT-CORE", type: "depends_on" },
          { source: "CMP-ROUTER", target: "CMP-LEDGER", type: "consumes_api" },
        ],
      });

      await mountElement(
        React.createElement(EntityLabelProvider, { data }, React.createElement(ArchitectureView, { data })),
      );
      await waitUi(30);

      await React.act(async () => {
        document.getElementById("btnC4Level2")!.click();
      });
      await waitUi(40);

      const activeDiag = document.getElementById("c4ActiveDiagram")!;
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

      await React.act(async () => {
        l2Clusters[0].dispatchEvent(new MouseEvent("click", { bubbles: true }));
        l2EdgePaths[0].dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(document.getElementById("c4ContainerSelect")).toBeNull();

      const blastSelect = Array.from(document.querySelectorAll("select")).find((sel) =>
        Array.from(sel.options).some((opt) => opt.value === "CMP-LEDGER"),
      ) as HTMLSelectElement;
      expect(blastSelect).toBeDefined();
      await React.act(async () => {
        setSelectValue(blastSelect, "CNT-BILLING");
      });

      activeDiag.querySelectorAll<SVGElement>("g.cluster, path.flowchart-link").forEach((el) => {
        expect(el.classList.contains("blast-radius-dimmed")).toBe(false);
        expect(el.getAttribute("data-blast-hop")).toBeNull();
        expect(el.style.opacity).toBe("");
        expect(el.style.filter).toBe("");
      });
      expect(activeDiag.querySelector('[id*="flowchart-CNT_BILLING-"]')!.getAttribute("data-blast-hop")).toBe("target");
      expect(activeDiag.querySelector('[id*="flowchart-CNT_CORE-"]')!.getAttribute("data-blast-hop")).toBe("1-hop");
      expect(activeDiag.querySelector('[id*="flowchart-PER_DEV-"]')!.getAttribute("data-blast-hop")).toBe("dimmed");

      // Level 3 cluster exclusion, blast radius, and peer/contract click
      await React.act(async () => {
        document.getElementById("btnC4Level3")!.click();
      });
      await waitUi(40);

      const l3Cluster = activeDiag.querySelector("g.cluster")!;
      expect(l3Cluster).not.toBeNull();
      expect(l3Cluster.getAttribute("data-c4-entity")).toBeNull();
      await React.act(async () => {
        l3Cluster.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(document.getElementById("c4InspectorDrawer")).toBeNull();

      const l3BlastSelect = Array.from(document.querySelectorAll("select")).find((sel) =>
        Array.from(sel.options).some((opt) => opt.value === "CMP-LEDGER"),
      ) as HTMLSelectElement;
      await React.act(async () => {
        setSelectValue(l3BlastSelect, "CMP-LEDGER");
      });
      expect(activeDiag.querySelector('[id*="flowchart-mod_CMP_LEDGER-"]')!.getAttribute("data-blast-hop")).toBe("target");
      expect(activeDiag.querySelector('[id*="flowchart-peer_CNT_CORE-"]')!.getAttribute("data-blast-hop")).toBe("1-hop");
      expect(activeDiag.querySelector('[id*="flowchart-mod_CMP_ROUTER-"]')!.getAttribute("data-blast-hop")).toBe("1-hop");
      activeDiag.querySelectorAll<SVGElement>("g.cluster, path.flowchart-link").forEach((el) => {
        expect(el.classList.contains("blast-radius-dimmed")).toBe(false);
        expect(el.getAttribute("data-blast-hop")).toBeNull();
        expect(el.style.opacity).toBe("");
        expect(el.style.filter).toBe("");
      });

      await React.act(async () => {
        setSelectValue(l3BlastSelect, "");
      });

      const ctrNode = activeDiag.querySelector('[id*="flowchart-ctr_CTR_ORDERS_API-"]')!;
      expect(ctrNode.getAttribute("data-c4-entity")).toBe("CTR-ORDERS-API");
      await React.act(async () => {
        ctrNode.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(document.body.textContent).toContain("Orders Interface");
      expect(document.body.textContent).toContain("POST /v1/orders");

      const peerNode = activeDiag.querySelector('[id*="flowchart-peer_CNT_CORE-"]')!;
      expect(peerNode.getAttribute("data-c4-entity")).toBe("CNT-CORE");
      await React.act(async () => {
        peerNode.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect((document.getElementById("c4ContainerSelect") as HTMLSelectElement).value).toBe("CNT-CORE");
    } finally {
      restorePolyfills();
    }
  });

  test("INV-PORTAL-SCHEMA-CONTRACT: C4 node slug parity vectors match Python sanitizer across c4NodeResolver and c4Highlight", () => {
    for (const [rawId, expectedSlug] of C4_NODE_SLUG_PARITY_VECTORS) {
      expect(highlightSanitizeNodeSlug(rawId)).toBe(expectedSlug);
      expect(resolverSanitizeNodeSlug(rawId)).toBe(expectedSlug);
    }

    const adversarialVectors = C4_NODE_SLUG_PARITY_VECTORS.slice(0, 6);
    const c4Data: PortalData = makePortalData({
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

    for (const [rawId, expectedSlug] of adversarialVectors) {
      const resolved = resolveC4DiagramNode({ nodeId: `flowchart-${expectedSlug}-0` }, c4Data, {
        level: 2,
      });
      expect(resolved?.kind).toBe("container");
      expect(resolved?.entityId).toBe(rawId);
    }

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
      parsed,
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

