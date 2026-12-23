// @vitest-environment jsdom
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";
import { App } from "@/App";
import { MarkdownRenderer } from "@/components/ui/MarkdownRenderer";
import { SpecReader } from "@/components/ui/SpecReader";
import { ArchitectureView } from "@/components/views/ArchitectureView";
import { BusinessView } from "@/components/views/BusinessView";
import { CatalogView } from "@/components/views/CatalogView";
import { DeltasView } from "@/components/views/DeltasView";
import { DesignView } from "@/components/views/DesignView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { MemoryView } from "@/components/views/MemoryView";
import {
  EntityLabelProvider,
  buildEntityLabelIndex,
  resolveEntityTitle,
} from "@/lib/presentation";
import { getSpecPathById, registerSpecChunks } from "@/lib/specChunks";
import {
  SPEC_NAV_EVENT,
  requestSpecNavigation,
  resolveRelativeSpecPath,
  resolveSpecTarget,
  type SpecNavDetail,
} from "@/lib/specNav";
import type { PortalData } from "@/types";

const L1_SVG = `<svg viewBox="0 0 600 320">
  <g class="edgePaths">
    <path data-edge="true" data-id="L_PER_ARCHITECT_SYS_0" class="flowchart-link" d="M0,0 L10,10" />
  </g>
  <g class="edgeLabels">
    <g class="edgeLabel"><text>governs</text></g>
  </g>
  <g class="nodes">
    <g class="node" id="flowchart-PER_ARCHITECT-0" data-id="PER_ARCHITECT"><rect /><text>Software Architect</text></g>
    <g class="node" id="flowchart-SYS-1" data-id="SYS"><rect /><text>Acme Commerce Platform</text></g>
  </g>
</svg>`;

const L2_SVG = `<svg viewBox="0 0 700 360">
  <g class="edgePaths">
    <path data-edge="true" data-id="L_PER_ARCHITECT_CNT_CHECKOUT_API_0" class="flowchart-link" d="M0,0 L10,10" />
    <path data-edge="true" data-id="L_CNT_CHECKOUT_API_CNT_LEDGER_API_1" class="flowchart-link" d="M0,0 L10,10" />
  </g>
  <g class="edgeLabels">
    <g class="edgeLabel"><text>operates</text></g>
    <g class="edgeLabel"><text>records entries</text></g>
  </g>
  <g class="nodes">
    <g class="node" id="flowchart-PER_ARCHITECT-0" data-id="PER_ARCHITECT"><rect /><text>Software Architect</text></g>
    <g class="node" id="flowchart-CNT_CHECKOUT_API-1" data-id="CNT_CHECKOUT_API"><rect /><text>Checkout Service</text></g>
    <g class="node" id="flowchart-CNT_LEDGER_API-2" data-id="CNT_LEDGER_API"><rect /><text>Ledger Service</text></g>
  </g>
</svg>`;

const L3_SVG = `<svg viewBox="0 0 700 360">
  <g class="edgePaths">
    <path data-edge="true" data-id="L_mod_CMP_PAYMENT_ROUTER_mod_CMP_LEDGER_SYNC_0" class="flowchart-link" d="M0,0 L10,10" />
    <path data-edge="true" data-id="L_mod_CMP_PAYMENT_ROUTER_ctr_CTR_CHECKOUT_HTTP_1" class="flowchart-link" d="M0,0 L10,10" />
  </g>
  <g class="edgeLabels">
    <g class="edgeLabel"><text>posts journal</text></g>
    <g class="edgeLabel"><text>exposes</text></g>
  </g>
  <g class="nodes">
    <g class="node" id="flowchart-mod_CMP_PAYMENT_ROUTER-0" data-id="mod_CMP_PAYMENT_ROUTER"><rect /><text>Payment Router</text></g>
    <g class="node" id="flowchart-mod_CMP_LEDGER_SYNC-1" data-id="mod_CMP_LEDGER_SYNC"><rect /><text>Ledger Synchronizer</text></g>
    <g class="node" id="flowchart-ctr_CTR_CHECKOUT_HTTP-2" data-id="ctr_CTR_CHECKOUT_HTTP"><rect /><text>Checkout HTTP Interface</text></g>
  </g>
</svg>`;

vi.mock("@/lib/mermaid", () => ({
  getConfiguredMermaid: async () => ({
    render: async () => ({ svg: L1_SVG }),
  }),
  renderMermaidSvg: async (_id: string, rawCode: string) => {
    if (rawCode.includes("mod_CMP_PAYMENT_ROUTER")) {
      return { svg: L3_SVG };
    }
    if (rawCode.includes("CNT_CHECKOUT_API")) {
      return { svg: L2_SVG };
    }
    return { svg: L1_SVG };
  },
  sanitizeMermaidCode: (src: string) => src,
}));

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

async function flushUi(ms = 40): Promise<void> {
  await React.act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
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
  window.location.hash = "";
  delete window.__EIDOS_DATA__;
  registerSpecChunks([]);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function buildFixture(): PortalData {
  return {
    overview: {
      system_id: "SYS-ACME",
      system_title: "Acme Commerce Platform",
      total_specs: 11,
      valid_specs: 11,
      is_clean: true,
      components_count: 2,
      deltas_count: 0,
      design_systems_count: 1,
      ui_components_count: 1,
      screens_count: 0,
      clients_count: 0,
      flows_count: 0,
      explorations_count: 0,
      memories_count: 0,
      active_memories_count: 0,
      domains_count: 2,
      capabilities_count: 2,
      policies_count: 0,
      personas_count: 1,
      invariants_count: 0,
      decisions_count: 0,
    },
    validation: {
      is_clean: true,
      total_docs: 11,
      valid_docs: 11,
      schema_errors: {},
      broken_references: [],
      warnings: [],
      warning_count: 0,
    },
    components: [
      {
        id: "CNT-CHECKOUT-API",
        title: "Checkout Service",
        container_type: "service",
        runtime: "Python 3.12",
        tier: "tier_service",
        tier_name: "Service Layer",
        source_path: "src/checkout/",
        responsibility: "Orchestrates checkout sessions and payment capture.",
        description: "## Checkout Service\nHandles checkout sessions.",
        internal_components: [
          {
            id: "CMP-PAYMENT-ROUTER",
            title: "Payment Router",
            responsibility: "Routes payment intents across gateways.",
            spec_path: "eidos/architecture/components/payment-router.md",
            description: "## Payment Router\nRoutes payment intents.",
            source_path: "src/checkout/router.py",
          },
          {
            id: "CMP-LEDGER-SYNC",
            title: "Ledger Synchronizer",
            responsibility: "Writes double-entry accounting rows.",
            spec_path: "eidos/architecture/components/ledger-sync.md",
            description: "## Ledger Synchronizer\nAppends ledger entries.",
            source_path: "src/checkout/ledger.py",
          },
        ],
        dependencies: { internal_containers: ["CNT-LEDGER-API"], external_services: [] },
        contracts: { provides: ["CTR-CHECKOUT-HTTP"], consumes: [] },
        invariants: [],
        decisions: [],
      },
      {
        id: "CNT-LEDGER-API",
        title: "Ledger Service",
        container_type: "service",
        runtime: "Python 3.12",
        tier: "tier_persistence",
        tier_name: "Persistence Layer",
        source_path: "src/ledger/",
        responsibility: "Maintains immutable financial ledgers.",
        description: "## Ledger Service\nStores financial journal entries.",
        internal_components: [],
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: [], consumes: [] },
        invariants: [],
        decisions: [],
      },
    ],
    contracts: [
      {
        id: "CTR-CHECKOUT-HTTP",
        title: "Checkout HTTP Interface",
        protocol: "rest_http",
        container: "CNT-CHECKOUT-API",
        specification_file: "contracts/checkout.yaml",
        description: "## Checkout HTTP\nPOST /v1/checkouts",
      },
    ],
    domains: [
      {
        id: "DOM-AUTH",
        title: "Auth Domain",
        mission: "Handles authentication and sessions.",
        path: "eidos/domains/auth/domain.md",
      },
      {
        id: "DOM-BILLING",
        title: "Billing Domain",
        mission: "Handles invoicing and subscriptions.",
        path: "eidos/domains/billing/domain.md",
      },
    ],
    capabilities: [
      {
        id: "CAP-INVOICES",
        title: "Invoice Generation",
        domain: "../domain.md",
        summary: "Generates monthly customer invoices.",
        status: "active",
        path: "eidos/domains/billing/capabilities/invoices.md",
      },
      {
        id: "CAP-REFUNDS",
        title: "Billing Refunds",
        domain: "../domain.md",
        summary: "Issues customer refunds.",
        status: "active",
        path: "eidos/domains/billing/capabilities/refunds.md",
      },
    ],
    personas: [
      {
        id: "PER-ARCHITECT",
        title: "Software Architect",
        role: "Principal Architect",
        archetype: "architect",
        path: "eidos/personas/software-architect.md",
      },
    ],
    policies: [],
    invariants: [],
    decisions: [],
    deltas: { proposed: [], in_review: [], approved: [], applied: [] },
    design_systems: [
      {
        id: "DS-WEB",
        title: "Web Design System",
        tokens: {},
      },
    ],
    ui_components: [
      {
        id: "UIC-BUTTON",
        title: "Action Button",
        design_system: "../system.md",
      },
    ],
    clients: [],
    flows: [],
    screens: [],
    explorations: [],
    memories: [],
    diagrams: {
      c4_context: `graph TD\n  PER_ARCHITECT["Software Architect"] -->|"governs"| SYS["Acme Commerce Platform"]`,
      c4_containers: `graph TD\n  PER_ARCHITECT["Software Architect"] -->|"operates"| CNT_CHECKOUT_API["Checkout Service"]\n  CNT_CHECKOUT_API -->|"records entries"| CNT_LEDGER_API["Ledger Service"]`,
      c4_components: {
        "CNT-CHECKOUT-API": `graph TD\n  mod_CMP_PAYMENT_ROUTER["Payment Router"] -->|"posts journal"| mod_CMP_LEDGER_SYNC["Ledger Synchronizer"]\n  mod_CMP_PAYMENT_ROUTER -->|"exposes"| ctr_CTR_CHECKOUT_HTTP["Checkout HTTP Interface"]`,
      },
    },
    edges: [
      { source: "CNT-CHECKOUT-API", target: "CNT-LEDGER-API", type: "dependency" },
    ],
    specs: [
      {
        id: "SYS-ACME",
        title: "Acme Commerce Platform",
        type: "product/system",
        schema: "product/system",
        path: "eidos/system.md",
        filename: "system.md",
        frontmatter: { id: "SYS-ACME", title: "Acme Commerce Platform" },
        body: "# Acme Commerce Platform\nRoot system overview.",
        is_valid: true,
      },
      {
        id: "ARCH-ACME",
        title: "System Architecture",
        type: "tech/architecture",
        schema: "tech/architecture",
        path: "eidos/architecture/system-architecture.md",
        filename: "system-architecture.md",
        frontmatter: { id: "ARCH-ACME", title: "System Architecture" },
        body: "# System Architecture\nSee [../system.md](../system.md) for goals.",
        is_valid: true,
      },
      {
        id: "DOM-AUTH",
        title: "Auth Domain",
        type: "product/domain",
        schema: "product/domain",
        path: "eidos/domains/auth/domain.md",
        filename: "domain.md",
        frontmatter: { id: "DOM-AUTH", title: "Auth Domain" },
        body: "# Auth Domain\nAuthentication bounded context.",
        is_valid: true,
      },
      {
        id: "DOM-BILLING",
        title: "Billing Domain",
        type: "product/domain",
        schema: "product/domain",
        path: "eidos/domains/billing/domain.md",
        filename: "domain.md",
        frontmatter: { id: "DOM-BILLING", title: "Billing Domain" },
        body: "# Billing Domain\nBilling bounded context.",
        is_valid: true,
      },
      {
        id: "CAP-INVOICES",
        title: "Invoice Generation",
        type: "product/capability",
        schema: "product/capability",
        path: "eidos/domains/billing/capabilities/invoices.md",
        filename: "invoices.md",
        frontmatter: {
          id: "CAP-INVOICES",
          title: "Invoice Generation",
          domain: "../domain.md",
        },
        body: "# Invoice Generation\n\nBelongs to [../domain.md](../domain.md) and coordinates with [./refunds.md](./refunds.md).",
        is_valid: true,
      },
      {
        id: "CAP-REFUNDS",
        title: "Billing Refunds",
        type: "product/capability",
        schema: "product/capability",
        path: "eidos/domains/billing/capabilities/refunds.md",
        filename: "refunds.md",
        frontmatter: {
          id: "CAP-REFUNDS",
          title: "Billing Refunds",
          domain: "../domain.md",
        },
        body: "# Billing Refunds\nProcesses refunds.",
        is_valid: true,
      },
      {
        id: "DS-WEB",
        title: "Web Design System",
        type: "design/system",
        schema: "design/system",
        path: "eidos/design/systems/web/system.md",
        filename: "system.md",
        frontmatter: { id: "DS-WEB", title: "Web Design System" },
        body: "# Web Design System\nDesign tokens and components.",
        is_valid: true,
      },
      {
        id: "UIC-BUTTON",
        title: "Action Button",
        type: "design/ui-component",
        schema: "design/ui-component",
        path: "eidos/design/systems/web/components/button.md",
        filename: "button.md",
        frontmatter: {
          id: "UIC-BUTTON",
          title: "Action Button",
          design_system: "../system.md",
        },
        body: "# Action Button\n\nStyled by [../system.md](../system.md) tokens.",
        is_valid: true,
      },
      {
        id: "PER-ARCHITECT",
        title: "Software Architect",
        type: "product/persona",
        schema: "product/persona",
        path: "eidos/personas/software-architect.md",
        filename: "software-architect.md",
        frontmatter: { id: "PER-ARCHITECT", title: "Software Architect" },
        body: "# Software Architect\nDesigns system boundaries.",
        is_valid: true,
      },
      {
        id: "CNT-CHECKOUT-API",
        title: "Checkout Service",
        type: "tech/container",
        schema: "tech/container",
        path: "eidos/architecture/containers/checkout.md",
        filename: "checkout.md",
        frontmatter: { id: "CNT-CHECKOUT-API", title: "Checkout Service" },
        body: "# Checkout Service\nHandles checkout sessions.",
        is_valid: true,
      },
      {
        id: "CMP-PAYMENT-ROUTER",
        title: "Payment Router",
        type: "tech/component",
        schema: "tech/component",
        path: "eidos/architecture/components/payment-router.md",
        filename: "payment-router.md",
        frontmatter: {
          id: "CMP-PAYMENT-ROUTER",
          title: "Payment Router",
          container: "../containers/checkout.md",
        },
        body: "# Payment Router\nRoutes payment intents.",
        is_valid: true,
      },
    ],
  };
}

describe("v0.44 Portal Frontend Regression Suite (Bugs 36-38)", () => {
  test("Bug 36 (unit): resolveRelativeSpecPath, resolveSpecTarget, and resolveEntityTitle resolve ../ and ./ against sourcePath without hijacking", () => {
    const data = buildFixture();
    const specs = [
      ...data.specs,
      {
        id: "CAP-AUTH-REFUNDS",
        title: "Auth Refund Disputes",
        type: "product/capability",
        schema: "product/capability",
        path: "eidos/domains/auth/capabilities/refunds.md",
        filename: "refunds.md",
        frontmatter: { id: "CAP-AUTH-REFUNDS" },
        body: "",
        is_valid: true,
      },
    ];
    const index = buildEntityLabelIndex({ ...data, specs });

    // POSIX relative helper handles ../, ./, .md -> .md, #fragment, and Windows '\' slashes
    expect(
      resolveRelativeSpecPath(
        "../domain.md",
        "eidos/domains/billing/capabilities/invoices.md"
      )
    ).toBe("eidos/domains/billing/domain.md");
    expect(
      resolveRelativeSpecPath(
        "..\\system.md#tokens",
        "eidos\\design\\systems\\web\\components\\button.md"
      )
    ).toBe("eidos/design/systems/web/system.md");
    expect(
      resolveRelativeSpecPath(
        "./refunds.md#rules",
        "eidos/domains/billing/capabilities/invoices.md"
      )
    ).toBe("eidos/domains/billing/capabilities/refunds.md");
    expect(
      resolveRelativeSpecPath(
        "../../../../../system.md",
        "eidos/domains/billing/domain.md"
      )
    ).toBeNull();

    // resolveSpecTarget disambiguates ../domain.md (DOM-BILLING, NOT shorter DOM-AUTH)
    expect(
      resolveSpecTarget(
        specs,
        "../domain.md",
        "eidos/domains/billing/capabilities/invoices.md"
      )?.id
    ).toBe("DOM-BILLING");
    expect(
      resolveSpecTarget(
        specs,
        "../domain.md#boundaries",
        "eidos/domains/billing/capabilities/invoices.md"
      )?.id
    ).toBe("DOM-BILLING");

    // resolveSpecTarget disambiguates ../system.md (DS-WEB, NOT root SYS-ACME)
    expect(
      resolveSpecTarget(
        specs,
        "../system.md",
        "eidos/design/systems/web/components/button.md"
      )?.id
    ).toBe("DS-WEB");
    expect(
      resolveSpecTarget(
        specs,
        "../system.md#tokens",
        "eidos/design/systems/web/components/button.md"
      )?.id
    ).toBe("DS-WEB");
    // Root system.md still resolves from eidos/architecture/system-architecture.md
    expect(
      resolveSpecTarget(
        specs,
        "../system.md",
        "eidos/architecture/system-architecture.md"
      )?.id
    ).toBe("SYS-ACME");

    // Sibling plain filename prefers source directory over shorter path elsewhere
    expect(
      resolveSpecTarget(
        specs,
        "refunds.md",
        "eidos/domains/billing/capabilities/invoices.md"
      )?.id
    ).toBe("CAP-REFUNDS");

    // Mismatched leading eidos/ prefix between sourcePath and catalog specs resolves cleanly
    expect(
      resolveSpecTarget(
        specs,
        "../domain.md",
        "domains/billing/capabilities/invoices.md"
      )?.id
    ).toBe("DOM-BILLING");
    expect(
      resolveSpecTarget(
        specs,
        "../../../system.md",
        "domains/billing/capabilities/invoices.md"
      )?.id
    ).toBe("SYS-ACME");
    expect(
      resolveSpecTarget(
        [{ id: "DOM-BILLING", path: "domains/billing/domain.md" }],
        "../domain.md",
        "eidos/domains/billing/capabilities/invoices.md"
      )?.id
    ).toBe("DOM-BILLING");

    // Explicit relative paths to non-existent targets or escaping eidos/ MUST NOT hijack to unrelated specs
    expect(
      resolveSpecTarget(
        specs,
        "../system.md",
        "eidos/design/systems/mobile/components/card.md"
      )
    ).toBeUndefined();
    expect(
      resolveSpecTarget(
        specs,
        "../domain.md",
        "eidos/domains/unlisted/capabilities/foo.md"
      )
    ).toBeUndefined();
    expect(
      resolveSpecTarget(specs, "../system.md", "eidos/system.md")
    ).toBeUndefined();
    expect(
      resolveSpecTarget(
        [{ id: "SYS-ACME", path: "system.md" }],
        "../system.md",
        "eidos/system.md"
      )
    ).toBeUndefined();
    expect(
      resolveSpecTarget(
        specs,
        "../../../../system.md",
        "domains/billing/capabilities/invoices.md"
      )
    ).toBeUndefined();
    // Root-escaping ../../../../../../eidos/system.md must not be rescued by /eidos/ slicing
    expect(
      resolveSpecTarget(
        specs,
        "../../../../../../eidos/system.md",
        "eidos/domains/billing/capabilities/invoices.md"
      )
    ).toBeUndefined();
    expect(
      resolveSpecTarget(
        specs,
        "../../../../eidos/system.md",
        "eidos/domains/billing/capabilities/invoices.md"
      )?.id
    ).toBe("SYS-ACME");

    // Non-explicit repo-root-relative paths still fall back when not in sourcePath's directory
    expect(
      resolveSpecTarget(
        specs,
        "domains/auth/domain.md",
        "eidos/domains/billing/capabilities/invoices.md"
      )?.id
    ).toBe("DOM-AUTH");
    expect(
      resolveSpecTarget(
        specs,
        "eidos/domains/auth/domain.md",
        "eidos/domains/billing/capabilities/invoices.md"
      )?.id
    ).toBe("DOM-AUTH");

    // Backwards compatibility when sourcePath is omitted
    expect(resolveSpecTarget(specs, "../system.md")?.id).toBe("SYS-ACME");

    // resolveEntityTitle resolves relative paths using sourcePath instead of falling back to "Domain"/"System"
    expect(
      resolveEntityTitle(
        "../domain.md",
        index,
        undefined,
        "eidos/domains/billing/capabilities/invoices.md"
      )
    ).toBe("Billing Domain");
    expect(
      resolveEntityTitle(
        "../system.md#tokens",
        index,
        undefined,
        "eidos/design/systems/web/components/button.md"
      )
    ).toBe("Web Design System");
    expect(
      resolveEntityTitle(
        "../system.md",
        index,
        undefined,
        "eidos/architecture/system-architecture.md"
      )
    ).toBe("Acme Commerce Platform");
    expect(
      resolveEntityTitle(
        "../containers/checkout.md",
        index,
        undefined,
        "eidos/architecture/components/payment-router.md"
      )
    ).toBe("Checkout Service");
    // Missing explicit relative path must not hijack to unrelated domain/system title
    expect(
      resolveEntityTitle(
        "../domain.md",
        index,
        undefined,
        "eidos/domains/unlisted/capabilities/foo.md"
      )
    ).toBe("Domain");
    // Single-system repo where only DS-WEB exists must not hijack root ../../system.md to DS-WEB
    const dsOnlyIndex = new Map<string, string>([
      ["DS-WEB", "Web Design System"],
      ["eidos/design/systems/web/system.md", "Web Design System"],
      ["system.md", "Web Design System"],
      ["system", "Web Design System"],
    ]);
    expect(
      resolveEntityTitle(
        "../../system.md",
        dsOnlyIndex,
        undefined,
        "domains/billing/domain.md"
      )
    ).toBe("System");
    // Repo-root-relative path still resolves even when sourcePath is in another directory
    expect(
      resolveEntityTitle(
        "eidos/domains/auth/domain.md",
        index,
        undefined,
        "eidos/domains/billing/capabilities/invoices.md"
      )
    ).toBe("Auth Domain");
  });

  test("Bug 36 (UI): SpecReader, MarkdownRenderer, CatalogView, and App wire sourcePath end-to-end", async () => {
    const data = buildFixture();
    const capInvoices = data.specs.find((s) => s.id === "CAP-INVOICES")!;
    const uicButton = data.specs.find((s) => s.id === "UIC-BUTTON")!;

    // 1. SpecReader resolves frontmatter domain & body xref using spec.path and passes sourcePath on click
    const navCalls: Array<[string, string | undefined]> = [];
    const readerRoot = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(SpecReader, {
          spec: capInvoices,
          onNavigateDoc: (target, sourcePath) => navCalls.push([target, sourcePath]),
        })
      )
    );
    await flushUi();

    const domainBtn = Array.from(readerRoot.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Domain:")
    );
    expect(domainBtn?.textContent).toContain("Domain: Billing Domain");
    expect(domainBtn?.textContent).not.toContain("Auth Domain");

    const xrefAnchor = readerRoot.querySelector<HTMLAnchorElement>(
      'a[data-spec-ref="../domain.md"]'
    );
    expect(xrefAnchor).not.toBeNull();
    expect(xrefAnchor!.textContent).toBe("Billing Domain");

    await React.act(async () => {
      domainBtn!.click();
      xrefAnchor!.click();
    });
    expect(navCalls).toEqual([
      ["../domain.md", "eidos/domains/billing/capabilities/invoices.md"],
      ["../domain.md", "eidos/domains/billing/capabilities/invoices.md"],
    ]);

    // 2. Standalone MarkdownRenderer without onNavigateSpec dispatches SPEC_NAV_EVENT with sourcePath
    const dispatched: SpecNavDetail[] = [];
    const onNavEvent = (e: Event) => dispatched.push((e as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNavEvent);
    try {
      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(MarkdownRenderer, {
              specId: uicButton.id,
              sourcePath: uicButton.path,
              content: uicButton.body || "",
            })
          )
        );
      });
      await flushUi();

      const sysAnchor = mountedContainer!.querySelector<HTMLAnchorElement>(
        'a[data-spec-ref="../system.md"]'
      );
      expect(sysAnchor).not.toBeNull();
      expect(sysAnchor!.textContent).toBe("Web Design System");
      await React.act(async () => {
        sysAnchor!.click();
      });
      expect(dispatched).toContainEqual({
        target: "../system.md",
        sourcePath: "eidos/design/systems/web/components/button.md",
      });
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNavEvent);
    }

    // 3. CatalogView resolves section labels and in-reader relative navigation to DS-WEB and DOM-BILLING
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(CatalogView, {
            data,
            focusSpecId: "UIC-BUTTON",
            focusNonce: 1,
          })
        )
      );
    });
    await flushUi();

    const catSysAnchor = mountedContainer!.querySelector<HTMLAnchorElement>(
      'a[data-spec-ref="../system.md"]'
    );
    expect(catSysAnchor?.textContent).toBe("Web Design System");
    await React.act(async () => {
      catSysAnchor!.click();
    });
    await flushUi();
    // Reader navigated to DS-WEB (Web Design System), NOT SYS-ACME (Acme Commerce Platform)
    const activeHeading = mountedContainer!.querySelector("#catalogDocsReader article h1");
    expect(activeHeading?.textContent).toBe("Web Design System");

    // Switch to List View and verify resolveSpecSection passes spec.path
    const listBtn = Array.from(mountedContainer!.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "List"
    );
    expect(listBtn).toBeDefined();
    await React.act(async () => {
      listBtn!.click();
    });
    const tableText = mountedContainer!.querySelector("#specsTreeGridTable")?.textContent || "";
    expect(tableText).toContain("Invoice Generation");
    expect(tableText).toContain("Billing Domain");
    expect(tableText).toContain("Action Button");
    expect(tableText).toContain("Web Design System");

    // 4. App shell SPEC_NAV_EVENT listener honors sourcePath and routes to DS-WEB / DOM-BILLING
    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
    mountedContainer!.remove();
    mountedContainer = null;

    window.__EIDOS_DATA__ = data;
    await mountElement(React.createElement(App));
    await flushUi();

    await React.act(async () => {
      requestSpecNavigation("../system.md", {
        sourcePath: "eidos/design/systems/web/components/button.md",
      });
    });
    expect(window.location.hash).toBe("#/design/DS-WEB");

    await React.act(async () => {
      requestSpecNavigation("../domain.md#rules", {
        sourcePath: "eidos/domains/billing/capabilities/invoices.md",
      });
    });
    expect(window.location.hash).toBe("#/business/DOM-BILLING");
  });

  test("Bug 37: drilling into Level 3 via inspectArchitectureEntityById({ drillLevel3: true }) clears stale Level 2 highlights", async () => {
    const data = buildFixture();

    const container = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(ArchitectureView, { data })
      )
    );
    await flushUi();

    // Switch to Level 2 (Containers)
    const btnL2 = container.querySelector<HTMLButtonElement>("#btnC4Level2")!;
    await React.act(async () => {
      btnL2.click();
    });
    await flushUi();

    // Highlight CNT_CHECKOUT_API on Level 2
    const highlightSelect = Array.from(container.querySelectorAll("select")).find((sel) =>
      Array.from(sel.options).some((opt) => opt.value === "CNT_CHECKOUT_API")
    );
    expect(highlightSelect).toBeDefined();
    await React.act(async () => {
      const setter = Object.getOwnPropertyDescriptor(
        HTMLSelectElement.prototype,
        "value"
      )!.set!;
      setter.call(highlightSelect, "CNT_CHECKOUT_API");
      highlightSelect!.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flushUi();

    // Confirm Level 2 highlight and Connection Summary Pill are active before drill-down
    expect(container.querySelector('[data-c4-connection-pill="true"]')).not.toBeNull();
    expect(
      container.querySelector('#c4ActiveDiagram [data-c4-highlight="selected"]')
    ).not.toBeNull();

    // Trigger inspectArchitectureEntityById("CMP-PAYMENT-ROUTER", { drillLevel3: true }) via prop update
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(ArchitectureView, {
            data,
            initialComponentId: "CMP-PAYMENT-ROUTER",
            initialComponentNonce: 1,
          })
        )
      );
    });
    await flushUi(60);

    // Level 3 SVG rendered with zero stale dimming and no 0-incoming/0-outgoing pill
    expect(
      container.querySelector("#c4ActiveDiagram #flowchart-mod_CMP_PAYMENT_ROUTER-0")
    ).not.toBeNull();
    expect(container.querySelectorAll("#c4ActiveDiagram [data-c4-highlight]")).toHaveLength(0);
    expect(container.querySelector('[data-c4-connection-pill="true"]')).toBeNull();
    // Inspector drawer opened for Payment Router
    expect(document.getElementById("c4InspectorDrawer")?.textContent).toContain("Payment Router");
  });

  test("Bug 38: Inspect button on C4 Connection Summary Pill navigates for SYS-* and PER-* and exits full-page mode", async () => {
    const data = buildFixture();
    const navEvents: SpecNavDetail[] = [];
    const onNav = (ev: Event) => navEvents.push((ev as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNav);

    try {
      const container = await mountElement(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(ArchitectureView, { data })
        )
      );
      await flushUi();

      const selectHighlight = async (value: string) => {
        const sel = Array.from(container.querySelectorAll("select")).find((s) =>
          Array.from(s.options).some((opt) => opt.value === value)
        );
        expect(sel).toBeDefined();
        await React.act(async () => {
          const setter = Object.getOwnPropertyDescriptor(
            HTMLSelectElement.prototype,
            "value"
          )!.set!;
          setter.call(sel, value);
          sel!.dispatchEvent(new Event("change", { bubbles: true }));
        });
        await flushUi();
      };

      const clickPillInspect = async () => {
        const pill = container.querySelector('[data-c4-connection-pill="true"]');
        expect(pill).not.toBeNull();
        const inspectBtn = Array.from(pill!.querySelectorAll("button")).find(
          (b) => b.textContent?.trim() === "Inspect"
        );
        expect(inspectBtn).toBeDefined();
        await React.act(async () => {
          inspectBtn!.click();
        });
        await flushUi();
      };

      // 1. Enter Full Page mode, highlight SYS, and click Inspect -> navigates to SYS-ACME and exits fullscreen
      const fullPageTrigger = container.querySelector<HTMLButtonElement>(
        '[data-c4-fullpage-trigger="true"]'
      )!;
      await React.act(async () => {
        fullPageTrigger.click();
      });
      await flushUi();
      expect(container.querySelector("#c4DiagramStage")?.getAttribute("role")).toBe("dialog");
      expect(document.body.style.overflow).toBe("hidden");

      await selectHighlight("SYS");
      await clickPillInspect();
      expect(navEvents).toEqual([{ target: "SYS-ACME" }]);
      expect(container.querySelector("#c4DiagramStage")?.getAttribute("role")).toBeNull();
      expect(document.body.style.overflow).toBe("");

      // 2. Re-enter Full Page mode, highlight PER_ARCHITECT, and click Inspect -> navigates to PER-ARCHITECT and exits fullscreen
      await React.act(async () => {
        container
          .querySelector<HTMLButtonElement>('[data-c4-fullpage-trigger="true"]')!
          .click();
      });
      await flushUi();
      expect(container.querySelector("#c4DiagramStage")?.getAttribute("role")).toBe("dialog");

      await selectHighlight("PER_ARCHITECT");
      await clickPillInspect();
      expect(navEvents).toEqual([{ target: "SYS-ACME" }, { target: "PER-ARCHITECT" }]);
      expect(container.querySelector("#c4DiagramStage")?.getAttribute("role")).toBeNull();
      expect(document.body.style.overflow).toBe("");

      // 3. Container highlight Inspect STILL opens local inspector drawer without dispatching SPEC_NAV_EVENT
      await React.act(async () => {
        container.querySelector<HTMLButtonElement>("#btnC4Level2")!.click();
      });
      await flushUi();
      await selectHighlight("CNT_CHECKOUT_API");
      await clickPillInspect();
      expect(navEvents).toHaveLength(2);
      expect(document.getElementById("c4InspectorDrawer")?.textContent).toContain(
        "Checkout Service"
      );

      // 4. Unknown initialComponentId must NEVER dispatch SPEC_NAV_EVENT (guards against routing loop)
      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(ArchitectureView, {
              data,
              initialComponentId: "CNT-NONEXISTENT-LOOP-GUARD",
              initialComponentNonce: 99,
            })
          )
        );
      });
      await flushUi();
      expect(navEvents).toHaveLength(2);
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNav);
    }
  });

  test("Review Fixer 4 — Finding 5: lookupSourceRelativeTitle resolves root ../system.md on eidos-root-relative catalogs without hijacking DS-only repos", () => {
    const base = buildFixture();
    // Convert all catalog paths to eidos-root-relative (no leading "eidos/")
    const eidosRelativeSpecs = base.specs.map((s) => ({
      ...s,
      path: s.path.replace(/^eidos\//, ""),
    }));
    const eidosRelativeData: PortalData = {
      ...base,
      domains: base.domains.map((d) => ({ ...d, path: d.path?.replace(/^eidos\//, "") })),
      capabilities: base.capabilities.map((c) => ({ ...c, path: c.path?.replace(/^eidos\//, "") })),
      personas: base.personas.map((p) => ({ ...p, path: p.path?.replace(/^eidos\//, "") })),
      specs: eidosRelativeSpecs,
    };
    const relIndex = buildEntityLabelIndex(eidosRelativeData);

    // Root system.md ("Acme Commerce Platform") must NOT be suppressed by nested design/systems/web/system.md ("Web Design System")
    expect(
      resolveEntityTitle(
        "../system.md",
        relIndex,
        undefined,
        "architecture/system-architecture.md"
      )
    ).toBe("Acme Commerce Platform");
    expect(
      resolveEntityTitle(
        "../system.md",
        relIndex,
        undefined,
        "eidos/architecture/system-architecture.md"
      )
    ).toBe("Acme Commerce Platform");
    // Nested design system ../system.md still resolves to Web Design System
    expect(
      resolveEntityTitle(
        "../system.md",
        relIndex,
        undefined,
        "design/systems/web/components/button.md"
      )
    ).toBe("Web Design System");
    expect(
      resolveEntityTitle(
        "../system.md",
        relIndex,
        undefined,
        "eidos/design/systems/web/components/button.md"
      )
    ).toBe("Web Design System");

    // Negative control: repo with ONLY nested design/systems/web/system.md (no root system.md) MUST NOT hijack ../system.md to Web Design System
    const dsOnlySpecs = eidosRelativeSpecs.filter((s) => s.id !== "SYS-ACME");
    const dsOnlyIndex = buildEntityLabelIndex({
      ...eidosRelativeData,
      overview: { ...eidosRelativeData.overview, system_id: "", system_title: "" },
      specs: dsOnlySpecs,
    });
    expect(
      resolveEntityTitle(
        "../system.md",
        dsOnlyIndex,
        undefined,
        "architecture/system-architecture.md"
      )
    ).toBe("System");
    expect(
      resolveEntityTitle(
        "../../system.md",
        dsOnlyIndex,
        undefined,
        "domains/billing/domain.md"
      )
    ).toBe("System");
  });

  test("Review Fixer 4 — Finding 2: getSpecPathById, MarkdownRenderer fallback, and ALL 6 non-Catalog drawers forward sourcePath for relative xrefs", async () => {
    const base = buildFixture();
    // Enrich fixture with Policy, Delta, Exploration, Memory, and relative xrefs across all 6 views
    const data: PortalData = {
      ...base,
      components: base.components.map((c) =>
        c.id === "CNT-CHECKOUT-API"
          ? {
              ...c,
              description:
                "# Checkout Service\n\nImplements [../../system.md](../../system.md) and delegates to [../components/payment-router.md](../components/payment-router.md).",
              internal_components: c.internal_components.map((ic) =>
                ic.id === "CMP-PAYMENT-ROUTER"
                  ? {
                      ...ic,
                      description:
                        "# Payment Router\n\nHosted inside [../containers/checkout.md](../containers/checkout.md) under [../../system.md](../../system.md).",
                    }
                  : ic
              ),
            }
          : c
      ),
      contracts: [
        {
          id: "CTR-CHECKOUT-HTTP",
          title: "Checkout HTTP Interface",
          protocol: "rest_http",
          container: "CNT-CHECKOUT-API",
          specification_file: "contracts/checkout.yaml",
          description:
            "# Checkout HTTP Interface\n\nServed by [../containers/checkout.md](../containers/checkout.md).",
        },
      ],
      domains: base.domains.map((d) =>
        d.id === "DOM-BILLING"
          ? {
              ...d,
              body: "# Billing Domain\n\nPart of [../../system.md](../../system.md) with [./capabilities/invoices.md](./capabilities/invoices.md).",
            }
          : d
      ),
      capabilities: base.capabilities.map((cap) =>
        cap.id === "CAP-INVOICES"
          ? {
              ...cap,
              body: "# Invoice Generation\n\nBelongs to [../domain.md](../domain.md) and coordinates with [./refunds.md](./refunds.md).",
            }
          : cap
      ),
      personas: base.personas.map((per) =>
        per.id === "PER-ARCHITECT"
          ? {
              ...per,
              body: "# Software Architect\n\nOversees [../system.md](../system.md).",
            }
          : per
      ),
      policies: [
        {
          id: "POL-BILLING-AUDIT",
          title: "Billing Audit Policy",
          category: "compliance",
          severity: "high",
          path: "eidos/policies/billing-audit.md",
          body: "# Billing Audit Policy\n\nGoverns [../domains/billing/domain.md](../domains/billing/domain.md) and [../system.md](../system.md).",
        },
      ],
      ui_components: base.ui_components.map((uic) =>
        uic.id === "UIC-BUTTON"
          ? {
              ...uic,
              body: "# Action Button\n\nStyled by [../system.md](../system.md) tokens.",
            }
          : uic
      ),
      deltas: {
        proposed: [
          {
            id: "DLT-2026-001",
            title: "Add Billing Audit",
            kind: "feature",
            status: "proposed",
            path: "eidos/deltas/dlt-2026-001.md",
            motivation: "Enforce billing audit trail.",
            mutations: [
              {
                operation: "modify",
                target: "../domains/billing/domain.md",
                details: "Add audit rules.",
              },
            ],
            body: "# Add Billing Audit\n\nUpdates [../domains/billing/domain.md](../domains/billing/domain.md) and [../system.md](../system.md).",
          },
        ],
        in_review: [],
        approved: [],
        applied: [],
      },
      explorations: [
        {
          id: "EXP-2026-001",
          title: "Ledger Streaming Spike",
          status: "in_progress",
          hypothesis: "Streaming journal entries reduces latency.",
          path: "eidos/explorations/exp-2026-001.md",
          body: "# Ledger Streaming Spike\n\nEvaluates [../system.md](../system.md) throughput.",
        },
      ],
      memories: [
        {
          id: "MEM-CHECKOUT-1234",
          title: "Checkout Idempotency Note",
          category: "feedback",
          status: "active",
          summary: "Always pass an idempotency key on checkout capture.",
          freshness: "fresh",
          relative_path: "eidos/memory/mem-checkout-1234.md",
          body: "# Checkout Idempotency Note\n\nApplies to [../architecture/containers/checkout.md](../architecture/containers/checkout.md) in [../system.md](../system.md).",
        },
      ],
      specs: [
        ...base.specs,
        {
          id: "CTR-CHECKOUT-HTTP",
          title: "Checkout HTTP Interface",
          type: "tech/contract",
          schema: "tech/contract",
          path: "eidos/architecture/contracts/checkout-http.md",
          filename: "checkout-http.md",
          frontmatter: { id: "CTR-CHECKOUT-HTTP", title: "Checkout HTTP Interface" },
          body: "# Checkout HTTP Interface\n\nServed by [../containers/checkout.md](../containers/checkout.md).",
          is_valid: true,
        },
        {
          id: "POL-BILLING-AUDIT",
          title: "Billing Audit Policy",
          type: "product/policy",
          schema: "product/policy",
          path: "eidos/policies/billing-audit.md",
          filename: "billing-audit.md",
          frontmatter: { id: "POL-BILLING-AUDIT", title: "Billing Audit Policy" },
          body: "# Billing Audit Policy\n\nGoverns [../domains/billing/domain.md](../domains/billing/domain.md) and [../system.md](../system.md).",
          is_valid: true,
        },
        {
          id: "DLT-2026-001",
          title: "Add Billing Audit",
          type: "delta/mutation",
          schema: "delta/mutation",
          path: "eidos/deltas/dlt-2026-001.md",
          filename: "dlt-2026-001.md",
          frontmatter: { id: "DLT-2026-001", title: "Add Billing Audit" },
          body: "# Add Billing Audit\n\nUpdates [../domains/billing/domain.md](../domains/billing/domain.md) and [../system.md](../system.md).",
          is_valid: true,
        },
        {
          id: "EXP-2026-001",
          title: "Ledger Streaming Spike",
          type: "tech/exploration",
          schema: "tech/exploration",
          path: "eidos/explorations/exp-2026-001.md",
          filename: "exp-2026-001.md",
          frontmatter: { id: "EXP-2026-001", title: "Ledger Streaming Spike" },
          body: "# Ledger Streaming Spike\n\nEvaluates [../system.md](../system.md) throughput.",
          is_valid: true,
        },
        {
          id: "MEM-CHECKOUT-1234",
          title: "Checkout Idempotency Note",
          type: "agent/memory",
          schema: "agent/memory",
          path: "eidos/memory/mem-checkout-1234.md",
          filename: "mem-checkout-1234.md",
          frontmatter: { id: "MEM-CHECKOUT-1234", title: "Checkout Idempotency Note" },
          body: "# Checkout Idempotency Note\n\nApplies to [../architecture/containers/checkout.md](../architecture/containers/checkout.md) in [../system.md](../system.md).",
          is_valid: true,
        },
      ],
    };

    // 1. registerSpecChunks populates getSpecPathById, and MarkdownRenderer uses it as fallback without explicit sourcePath
    registerSpecChunks(data.specs);
    expect(getSpecPathById("UIC-BUTTON")).toBe("eidos/design/systems/web/components/button.md");
    expect(getSpecPathById("CTR-CHECKOUT-HTTP")).toBe("eidos/architecture/contracts/checkout-http.md");

    const dispatched: SpecNavDetail[] = [];
    const onNav = (ev: Event) => dispatched.push((ev as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNav);

    try {
      await mountElement(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(MarkdownRenderer, {
            specId: "UIC-BUTTON",
            content: "# Action Button\n\nStyled by [../system.md](../system.md) tokens.",
          })
        )
      );
      await flushUi();
      const fallbackAnchor = document.body.querySelector<HTMLAnchorElement>(
        'a[data-spec-ref="../system.md"]'
      );
      expect(fallbackAnchor?.textContent).toBe("Web Design System");
      await React.act(async () => {
        fallbackAnchor!.click();
      });
      expect(dispatched[dispatched.length - 1]).toEqual({
        target: "../system.md",
        sourcePath: "eidos/design/systems/web/components/button.md",
      });

      // Clear specChunks cache to prove ALL 6 non-Catalog views ALSO work standalone without registerSpecChunks!
      registerSpecChunks([]);
      expect(getSpecPathById("UIC-BUTTON")).toBeUndefined();

      const assertDrawerLink = async (
        href: string,
        expectedText: string,
        expectedSourcePath: string
      ) => {
        const anchor = document.body.querySelector<HTMLAnchorElement>(
          `a[data-spec-ref="${href}"]`
        );
        expect(anchor, `expected anchor ${href}`).not.toBeNull();
        expect(anchor!.textContent).toBe(expectedText);
        dispatched.length = 0;
        await React.act(async () => {
          anchor!.click();
        });
        expect(dispatched).toContainEqual({
          target: href,
          sourcePath: expectedSourcePath,
        });
      };

      // 2. BusinessView — Capability (including subtitle & badge), Domain, Policy, Persona drawers
      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(BusinessView, {
              data,
              initialSelectedId: "CAP-INVOICES",
              initialSelectedNonce: 1,
            })
          )
        );
      });
      await flushUi();
      expect(document.body.textContent).toContain("Billing Domain");
      expect(document.body.textContent).not.toContain("Auth Domain •");
      await assertDrawerLink(
        "../domain.md",
        "Billing Domain",
        "eidos/domains/billing/capabilities/invoices.md"
      );

      for (const [selId, nonce, ref, label, srcPath] of [
        [
          "DOM-BILLING",
          2,
          "../../system.md",
          "Acme Commerce Platform",
          "eidos/domains/billing/domain.md",
        ],
        [
          "POL-BILLING-AUDIT",
          3,
          "../domains/billing/domain.md",
          "Billing Domain",
          "eidos/policies/billing-audit.md",
        ],
        [
          "PER-ARCHITECT",
          4,
          "../system.md",
          "Acme Commerce Platform",
          "eidos/personas/software-architect.md",
        ],
      ] as const) {
        await React.act(async () => {
          mountedRoot!.render(
            React.createElement(
              EntityLabelProvider,
              { data },
              React.createElement(BusinessView, {
                data,
                initialSelectedId: selId,
                initialSelectedNonce: nonce,
              })
            )
          );
        });
        await flushUi();
        await assertDrawerLink(ref, label, srcPath);
      }

      // 3. ArchitectureView — Focused subcomponent, Container, and Contract drawers
      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(ArchitectureView, {
              data,
              initialComponentId: "CMP-PAYMENT-ROUTER",
              initialComponentNonce: 1,
            })
          )
        );
      });
      await flushUi(60);
      await assertDrawerLink(
        "../containers/checkout.md",
        "Checkout Service",
        "eidos/architecture/components/payment-router.md"
      );
      // Container drawer section in same sheet also resolves relative ../components/payment-router.md
      await assertDrawerLink(
        "../components/payment-router.md",
        "Payment Router",
        "eidos/architecture/containers/checkout.md"
      );

      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(ArchitectureView, {
              key: "arch-contract-drawer",
              data,
              initialComponentId: "CTR-CHECKOUT-HTTP",
              initialComponentNonce: 2,
            })
          )
        );
      });
      await flushUi(60);
      await assertDrawerLink(
        "../containers/checkout.md",
        "Checkout Service",
        "eidos/architecture/contracts/checkout-http.md"
      );

      // 4. DesignView — inspectingItem drawer + UI component card footer
      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(DesignView, {
              data,
              initialSelectedId: "UIC-BUTTON",
              initialSelectedNonce: 1,
            })
          )
        );
      });
      await flushUi();
      await assertDrawerLink(
        "../system.md",
        "Web Design System",
        "eidos/design/systems/web/components/button.md"
      );

      // 5. DeltasView — Delta drawer body + relative mutation target
      await React.act(async () => {
        mountedRoot!.render(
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
      });
      await flushUi();
      await assertDrawerLink(
        "../domains/billing/domain.md",
        "Billing Domain",
        "eidos/deltas/dlt-2026-001.md"
      );
      await assertDrawerLink(
        "../system.md",
        "Acme Commerce Platform",
        "eidos/deltas/dlt-2026-001.md"
      );

      // 6. ExplorationsView — Exploration drawer
      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(ExplorationsView, {
              data,
              initialSelectedId: "EXP-2026-001",
              initialSelectedNonce: 1,
            })
          )
        );
      });
      await flushUi();
      await assertDrawerLink(
        "../system.md",
        "Acme Commerce Platform",
        "eidos/explorations/exp-2026-001.md"
      );

      // 7. MemoryView — Memory drawer
      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(MemoryView, {
              data,
              initialSelectedId: "MEM-CHECKOUT-1234",
              initialSelectedNonce: 1,
            })
          )
        );
      });
      await flushUi();
      await assertDrawerLink(
        "../architecture/containers/checkout.md",
        "Checkout Service",
        "eidos/memory/mem-checkout-1234.md"
      );
      await assertDrawerLink(
        "../system.md",
        "Acme Commerce Platform",
        "eidos/memory/mem-checkout-1234.md"
      );
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNav);
    }
  });
});
