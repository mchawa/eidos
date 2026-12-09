// @vitest-environment jsdom
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { delimiter, resolve } from "node:path";
import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";
import mermaid from "mermaid";
import { ArchitectureView, resolveC4DiagramNode } from "@/components/views/ArchitectureView";
import { BusinessView, matchesEntityRef } from "@/components/views/BusinessView";
import { CatalogView } from "@/components/views/CatalogView";
import {
  computeCenterPanForNode,
  getSvgNodeBoxInRootSpace,
  parseMermaidEdges,
} from "@/lib/c4Highlight";
import { sanitizeMermaidCode } from "@/lib/mermaid";
import { EntityLabelProvider, buildEntityLabelIndex } from "@/lib/presentation";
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
  const pythonPath = process.env.PYTHONPATH ? `${srcPath}${delimiter}${process.env.PYTHONPATH}` : srcPath;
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

let mockC4Svg = `<svg viewBox="0 0 800 400">
  <g class="nodes">
    <g class="node" id="flowchart-CNT_API-0" data-id="CNT_API" transform="translate(150, 100)">
      <rect x="-50" y="-30" width="100" height="60" />
    </g>
    <g class="node" id="flowchart-CNT_API_GATEWAY-1" data-id="CNT_API_GATEWAY" transform="translate(650, 320)">
      <rect x="-50" y="-30" width="100" height="60" />
    </g>
  </g>
</svg>`;

vi.mock("@/lib/mermaid", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/mermaid")>();
  return {
    ...actual,
    getConfiguredMermaid: async () => ({
      render: async () => ({ svg: mockC4Svg }),
    }),
    renderMermaidSvg: async () => ({ svg: mockC4Svg }),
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

function buildGenericPortalData(): PortalData {
  return {
    overview: {
      system_id: "SYS-ACME",
      system_title: "Acme Platform",
      total_specs: 6,
      valid_specs: 6,
      is_clean: true,
      domains_count: 2,
      capabilities_count: 3,
      policies_count: 2,
      personas_count: 1,
      components_count: 2,
      contracts_count: 1,
      deltas_count: 0,
      invariants_count: 0,
      decisions_count: 0,
    },
    specs: [
      {
        id: "DOM-COMMERCE",
        title: "Commerce Operations",
        type: "product/domain",
        path: "eidos/domains/commerce/domain.adoc",
        status: "active",
        is_valid: true,
        frontmatter: { id: "DOM-COMMERCE", title: "Commerce Operations" },
        body: "= Commerce Operations\n",
      },
      {
        id: "CAP-INVOICE",
        title: "Invoice Export",
        type: "product/capability",
        path: "eidos/domains/commerce/capabilities/invoice.adoc",
        status: "active",
        is_valid: true,
        frontmatter: { id: "CAP-INVOICE", title: "Invoice Export", domain: "DOM-COMMERCE" },
        body: "= Invoice Export\n",
      },
      {
        id: "CAP-REFUND",
        title: "Refund Processing",
        type: "product/capability",
        path: "eidos/domains/commerce/capabilities/refund.adoc",
        status: "beta",
        is_valid: true,
        frontmatter: { id: "CAP-REFUND", title: "Refund Processing", domain: "DOM-COMMERCE" },
        body: "= Refund Processing\n",
      },
      {
        id: "DOM-IDENTITY",
        title: "Identity Access",
        type: "product/domain",
        path: "eidos/domains/identity/domain.adoc",
        status: "active",
        is_valid: true,
        frontmatter: { id: "DOM-IDENTITY", title: "Identity Access" },
        body: "= Identity Access\n",
      },
      {
        id: "CAP-SSO",
        title: "Single Sign-On",
        type: "product/capability",
        path: "eidos/domains/identity/capabilities/sso.adoc",
        status: "active",
        is_valid: true,
        frontmatter: { id: "CAP-SSO", title: "Single Sign-On", domain: "DOM-IDENTITY" },
        body: "= Single Sign-On\n",
      },
    ],
    domains: [
      {
        id: "DOM-COMMERCE",
        title: "Commerce Operations",
        mission: "Handles order settlement and accounting workflows.",
        classification: "core",
        capabilities: ["CAP-INVOICE", "CAP-REFUND"],
        path: "eidos/domains/commerce/domain.adoc",
      },
      {
        id: "DOM-IDENTITY",
        title: "Identity Access",
        mission: "Controls user authentication and tenant sessions.",
        classification: "supporting",
        capabilities: ["CAP-SSO"],
        path: "eidos/domains/identity/domain.adoc",
      },
    ],
    capabilities: [
      {
        id: "CAP-INVOICE",
        title: "Invoice Export",
        domain: "DOM-COMMERCE",
        summary: "Generates downloadable PDF statements for enterprise accounts.",
        status: "active",
        business: { policies: [] },
      },
      {
        id: "CAP-REFUND",
        title: "Refund Processing",
        domain: "DOM-COMMERCE",
        summary: "Issues partial or full charge reversals.",
        status: "beta",
        business: { policies: [] },
      },
      {
        id: "CAP-SSO",
        title: "Single Sign-On",
        domain: "DOM-IDENTITY",
        summary: "Federated SAML and OIDC enterprise sign-in.",
        status: "active",
        business: { policies: ["POL-AUTH-SESSION"] },
      },
    ],
    policies: [
      {
        id: "POL-AUTH",
        title: "Core Auth Policy",
        category: "security",
        severity: "blocking",
        path: "eidos/policies/pol-auth.adoc",
        invariants: [],
      },
      {
        id: "POL-AUTH-SESSION",
        title: "Session Timeout Policy",
        category: "security",
        severity: "blocking",
        path: "eidos/policies/pol-auth-session.adoc",
        invariants: [],
      },
    ],
    personas: [
      {
        id: "PER-API-ADMIN",
        title: "API Administrator",
        role: "Platform Operator",
        archetype: "operator",
      },
    ],
    components: [
      {
        id: "CNT-API",
        title: "API",
        status: "active",
        container_type: "service",
        runtime: "Python 3.12",
        tier: "tier_service",
        tier_name: "Service Layer",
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
        status: "active",
        container_type: "gateway",
        runtime: "Go",
        tier: "tier_presentation",
        tier_name: "Presentation Layer",
        source_path: "src/gateway",
        internal_components: [],
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: [], consumes: ["CTR-API-HTTP"] },
      },
    ],
    contracts: [
      {
        id: "CTR-API-HTTP",
        title: "Public HTTP Interface",
        status: "active",
        protocol: "rest_http",
        container: "CNT-API",
      },
    ],
    decisions: [],
    invariants: [],
    deltas: { proposed: [], in_review: [], approved: [], applied: [] },
    explorations: [],
    design_systems: [],
    clients: [],
    screens: [],
    ui_components: [],
    flows: [],
    diagrams: {
      c4_context: "graph TD\n  SYS[Acme Platform]",
      c4_containers: 'graph TD\n  CNT_API["API"] -->|"Calls"| CNT_API_GATEWAY["API Gateway"]',
      c4_components: {
        "CNT-API": "graph TD\n  mod_CMP_AUTH[Auth]\n  mod_CMP_AUTH_JWT[Auth JWT]",
      },
    },
    edges: [{ source: "CNT-API", target: "CNT-API-GATEWAY", rel_type: "depends_on" }],
  } as unknown as PortalData;
}

describe("v0.41 Portal Frontend Regression Suite (Bugs 7.1 - 7.8)", () => {
  test("Bug 7.1: resolveC4DiagramNode prioritizes exact IDs across all candidates and guards Persona/External text fallback", () => {
    const data = buildGenericPortalData();

    // Level 2: exact ID match for CNT-API-GATEWAY must NOT be hijacked by earlier CNT-API ("API")
    const gwMatch = resolveC4DiagramNode(
      { nodeId: "flowchart-CNT_API_GATEWAY-12", text: "API GatewayService" },
      data,
      { level: 2 }
    );
    expect(gwMatch?.kind).toBe("container");
    expect(gwMatch?.entityId).toBe("CNT-API-GATEWAY");

    // Level 2: Persona / External / ACTOR_USERS nodes whose text contains "API" must NEVER resolve to CNT-API
    expect(
      resolveC4DiagramNode(
        { nodeId: "flowchart-PER_API_ADMIN-0", text: "API Administrator" },
        data,
        { level: 2 }
      )
    ).toBeNull();
    expect(
      resolveC4DiagramNode(
        { nodeId: "flowchart-EXT_API_STORE-3", text: "API Store" },
        data,
        { level: 2 }
      )
    ).toBeNull();
    expect(
      resolveC4DiagramNode(
        { nodeId: "flowchart-ACTOR_USERS-1", text: "API Users" },
        data,
        { level: 2 }
      )
    ).toBeNull();

    // Level 1: Persona / External nodes whose text contains sysTitle ("Acme Platform") must NEVER resolve to SYS-ACME
    expect(
      resolveC4DiagramNode(
        { nodeId: "flowchart-PER_ACME_ADMIN-1", text: "Acme Platform Operator" },
        data,
        { level: 1 }
      )
    ).toBeNull();
    expect(
      resolveC4DiagramNode(
        { nodeId: "flowchart-EXT_1-2", text: "Acme Platform Backup" },
        data,
        { level: 1 }
      )
    ).toBeNull();
    expect(
      resolveC4DiagramNode({ nodeId: "flowchart-SYS-0", text: "Acme Platform" }, data, { level: 1 })
        ?.kind
    ).toBe("system");

    // Level 3: exact ID match for CMP-AUTH-JWT must NOT be hijacked by earlier CMP-AUTH ("Auth")
    const jwtMatch = resolveC4DiagramNode(
      { nodeId: "flowchart-mod_CMP_AUTH_JWT-7", text: "Auth JWT\nSigns JWT bearer tokens." },
      data,
      { level: 3, selectedContainerId: "CNT-API" }
    );
    expect(jwtMatch?.kind).toBe("subcomponent");
    expect(jwtMatch?.entityId).toBe("CMP-AUTH-JWT");

    // Level 3: text-only fallback still picks the longest matching title ("Auth JWT" over "Auth")
    const textOnlyJwt = resolveC4DiagramNode(
      { nodeId: "", text: "Auth JWT\nSigns tokens" },
      data,
      { level: 3, selectedContainerId: "CNT-API" }
    );
    expect(textOnlyJwt?.kind).toBe("subcomponent");
    expect(textOnlyJwt?.entityId).toBe("CMP-AUTH-JWT");
  });

  test("Bug 7.2 & 7.5 (e2e Mermaid v12): reserved keywords in screen state/cross-client diagrams and pipes in C4 edges parse cleanly", async () => {
    const pyScript = [
      "import json",
      "from eidos.portal.mermaid import (",
      "  _generate_screen_state_mermaid,",
      "  _extract_or_generate_flow_mermaid,",
      "  _generate_c4_containers_mermaid,",
      ")",
      "state_diag = _generate_screen_state_mermaid(",
      "  'SCR-SETTINGS',",
      "  ['default', 'state', 'note', 'class', 'classDef', 'style', 'click', 'end', 'href', 'scale', '404'],",
      "  [{'from_state': 'default', 'to_state': 'state', 'action': 'open'}, {'from_state': 'state', 'to_state': '404', 'action': 'missing'}],",
      ")",
      "seq_diag = _extract_or_generate_flow_mermaid(",
      "  'FLOW-SYNC',",
      "  'cross_client',",
      "  [{'step': i + 1, 'client': c, 'title': f'Step {i + 1}', 'action': f'Call {c}'} for i, c in enumerate(['Box', 'End', 'Note', 'Loop', 'Alt', 'Par', 'par_over', 'Off', 'sequenceDiagram', 'Actor', 'Title', '404'])],",
      "  '',",
      ")",
      "c4_diag = _generate_c4_containers_mermaid(",
      "  [",
      "    {'id': 'CNT-WEB', 'title': 'Web', 'container_type': 'web_app', 'dependencies': {'internal_containers': ['CNT-API']}, 'contracts': {'provides': [], 'consumes': ['CTR-GW']}},",
      "    {'id': 'CNT-API', 'title': 'API', 'container_type': 'service', 'dependencies': {'internal_containers': []}, 'contracts': {'provides': ['CTR-GW'], 'consumes': []}},",
      "  ],",
      "  contracts=[{'id': 'CTR-GW', 'title': 'Auth | Billing API', 'protocol': 'other', 'custom_protocol': 'gRPC | HTTP'}],",
      ")",
      "print(json.dumps({'state': state_diag, 'seq': seq_diag, 'c4': c4_diag}))",
    ].join("\n");

    const raw = runEidosPython(pyScript);
    const generated = JSON.parse(raw) as { state: string; seq: string; c4: string };

    mermaid.initialize({ startOnLoad: false, securityLevel: "strict", layout: "dagre" });
    await expect(mermaid.parse(generated.state)).resolves.toBeTruthy();
    await expect(mermaid.parse(generated.seq)).resolves.toBeTruthy();
    await expect(mermaid.parse(generated.c4)).resolves.toBeTruthy();
  });

  test("Bug 7.3: getSvgNodeBoxInRootSpace accounts for node/ancestor transforms, viewBox minX/minY, CTM, and centers Full-Page C4 view", async () => {
    // 1. Direct translate(650, 320) with local getBBox centered at (0, 0)
    const wrapper = document.createElement("div");
    wrapper.innerHTML = `<svg viewBox="-8 -8 816 416">
      <g class="root" transform="translate(20, 10)">
        <g class="node" id="flowchart-CNT_GW-1" transform="translate(630, 310)">
          <rect x="-50" y="-30" width="100" height="60" />
        </g>
      </g>
    </svg>`;
    const svgEl = wrapper.querySelector("svg") as SVGSVGElement;
    const nodeEl = wrapper.querySelector("#flowchart-CNT_GW-1") as SVGGraphicsElement;
    nodeEl.getBBox = () => ({ x: -50, y: -30, width: 100, height: 60 } as DOMRect);

    const box = getSvgNodeBoxInRootSpace(svgEl, nodeEl);
    // Cumulative translate = (20+630, 10+310) = (650, 320); local [-50..50, -30..30] -> [600..700, 290..350]
    // Subtract viewBox origin (-8, -8) -> x=608, y=298, width=100, height=60
    expect(box).toEqual({ x: 608, y: 298, width: 100, height: 60 });
    const pan = computeCenterPanForNode({ width: 816, height: 416 }, box!, 1.2);
    // svgCenter=(408, 208), nodeCenter=(658, 328) -> delta=(-250, -120) * 1.2 = (-300, -144)
    expect(pan).toEqual({ x: -300, y: -144 });

    // 2. Native getScreenCTM() path cancels arbitrary CSS scale(2) + screen offset
    svgEl.getScreenCTM = () =>
      ({ a: 2, b: 0, c: 0, d: 2, e: 116, f: 66 } as DOMMatrix);
    nodeEl.getScreenCTM = () =>
      ({ a: 2, b: 0, c: 0, d: 2, e: 116 + 2 * 650, f: 66 + 2 * 320 } as DOMMatrix);
    const ctmBox = getSvgNodeBoxInRootSpace(svgEl, nodeEl);
    expect(ctmBox).toEqual({ x: 608, y: 298, width: 100, height: 60 });

    // 3. Full-Page ArchitectureView integration: centering translated CNT_API_GATEWAY pans negatively (left & up)
    const data = buildGenericPortalData();
    const labelIndex = buildEntityLabelIndex(data);
    await mountElement(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(ArchitectureView, { data })
      )
    );
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });

    // Switch to Level 2 Containers
    const btnL2 = document.getElementById("btnC4Level2")!;
    await React.act(async () => {
      btnL2.click();
    });
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });

    // Select CNT_API_GATEWAY (at translate(650, 320) in 800x400 SVG -> right/bottom of center (400, 200))
    const select = document.getElementById("c4HighlightSelect") as HTMLSelectElement;
    await React.act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
      setter?.call(select, "CNT_API_GATEWAY");
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });

    // Enter Full Page mode and wait for double requestAnimationFrame
    const btnFullPage = document.getElementById("btnC4FullPage")!;
    await React.act(async () => {
      btnFullPage.click();
    });
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 60));
    });

    const activeDiagram = document.getElementById("c4ActiveDiagram")!;
    const transform = activeDiagram.style.transform;
    const trMatch = /translate\((-?\d+(?:\.\d+)?)px,\s*(-?\d+(?:\.\d+)?)px\)/.exec(transform);
    expect(trMatch).not.toBeNull();
    const panX = Number(trMatch![1]);
    const panY = Number(trMatch![2]);
    // Node center (650, 320) is right & below SVG center (400, 200), so pan MUST be negative in both axes!
    expect(panX).toBeLessThan(0);
    expect(panY).toBeLessThan(0);
  });

  test("Bug 7.4: apostrophes in Mermaid node labels do not disable ';' splitting in sanitizeMermaidCode or parseMermaidEdges", () => {
    const xssCode = 'graph TD\n  A[User\'s Profile]; click A "javascript:alert(1)"';
    const clean = sanitizeMermaidCode(xssCode);
    expect(clean).toContain("User's Profile");
    expect(clean).not.toContain("javascript:");
    expect(clean).not.toContain("click A");

    const htmlStyled =
      'graph TD\n  A["<div style=\'padding:8px;color:#fff;\'>User\'s App</div>"] --> B; click A call evil()';
    const cleanHtml = sanitizeMermaidCode(htmlStyled);
    expect(cleanHtml).toContain("style='padding:8px;color:#fff;'");
    expect(cleanHtml).not.toContain("evil()");

    const parsed = parseMermaidEdges("graph TD\n  A[User's App] --> B[API]; B --> C[DB]");
    expect(parsed.edges).toEqual([
      { source: "A", target: "B" },
      { source: "B", target: "C" },
    ]);
    expect(Array.from(parsed.nodeIds).sort()).toEqual(["A", "B", "C"]);
  });

  test("Bug 7.5: parseMermaidEdges handles quoted pipe labels containing '|' without inventing phantom nodes", () => {
    const parsed = parseMermaidEdges(
      [
        "graph TD",
        '  CNT_WEB -->|"REST HTTP • Auth | Billing API"| CNT_API',
        '  CNT_API ==>|"gRPC | Protobuf | v2"| CNT_LEDGER',
        '  CNT_API -.->|"Async | Events"| CNT_BUS',
        "  PER_USER -->|Interacts With| CNT_WEB",
      ].join("\n")
    );
    expect(parsed.edges).toEqual([
      { source: "CNT_WEB", target: "CNT_API", label: "REST HTTP • Auth | Billing API" },
      { source: "CNT_API", target: "CNT_LEDGER", label: "gRPC | Protobuf | v2" },
      { source: "CNT_API", target: "CNT_BUS", label: "Async | Events" },
      { source: "PER_USER", target: "CNT_WEB", label: "Interacts With" },
    ]);
    expect(parsed.nodeIds.has("CNT_API")).toBe(true);
    expect(parsed.nodeIds.has("Billing")).toBe(false);
    expect(parsed.nodeIds.has("Protobuf")).toBe(false);
    expect(parsed.nodeIds.has("Events")).toBe(false);
  });

  test("Bug 7.6: CatalogView subgroup toggles collapse on first click and Collapse All collapses subgroups too", async () => {
    const data = buildGenericPortalData();
    const labelIndex = buildEntityLabelIndex(data);
    const container = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(CatalogView, { data })
      )
    );

    // 1. Reader mode: subgroup "Commerce Operations" starts expanded with child specs visible
    const toggleBtn = container.querySelector(
      'button[aria-label="Toggle Commerce Operations"]'
    ) as HTMLButtonElement | null;
    expect(toggleBtn).not.toBeNull();
    expect(toggleBtn!.getAttribute("aria-expanded")).toBe("true");
    expect(container.textContent).toContain("Invoice Export");

    // First click MUST immediately collapse the subgroup!
    await React.act(async () => {
      toggleBtn!.click();
    });
    expect(toggleBtn!.getAttribute("aria-expanded")).toBe("false");
    const asideTextAfterCollapse = container.querySelector("aside")?.textContent || "";
    expect(asideTextAfterCollapse).not.toContain("Invoice Export");

    // Second click MUST immediately expand it again!
    await React.act(async () => {
      toggleBtn!.click();
    });
    expect(toggleBtn!.getAttribute("aria-expanded")).toBe("true");
    expect(container.querySelector("aside")?.textContent || "").toContain("Invoice Export");

    // 2. Hierarchy table mode: "Collapse All" -> expand branch -> subgroups MUST stay collapsed
    const treeModeBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Tree")
    );
    expect(treeModeBtn).toBeDefined();
    await React.act(async () => {
      treeModeBtn!.click();
    });

    const collapseAllBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Collapse All")
    );
    expect(collapseAllBtn).toBeDefined();
    await React.act(async () => {
      collapseAllBtn!.click();
    });

    // Re-expand ONLY the "Domains & Capabilities" branch
    const domainsBranchBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Domains & Capabilities")
    );
    expect(domainsBranchBtn).toBeDefined();
    await React.act(async () => {
      domainsBranchBtn!.click();
    });

    // Subgroup "Commerce Operations" is visible as a row, but MUST remain collapsed (child specs hidden)
    const tableSubgroupToggle = container.querySelector(
      'button[aria-label="Toggle Commerce Operations"]'
    ) as HTMLButtonElement | null;
    expect(tableSubgroupToggle).not.toBeNull();
    expect(tableSubgroupToggle!.getAttribute("aria-expanded")).toBe("false");
    expect(container.querySelector("#specsTreeGridBody")?.textContent || "").not.toContain(
      "Invoice Export"
    );

    // Clicking the collapsed subgroup toggle ONCE expands it immediately
    await React.act(async () => {
      tableSubgroupToggle!.click();
    });
    expect(tableSubgroupToggle!.getAttribute("aria-expanded")).toBe("true");
    expect(container.querySelector("#specsTreeGridBody")?.textContent || "").toContain(
      "Invoice Export"
    );
  });

  test("Bug 7.7: BusinessView search bar filters domains by matching capability title, id, summary, and status", async () => {
    const data = buildGenericPortalData();
    const labelIndex = buildEntityLabelIndex(data);
    const container = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(BusinessView, { data })
      )
    );

    const searchInput = container.querySelector("#businessSearchInput") as HTMLInputElement;
    expect(searchInput).not.toBeNull();
    const setSearch = async (val: string) => {
      await React.act(async () => {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
        setter?.call(searchInput, val);
        searchInput.dispatchEvent(new Event("input", { bubbles: true }));
      });
    };

    // Search by capability title ("invoice") -> shows DOM-COMMERCE + Invoice Export, hides Refund Processing & DOM-IDENTITY
    await setSearch("invoice");
    const domainsSec = container.querySelector("#businessDomainsSection")!;
    expect(domainsSec.textContent).toContain("Commerce Operations");
    expect(domainsSec.textContent).toContain("Invoice Export");
    expect(domainsSec.textContent).not.toContain("Refund Processing");
    expect(domainsSec.textContent).not.toContain("Identity Access");

    // Search by capability summary ("PDF statements")
    await setSearch("PDF statements");
    expect(domainsSec.textContent).toContain("Invoice Export");
    expect(domainsSec.textContent).not.toContain("Refund Processing");

    // Search by capability status ("beta")
    await setSearch("beta");
    expect(domainsSec.textContent).toContain("Commerce Operations");
    expect(domainsSec.textContent).toContain("Refund Processing");
    expect(domainsSec.textContent).not.toContain("Invoice Export");

    // Search by capability ID ("CAP-SSO")
    await setSearch("CAP-SSO");
    expect(domainsSec.textContent).toContain("Identity Access");
    expect(domainsSec.textContent).toContain("Single Sign-On");
    expect(domainsSec.textContent).not.toContain("Commerce Operations");

    // Search matching the domain itself ("commerce") shows ALL of that domain's capabilities
    await setSearch("commerce");
    expect(domainsSec.textContent).toContain("Invoice Export");
    expect(domainsSec.textContent).toContain("Refund Processing");
  });

  test("Bug 7.8: BusinessView policy-to-capability matching uses token boundaries and never falsely binds POL-AUTH to POL-AUTH-SESSION", async () => {
    // Pure helper unit assertions
    const polAuth = { id: "POL-AUTH", path: "eidos/policies/pol-auth.adoc" };
    const polAuthSession = { id: "POL-AUTH-SESSION", path: "eidos/policies/pol-auth-session.adoc" };

    expect(matchesEntityRef("POL-AUTH", polAuth)).toBe(true);
    expect(matchesEntityRef("POL-AUTH-SESSION", polAuth)).toBe(false);
    expect(matchesEntityRef("POL-AUTH_V2", polAuth)).toBe(false);
    expect(matchesEntityRef("../../policies/pol-auth-session.adoc", polAuth)).toBe(false);
    expect(matchesEntityRef("../../policies/pol-auth.adoc", polAuth)).toBe(true);
    expect(matchesEntityRef("POL-AUTH (blocking)", polAuth)).toBe(true);
    expect(matchesEntityRef("POL-AUTH-SESSION", polAuthSession)).toBe(true);
    expect(matchesEntityRef("../../policies/pol-auth-session.adoc", polAuthSession)).toBe(true);

    // Component rendering & drawer assertions
    const data = buildGenericPortalData();
    const labelIndex = buildEntityLabelIndex(data);
    const container = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(BusinessView, { data })
      )
    );

    const policiesSection = container.querySelector("#businessPoliciesSection")!;
    const policyButtons = Array.from(policiesSection.querySelectorAll("button"));
    const coreAuthBtn = policyButtons.find((b) => b.textContent?.includes("Core Auth Policy"));
    const sessionAuthBtn = policyButtons.find((b) =>
      b.textContent?.includes("Session Timeout Policy")
    );
    expect(coreAuthBtn).toBeDefined();
    expect(sessionAuthBtn).toBeDefined();

    // POL-AUTH has NO bound capabilities -> must display "System-wide" (not "1 capability")
    expect(coreAuthBtn!.textContent).toContain("System-wide");
    expect(coreAuthBtn!.textContent).not.toContain("1 capability");
    // POL-AUTH-SESSION has 1 bound capability (CAP-SSO)
    expect(sessionAuthBtn!.textContent).toContain("1 capability");

    // Open POL-AUTH drawer -> must NOT display CAP-SSO ("Single Sign-On")
    await React.act(async () => {
      coreAuthBtn!.click();
    });
    expect(document.body.textContent).not.toContain("Related Capabilities");

    // Open POL-AUTH-SESSION drawer -> MUST display "Related Capabilities (1)" with Single Sign-On
    await React.act(async () => {
      sessionAuthBtn!.click();
    });
    expect(document.body.textContent).toContain("Related Capabilities (1)");
    expect(document.body.textContent).toContain("Single Sign-On");
  });
});
