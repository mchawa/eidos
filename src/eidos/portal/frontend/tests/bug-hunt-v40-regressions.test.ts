(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";
import { App } from "@/App";
import { CommandDialog } from "@/components/ui/command";
import { resolveC4DiagramNode } from "@/components/views/ArchitectureView";
import { CatalogView } from "@/components/views/CatalogView";
import { DesignView } from "@/components/views/DesignView";
import { HomeView } from "@/components/views/HomeView";
import { parseMermaidEdges } from "@/lib/c4Highlight";
import { sanitizeMermaidCode } from "@/lib/mermaid";
import { EntityLabelProvider } from "@/lib/presentation";
import { registerSpecChunks, useResolvedSpecBody } from "@/lib/specChunks";
import { looksLikeSpecId } from "@/lib/specNav";
import type { PortalData, SpecItem } from "@/types";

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
  delete (window as { __EIDOS_DATA__?: PortalData }).__EIDOS_DATA__;
  window.history.replaceState(null, "", "#/");
  vi.restoreAllMocks();
});

function makeDemoPortalData(): PortalData {
  const invPfx = "INV";
  const demoInvId = `${invPfx}-DEMO-RULE-1`;
  return {
    overview: {
      system_id: "SYS-DEMO",
      system_title: "Demo Commerce Platform",
      total_specs: 4,
      valid_specs: 4,
      is_clean: true,
      domains_count: 2,
      capabilities_count: 1,
      policies_count: 1,
      personas_count: 0,
      components_count: 1,
      contracts_count: 0,
      deltas_count: 0,
      invariants_count: 1,
      decisions_count: 1,
    },
    specs: [
      {
        id: "CMP-BILLING",
        title: "Billing Service",
        type: "tech/component",
        path: "specs/architecture/components/billing.md",
        is_valid: true,
        frontmatter: { id: "CMP-BILLING", title: "Billing Service", container: "CNT-API" },
        body: `# Billing\n\nSee [${demoInvId}](#${demoInvId}) and [DEC-DEMO-1](#DEC-DEMO-1).\n`,
      },
      {
        id: "DOM-CORE",
        title: "Core Domain",
        type: "product/domain",
        path: "specs/domains/core/domain.md",
        is_valid: true,
        frontmatter: { id: "DOM-CORE", title: "Core Domain" },
        body: "# Core\n",
      },
      {
        id: "DOM-CORE-BILLING",
        title: "Core Billing Subdomain",
        type: "product/domain",
        path: "specs/domains/core-billing/domain.md",
        is_valid: true,
        frontmatter: { id: "DOM-CORE-BILLING", title: "Core Billing Subdomain" },
        body: "# Core Billing\n",
      },
      {
        id: "CUSTOM-UNKNOWN",
        title: "Legacy Artifact",
        type: "custom/legacy",
        path: "specs/legacy/custom.md",
        is_valid: false,
        frontmatter: { id: "CUSTOM-UNKNOWN", title: "Legacy Artifact" },
        body: "# Legacy\n",
      },
    ],
    components: [
      {
        id: "CNT-API",
        title: "Commerce API",
        container_type: "service",
        runtime: "Python 3.12",
        source_path: "src/api",
        domain: "DOM-CORE",
        responsibility: "Handles requests.",
        internal_components: [
          {
            id: "CMP-BILLING",
            title: "Billing Service",
            responsibility: "Calculates totals.",
            source_path: "src/api/billing.py",
          },
        ],
      },
    ],
    domains: [
      { id: "DOM-CORE", title: "Core Domain", status: "active" },
      { id: "DOM-CORE-BILLING", title: "Core Billing Subdomain", status: "active" },
    ],
    capabilities: [
      {
        id: "CAP-AUTH_V2",
        title: "Auth V2",
        domain: "DOM-CORE-BILLING",
        status: "active",
      },
    ],
    policies: [
      {
        id: "POL-SEC",
        title: "Security Policy",
        category: "security",
        severity: "blocking",
      },
    ],
    personas: [],
    contracts: [],
    deltas: [],
    invariants: [
      {
        id: demoInvId,
        rule: "Totals must be non-negative",
        owner_id: "POL-SEC",
        owner_title: "Security Policy",
        owner_type: "product/policy",
        test_binding: "tests/test_billing.py::test_totals",
        has_test_coverage: true,
      },
    ],
    decisions: [
      {
        id: "DEC-DEMO-1",
        title: "Use Decimal Currency",
        decision: "Store minor units",
        rationale: "Avoid floating point drift",
        source_id: "CMP-BILLING",
        source_entity: "CMP-BILLING",
        source_title: "Billing Service",
      },
    ],
    diagrams: {
      c4_context: "graph TD\n  SYS[Demo]\n",
      c4_containers: "graph TD\n  CNT_API[API]\n",
      c4_components: {},
    },
    deltas: { proposed: [], in_review: [], approved: [], applied: [] },
    design_systems: [{ id: "DS-DEMO", title: "Demo DS", status: "active", token_count: 1 }],
    clients: [
      {
        id: "CLT-WEB",
        title: "Web App",
        platform: "web",
        design_system: "DS-DEMO",
        screens: [],
      },
    ],
    screens: [
      {
        id: "SCR-CHECKOUT",
        title: "Checkout",
        client: "CLT-WEB",
        status: "active",
        route: "/checkout",
      },
    ],
    ui_components: [],
    flows: [
      {
        id: "FLOW-PAY",
        title: "Payment Flow",
        flow_type: "client_journey",
        client: "CLT-WEB",
        status: "active",
        steps: [],
      },
    ],
    explorations: [],
  } as unknown as PortalData;
}

describe("v0.40 Portal Frontend Regression Suite", () => {
  test("Bug 7.2: sanitizeMermaidCode strips YAML frontmatter and nested decoy directives", () => {
    const nested =
      '%%%%{x}%%{init: {"themeCSS": "body { background: url(https://evil.example/x); }"}}%%\ngraph TD\nA --> B';
    const cleanNested = sanitizeMermaidCode(nested);
    expect(cleanNested).not.toContain("themeCSS");
    expect(cleanNested).not.toContain("evil.example");
    expect(cleanNested).toContain("A --> B");

    const yamlFm =
      "%%{decoy}%%\n---\nconfig:\n  themeCSS: 'body { background: url(https://evil.example/y); }'\n---\ngraph TD\nA --> B";
    const cleanYaml = sanitizeMermaidCode(yamlFm);
    expect(cleanYaml).not.toContain("themeCSS");
    expect(cleanYaml).not.toContain("evil.example");
    expect(cleanYaml).toContain("A --> B");
  });

  test("Bug 7.3: CommandDialog handles items with missing/undefined id without crashing", async () => {
    const items = [
      { id: undefined as unknown as string, title: "Draft Domain Without ID", category: "Domains" },
      { id: "DOM-CORE", title: "Core Domain", category: "Domains" },
    ];
    const container = await mountElement(
      React.createElement(CommandDialog, {
        open: true,
        onOpenChange: () => {},
        items,
        onSelect: () => {},
      })
    );
    const input = container.querySelector("input");
    expect(input).not.toBeNull();
    await React.act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(input, "draft");
      input!.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(container.textContent).toContain("Draft Domain Without ID");
  });

  test("Bug 7.7: useResolvedSpecBody resets frontmatter when switching to chunkless or failing spec", async () => {
    const specA: SpecItem = {
      id: "SPEC-A",
      title: "Spec A",
      type: "tech/component",
      path: "specs/a.md",
      is_valid: true,
      frontmatter: { id: "SPEC-A", title: "Spec A" },
      body: "",
      body_chunk: "specs/SPEC-A.json",
    };
    const specB: SpecItem = {
      id: "SPEC-B",
      title: "Spec B",
      type: "tech/component",
      path: "specs/b.md",
      is_valid: true,
      frontmatter: { id: "SPEC-B", title: "Spec B" },
      body: "",
    };
    registerSpecChunks([specA]);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        json: async () => ({
          body: "# Spec A Chunk\n",
          frontmatter: { id: "SPEC-A", title: "Spec A", invariants: [{ id: "RULE-A" }] },
        }),
      }))
    );

    const observed: Array<Record<string, unknown> | undefined> = [];
    function Probe({ spec }: { spec: SpecItem }) {
      const { frontmatter } = useResolvedSpecBody(spec.id, spec.body, spec.body_chunk);
      observed.push(frontmatter);
      return React.createElement("div", null, JSON.stringify(frontmatter ?? null));
    }

    const container = await mountElement(React.createElement(Probe, { spec: specA }));
    // Flush async fetch promise
    await React.act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.textContent).toContain("RULE-A");

    // Switch to chunkless specB -> frontmatter from specA must NOT leak
    await React.act(async () => {
      mountedRoot!.render(React.createElement(Probe, { spec: specB }));
    });
    expect(container.textContent).not.toContain("RULE-A");
    expect(observed[observed.length - 1]).toBeUndefined();
  });

  test("Bug 7.8: clicking INV-* and DEC-* routes out of catalog instead of dead-ending in #/catalog", async () => {
    const data = makeDemoPortalData();
    const invId = data.invariants[0].id;
    (window as { __EIDOS_DATA__?: PortalData }).__EIDOS_DATA__ = data;
    window.history.replaceState(null, "", "#/catalog/CMP-BILLING");

    await mountElement(React.createElement(App));
    await React.act(async () => {
      await Promise.resolve();
    });

    // Dispatch reader navigation for INV-* (same event emitted by SpecReader/CatalogView links)
    await React.act(async () => {
      window.dispatchEvent(
        new CustomEvent("eidos:navigate-spec", {
          detail: { target: invId, mode: "reader" },
        })
      );
    });
    expect(window.location.hash).toContain("#/business");
    expect(window.location.hash).not.toContain("#/catalog/");

    // Dispatch reader navigation for DEC-* owned by CMP-BILLING -> must route to architecture/owner
    await React.act(async () => {
      window.dispatchEvent(
        new CustomEvent("eidos:navigate-spec", {
          detail: { target: "DEC-DEMO-1", mode: "reader" },
        })
      );
    });
    expect(window.location.hash).not.toContain("#/catalog/DEC-DEMO-1");
  });

  test("Bug 7.9a: C4 node matching avoids prefix collisions; parseMermaidEdges handles &amp; entities; underscore IDs match", () => {
    const c4Data = {
      overview: { system_id: "SYS-DEMO", system_title: "Demo System" },
      components: [
        { id: "CNT-API", title: "API", container_type: "service", internal_components: [] },
        { id: "CNT-API-GATEWAY", title: "API Gateway", container_type: "service", internal_components: [] },
      ],
      contracts: [],
      personas: [{ id: "PER-SYS-ADMIN", title: "Sys Admin" }],
    } as unknown as Pick<PortalData, "overview" | "components" | "contracts" | "personas">;

    const gwMatch = resolveC4DiagramNode(
      { nodeId: "flowchart-CNT_API_GATEWAY-12" },
      c4Data,
      { level: 2 }
    );
    expect(gwMatch?.kind).toBe("container");
    expect(gwMatch?.kind === "container" && gwMatch.component.id).toBe("CNT-API-GATEWAY");

    const perMatch = resolveC4DiagramNode(
      { nodeId: "PER_SYS_ADMIN" },
      c4Data
    );
    expect(perMatch?.kind).toBe("persona");
    expect(perMatch?.entityId).toBe("PER-SYS-ADMIN");

    // Also verify PER_SYS_ADMIN does NOT collide with SYS on Level 1
    const sysMismatch = resolveC4DiagramNode(
      { nodeId: "flowchart-PER_SYS_ADMIN-4", text: "PER-SYS-ADMIN" },
      c4Data,
      { level: 1 }
    );
    expect(sysMismatch).toBeNull();

    // parseMermaidEdges must NOT split on `;` inside `&amp;` HTML entity
    const parsed = parseMermaidEdges(
      'graph TD\n  CNT_API["API"] -->|"Queries &amp; Stores Data"| CNT_DB["DB"]\n'
    );
    expect(parsed.edges.length).toBe(1);
    expect(parsed.edges[0].source).toBe("CNT_API");
    expect(parsed.edges[0].target).toBe("CNT_DB");
    expect(parsed.nodeIds.has("Stores")).toBe(false);

    // looksLikeSpecId accepts valid underscore entity IDs
    expect(looksLikeSpecId("CAP-AUTH_V2")).toBe(true);
    expect(looksLikeSpecId("DOM-USER_AUTH")).toBe(true);
  });

  test("Bug 7.9b: HomeView deduplicates drift files; CatalogView shows unclassified branch; DesignView screen count matches list", async () => {
    const data = makeDemoPortalData();

    // HomeView: changed_files has 2 entries including unmapped_files[0] -> must count 2, not 3
    const homeEl = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(HomeView, {
          data,
          isLiveMode: true,
          driftStatus: {
            is_clean: false,
            drift_detected: true,
            changed_files: ["src/api/billing.py", "src/unmapped.py"],
            unmapped_files: ["src/unmapped.py"],
            touched_components: ["CMP-BILLING"],
          } as any,
          onNavigateTab: () => {},
          onInspectSpec: () => {},
        })
      )
    );
    expect(homeEl.textContent).toContain("2 changed files");
    expect(homeEl.textContent).not.toContain("3 changed files");

    // Unmount and render CatalogView -> must display Unclassified / Invalid branch containing CUSTOM-UNKNOWN
    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedContainer!.remove();
    const catEl = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(CatalogView, { data })
      )
    );
    expect(catEl.textContent).toContain("Unclassified / Invalid");

    // Unmount and render DesignView -> activeClient has screens: [] while client-bound screens has 1 screen -> Supported Screens (1) AND renders Checkout pill
    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedContainer!.remove();
    const desEl = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(DesignView, { data, selection: { entityId: "CLT-WEB", key: 1 } })
      )
    );
    expect(desEl.textContent).toContain("Supported Screens (1)");
    expect(desEl.textContent).toContain("Checkout");
  });
});
