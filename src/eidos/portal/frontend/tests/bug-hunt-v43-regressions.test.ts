// @vitest-environment jsdom
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";
import mermaid from "mermaid";
import { App } from "@/App";
import { SpecReader } from "@/components/ui/SpecReader";
import { ArchitectureView } from "@/components/views/ArchitectureView";
import { BusinessView } from "@/components/views/BusinessView";
import { findMatchingSpecs } from "@/components/views/CatalogView";
import { DesignView } from "@/components/views/DesignView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { HomeView } from "@/components/views/HomeView";
import { MemoryView } from "@/components/views/MemoryView";
import { renderAsciiDoc } from "@/lib/asciidoc";
import { sanitizeMermaidCode } from "@/lib/mermaid";
import {
  EntityLabelProvider,
  buildEntityLabelIndex,
  hasRealTestBinding,
  resolveEntityTitle,
} from "@/lib/presentation";
import {
  hasSpecBodyOrChunk,
  registerSpecChunks,
  useResolvedSpecBody,
} from "@/lib/specChunks";
import { SPEC_NAV_EVENT, resolveSpecTarget } from "@/lib/specNav";
import type { PortalData, SpecDriftStatus, SpecItem } from "@/types";

let mountedContainer: HTMLDivElement | null = null;
let mountedRoot: Root | null = null;
const invId = (suffix: string) => `INV-${suffix}`;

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
  window.location.hash = "";
  delete window.__EIDOS_DATA__;
  registerSpecChunks([]);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function buildGenericPortalData(overrides: Partial<PortalData> = {}): PortalData {
  const base: PortalData = {
    overview: {
      system_id: "SYS-ACME",
      system_title: "Acme Billing Suite",
      total_specs: 8,
      valid_specs: 8,
      is_clean: true,
      components_count: 1,
      deltas_count: 0,
      design_systems_count: 1,
      ui_components_count: 0,
      screens_count: 1,
      clients_count: 1,
      flows_count: 0,
      explorations_count: 1,
      memories_count: 2,
      active_memories_count: 2,
      domains_count: 1,
      capabilities_count: 2,
      policies_count: 1,
      personas_count: 1,
      invariants_count: 2,
      decisions_count: 1,
    },
    validation: {
      is_clean: true,
      total_docs: 8,
      valid_docs: 8,
      schema_errors: {},
      broken_references: [],
      warnings: [],
      warning_count: 0,
    },
    governance_health: {
      source_ownership: {
        total_code_files: 10,
        owned_code_files: 10,
        coverage_pct: 100,
        unowned_files: [],
      },
      public_surface: {
        total_components: 2,
        documented_components: 2,
        total_entities: 2,
        documented_entities: 2,
        coverage_pct: 100,
      },
      contracts: { total_active: 1, verified_with_spec_file: 1, coverage_pct: 100 },
      capabilities: {
        total_active: 2,
        with_bound_invariants: 1,
        total_invariants: 2,
        bound_invariants: 1,
        coverage_pct: 50,
      },
      validation: { is_clean: true, error_count: 0, warning_count: 0 },
      ratchet_debt: { entry_count: 0, total_max_imports: 0 },
    },
    components: [
      {
        id: "CNT-APP",
        title: "Core App Service",
        container_type: "service",
        runtime: "Python 3.12",
        source_path: "src/app",
        internal_components: [
          {
            id: "CMP-AUTH",
            title: "Auth Module",
            responsibility: "Validates session tokens.",
          },
        ],
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: [], consumes: [] },
      },
    ],
    contracts: [],
    domains: [
      {
        id: "DOM-BILLING",
        title: "Billing Domain",
        mission: "Handles invoicing and subscriptions.",
        path: "eidos/domains/billing/domain.adoc",
      },
    ],
    capabilities: [
      {
        id: "CAP-INVOICE",
        title: "Invoice Generation",
        domain: "DOM-BILLING",
        summary: "Generates monthly customer invoices.",
        status: "active",
        invariants: [
          { id: invId("CAP-REAL"), rule: "Invoice totals match line items.", test_binding: "tests/test_inv.py::test_sum" },
          { id: invId("CAP-TBD"), rule: "Placeholder test binding.", test_binding: "TBD" },
        ],
        path: "eidos/domains/billing/capabilities/invoice.adoc",
      },
      {
        id: "CAP-ORPHAN",
        title: "Standalone Audit Export",
        domain: "DOM-MISSING",
        summary: "Exports standalone compliance audit archives.",
        status: "active",
        path: "eidos/domains/misc/capabilities/audit.adoc",
      },
    ],
    personas: [
      {
        id: "PER-BUYER",
        title: "Enterprise Buyer",
        role: "Procurement Lead",
        archetype: "buyer",
        path: "eidos/personas/buyer.adoc",
      },
    ],
    policies: [
      {
        id: "POL-SEC",
        title: "Security Policy",
        category: "security",
        severity: "blocking",
        invariants: [
          { id: invId("POL-NONE"), rule: "Placeholder policy binding.", test_binding: "none" },
          { id: invId("POL-REAL"), rule: "Real policy binding.", test_binding: "tests/test_sec.py::test_tls" },
        ],
        path: "eidos/policies/sec.adoc",
      },
    ],
    invariants: [
      {
        id: invId("AUTH-001"),
        title: "Signed Session Tokens",
        rule: "All session tokens must be signed.",
        category: "security",
        source_type: "policy (POL-SEC)",
        source_title: "Security Policy",
        test_binding: "tests/test_auth.py::test_signed",
      },
      {
        id: invId("AUTH-002"),
        title: "Pending Rule",
        rule: "Pending test verification rule.",
        category: "security",
        source_type: "policy (POL-SEC)",
        source_title: "Security Policy",
        test_binding: "  tbd  ",
      },
    ],
    decisions: [
      {
        id: "DEC-PER-001",
        title: "Mandate Enterprise SSO",
        decision: "Require SAML 2.0 for enterprise buyers.",
        rationale: "Compliance requirement.",
        source_id: "PER-BUYER",
        source_entity: "PER-BUYER",
        source_type: "persona",
      },
    ],
    deltas: { proposed: [], in_review: [], approved: [], applied: [] },
    design_systems: [{ id: "DS-ACME", title: "Acme Design System", tokens: {} }],
    ui_components: [],
    clients: [{ id: "CLT-WEB", title: "Acme Web Client", platform: "web", design_system: "DS-ACME" }],
    flows: [],
    screens: [{ id: "SCR-HOME", title: "Home Screen", client: "CLT-WEB", route: "/", path: "eidos/design/screens/home.adoc" }],
    explorations: [
      {
        id: "EXP-001",
        title: "Caching Investigation",
        status: "adopted",
        hypothesis: "Local caching reduces latency.",
        path: "eidos/explorations/exp-001.adoc",
      },
    ],
    memories: [
      {
        id: "MEM-EXPIRES-ONLY",
        title: "Freeze Window Note",
        category: "project",
        status: "active",
        summary: "Hold migrations during Q4 freeze.",
        targets: { entities: [], paths: [] },
        expires_at: "2026-12-31",
        freshness: "fresh",
        path: "eidos/memory/mem-expires-only.adoc",
      },
      {
        id: "MEM-WITH-TARGET",
        title: "Auth Token Quirk",
        category: "feedback",
        status: "active",
        summary: "Refresh keys before integration tests.",
        targets: { entities: ["CNT-APP"], paths: [] },
        expires_at: "2027-01-15",
        freshness: "fresh",
        path: "eidos/memory/mem-with-target.adoc",
      },
    ],
    diagrams: {
      c4_context: "graph TD\n  SYS[Acme Billing Suite]",
      c4_containers: "graph TD\n  CNT_APP[Core App Service]",
      c4_components: { "CNT-APP": "graph TD\n  mod_CMP_AUTH[Auth Module]" },
    },
    specs: [
      {
        id: "SYS-ACME",
        title: "Acme Billing Suite",
        type: "product/system",
        schema: "product/system",
        path: "eidos/system.adoc",
        filename: "system.adoc",
        frontmatter: { id: "SYS-ACME", title: "Acme Billing Suite" },
        body: "= Acme Billing Suite\n",
        is_valid: true,
      },
      {
        id: "DOM-BILLING",
        title: "Billing Domain",
        type: "product/domain",
        schema: "product/domain",
        path: "eidos/domains/billing/domain.adoc",
        filename: "domain.adoc",
        frontmatter: { id: "DOM-BILLING", title: "Billing Domain" },
        body: "= Billing Domain\n",
        is_valid: true,
      },
    ],
  };
  return { ...base, ...overrides };
}

describe("v0.43 Portal Frontend Regression Suite (Bugs 60-63, 67-69)", () => {
  test("Bug 60: renderAsciiDoc handles nested <pre> wrappers and nested .listingblock without DOMException", async () => {
    const nestedWrapperDoc = [
      "= Nested Listing",
      "",
      "++++",
      '<div class="listingblock"><div class="content"><div class="inner-wrap"><pre><code data-lang="ts">const a = 1;</code></pre></div></div></div>',
      '<div class="listingblock outer"><div class="listingblock inner"><div class="content"><pre><code data-lang="python">x = 2</code></pre></div></div></div>',
      "++++",
      "",
    ].join("\n");

    const rendered = await renderAsciiDoc(nestedWrapperDoc);
    const tpl = document.createElement("template");
    tpl.innerHTML = rendered.html;

    const innerWrap = tpl.content.querySelector(".inner-wrap")!;
    expect(innerWrap).not.toBeNull();
    const firstPre = innerWrap.querySelector("pre")!;
    expect(firstPre.previousElementSibling?.classList.contains("adoc-code-bar")).toBe(true);
    expect(firstPre.previousElementSibling?.textContent).toContain("ts");

    const outer = tpl.content.querySelector(".listingblock.outer")!;
    expect(outer.querySelectorAll(".adoc-code-bar")).toHaveLength(1);
    const innerPre = outer.querySelector(".listingblock.inner pre")!;
    expect(innerPre.previousElementSibling?.classList.contains("adoc-code-bar")).toBe(true);
    expect(innerPre.previousElementSibling?.textContent).toContain("python");
  });

  test("Bug 61: sanitizeMermaidCode blocks CR-only line endings, indented frontmatter, and unclosed directives", async () => {
    // 1. Bare CR (\r) frontmatter + click bypass
    const crPayload =
      '---\rconfig:\r  securityLevel: loose\r---\rflowchart TD\r  A["Safe"] --> B["Next"]\r  click A "javascript:alert(1)"';
    const crCleaned = sanitizeMermaidCode(crPayload);
    expect(crCleaned).not.toContain("securityLevel");
    expect(crCleaned).not.toContain("javascript:");
    expect(crCleaned).toContain('A["Safe"] --> B["Next"]');

    // 2. Indented YAML frontmatter (with matching indentation on both fences + leading blank line)
    const indentedFm = [
      "",
      "  ---",
      "  config:",
      "    securityLevel: loose",
      "  ---",
      "  flowchart TD",
      '    A["Safe"] --> B["Next"]',
    ].join("\n");
    const indentedCleaned = sanitizeMermaidCode(indentedFm);
    expect(indentedCleaned).not.toContain("securityLevel");
    expect(indentedCleaned).not.toContain("---");
    expect(indentedCleaned).toContain("flowchart TD");

    // 3. Unclosed %%{init: ...} directive at EOF (parsed by Mermaid v12.4.0 without closing }%%)
    const unclosedDirective = [
      "flowchart TD",
      '  A["Safe"] --> B["Next"]',
      '%%{init: {"securityLevel": "loose"}}',
    ].join("\n");
    const unclosedCleaned = sanitizeMermaidCode(unclosedDirective);
    expect(unclosedCleaned).not.toContain("securityLevel");
    expect(unclosedCleaned).not.toContain("%%{");
    expect(unclosedCleaned).toContain('A["Safe"] --> B["Next"]');

    // 4. Normal Mermaid comments remain intact and sanitized outputs pass real Mermaid v12.4.0 parse()
    const withComment = "flowchart TD\n  %% safe comment\n  A --> B";
    expect(sanitizeMermaidCode(withComment)).toContain("%% safe comment");

    mermaid.initialize({ startOnLoad: false, securityLevel: "strict" });
    await expect(mermaid.parse(crCleaned)).resolves.toBeTruthy();
    await expect(mermaid.parse(indentedCleaned)).resolves.toBeTruthy();
    await expect(mermaid.parse(unclosedCleaned)).resolves.toBeTruthy();
  });

  test("Bug 62: findMatchingSpecs never falls through on multi-segment explicit relative or root-escaping ../ paths", () => {
    const candidates = [
      { id: "SCR-MOBILE-SETTINGS", path: "eidos/design/clients/mobile/screens/settings.adoc" },
      { id: "SCR-ROOT-SETTINGS", path: "screens/settings.adoc" },
    ];

    // Root-escaping ../ must return [] immediately, NEVER fall through to stripped suffix matching
    expect(
      findMatchingSpecs(
        "../../../../../../screens/settings.adoc",
        candidates,
        "eidos/design/clients/web/client.adoc"
      )
    ).toEqual([]);

    expect(findMatchingSpecs("../settings.adoc", candidates, "client.adoc")).toEqual([]);

    // Explicit multi-segment relative path must not match unrelated mobile client or root path
    expect(
      findMatchingSpecs(
        "./screens/settings.adoc",
        candidates,
        "eidos/design/clients/web/client.adoc"
      )
    ).toEqual([]);

    // Valid explicit relative match resolves ONLY to the web client screen
    const withWeb = [
      ...candidates,
      { id: "SCR-WEB-SETTINGS", path: "eidos/design/clients/web/screens/settings.adoc" },
    ];
    expect(
      findMatchingSpecs(
        "./screens/settings.adoc",
        withWeb,
        "eidos/design/clients/web/client.adoc"
      ).map((c) => c.id)
    ).toEqual(["SCR-WEB-SETTINGS"]);

    // F5: explicit ../ popping past eidos/ root must return [] instead of matching specs inside eidos/
    const withEidosRootSettings = [
      ...candidates,
      { id: "SCR-EIDOS-SETTINGS", path: "eidos/screens/settings.adoc" },
    ];
    expect(
      findMatchingSpecs("../screens/settings.adoc", withEidosRootSettings, "eidos/client.adoc")
    ).toEqual([]);

    // F5: explicit ./screens/settings.adoc from root client.adoc must NOT match unrelated nested mobile spec
    expect(
      findMatchingSpecs(
        "./screens/settings.adoc",
        [{ id: "SCR-MOBILE-SETTINGS", path: "eidos/design/clients/mobile/screens/settings.adoc" }],
        "client.adoc"
      )
    ).toEqual([]);
    expect(
      findMatchingSpecs("./screens/settings.adoc", candidates, "client.adoc").map((c) => c.id)
    ).toEqual(["SCR-ROOT-SETTINGS"]);
  });

  test("Bug 63: HomeView #workspaceDriftCard wording and Diagnostics drawer display driftStatus errors and live drift sections", async () => {
    const data = buildGenericPortalData();

    // 1. Live drift check error -> drawer shows error alert and NEVER shows Healthy / All Documents Verified
    const errDrift: SpecDriftStatus = {
      is_clean: false,
      drift_detected: true,
      error: "git diff failed: corrupt index",
    };
    const cErr = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(HomeView, {
          data,
          driftStatus: errDrift,
          isLiveMode: true,
          onNavigateTab: vi.fn(),
          onInspectSpec: vi.fn(),
        })
      )
    );
    const detailsBtn1 = Array.from(cErr.querySelectorAll("#workspaceDriftCard button")).find(
      (b) => b.textContent?.trim() === "Details"
    )!;
    await React.act(async () => {
      detailsBtn1.click();
    });
    const drawerText1 = document.body.textContent || "";
    expect(drawerText1).toContain("git diff failed: corrupt index");
    expect(drawerText1).toContain("Check Failed");
    expect(drawerText1).not.toContain("All Documents & Links Verified");
    expect(drawerText1).not.toContain("Zero Validation Issues & Zero Broken Links");

    // Unmount before next scenario
    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
    mountedContainer!.remove();
    mountedContainer = null;

    // 2. Live drift with 0 changed files / 0 areas but uncovered + orphan invariants + remediations
    const invOnlyDrift: SpecDriftStatus = {
      is_clean: false,
      drift_detected: true,
      changed_files: [],
      touched_components: [],
      unmapped_files: [],
      uncovered_invariants: [invId("AUTH-001")],
      orphan_invariants: [{ invariant_id: invId("ORPHAN-99"), test_id: "tests/test_old.py::test_x" }],
      remediation_suggestions: [`Bind ${invId("AUTH-001")} to a passing test.`],
    };
    const cInv = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(HomeView, {
          data,
          driftStatus: invOnlyDrift,
          isLiveMode: true,
          onNavigateTab: vi.fn(),
          onInspectSpec: vi.fn(),
        })
      )
    );
    const cardText2 = cInv.querySelector("#workspaceDriftCard")!.textContent || "";
    expect(cardText2).not.toContain("0 changed files across 0 areas");
    expect(cardText2).toContain("1 uncovered rule");
    expect(cardText2).toContain("1 orphan rule reference");

    const detailsBtn2 = Array.from(cInv.querySelectorAll("#workspaceDriftCard button")).find(
      (b) => b.textContent?.trim() === "Details"
    )!;
    await React.act(async () => {
      detailsBtn2.click();
    });
    const liveSection = document.getElementById("liveDriftDiagnosticsSection")!;
    expect(liveSection).not.toBeNull();
    expect(liveSection.textContent).toContain("Signed Session Tokens");
    expect(liveSection.textContent).toContain(invId("ORPHAN-99"));
    expect(liveSection.textContent).toContain("tests/test_old.py::test_x");
    expect(liveSection.textContent).toContain(`Bind ${invId("AUTH-001")} to a passing test.`);
    expect(document.body.textContent).not.toContain("Zero Validation Issues & Zero Broken Links");

    // Unmount before scenario 3
    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
    mountedContainer!.remove();
    mountedContainer = null;

    // 3. Changed unmapped file with 0 touched components -> avoids "across 0 areas" and renders file lists in drawer
    const unmappedDrift: SpecDriftStatus = {
      is_clean: false,
      drift_detected: true,
      changed_files: ["src/unmapped_mod.py"],
      unmapped_files: ["src/unmapped_mod.py"],
      touched_components: [],
      remediation_suggestions: ["Map src/unmapped_mod.py to a container."],
    };
    const cUnmap = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(HomeView, {
          data,
          driftStatus: unmappedDrift,
          isLiveMode: true,
          onNavigateTab: vi.fn(),
          onInspectSpec: vi.fn(),
        })
      )
    );
    const cardText3 = cUnmap.querySelector("#workspaceDriftCard")!.textContent || "";
    expect(cardText3).not.toContain("across 0 areas");
    expect(cardText3).toContain("1 changed file (1 unmapped) needs documentation updates.");

    const detailsBtn3 = Array.from(cUnmap.querySelectorAll("#workspaceDriftCard button")).find(
      (b) => b.textContent?.trim() === "Details"
    )!;
    await React.act(async () => {
      detailsBtn3.click();
    });
    const liveSection3 = document.getElementById("liveDriftDiagnosticsSection")!;
    expect(liveSection3.textContent).toContain("Live Changed Files (1)");
    expect(liveSection3.textContent).toContain("Unmapped Source Files (1)");
    expect(liveSection3.textContent).toContain("src/unmapped_mod.py");
  });

  test("Bug 67: resolveSpecTarget and resolveEntityTitle pop '..' segments and safely decode percent-encoded paths", () => {
    const specs = [
      { id: "DOM-BILLING", path: "eidos/domains/billing/domain.adoc" },
      { id: "DOM-IDENTITY", path: "eidos/domains/identity/domain.adoc" },
      { id: "CAP-SPACE", path: "eidos/domains/my area/cap one.adoc" },
    ];

    expect(resolveSpecTarget(specs, "domains/identity/../billing/domain.adoc")?.id).toBe("DOM-BILLING");
    expect(resolveSpecTarget(specs, "domains/billing/sub/../../identity/domain.html#sec")?.id).toBe("DOM-IDENTITY");
    expect(resolveSpecTarget(specs, "domains%2Fbilling%2Fdomain.adoc")?.id).toBe("DOM-BILLING");
    expect(resolveSpecTarget(specs, "domains/my%20area/cap%20one.adoc")?.id).toBe("CAP-SPACE");
    // Malformed percent encoding must not throw
    expect(resolveSpecTarget(specs, "domains/%E0%A4%A/broken.adoc")).toBeUndefined();

    const data = buildGenericPortalData();
    const index = buildEntityLabelIndex(data);
    expect(resolveEntityTitle("eidos/domains/identity/../billing/domain.adoc", index)).toBe("Billing Domain");
  });

  test("Bug 68: hasSpecBodyOrChunk rejects empty-body specs and useResolvedSpecBody never leaks previous spec body/frontmatter", async () => {
    const specs: SpecItem[] = [
      {
        id: "SPEC-EMPTY",
        title: "Empty Spec",
        type: "product/domain",
        schema: "product/domain",
        path: "eidos/domains/empty.adoc",
        filename: "empty.adoc",
        frontmatter: { id: "SPEC-EMPTY" },
        body: "",
        is_valid: true,
      },
      {
        id: "SPEC-A",
        title: "Spec A",
        type: "product/domain",
        schema: "product/domain",
        path: "eidos/domains/a.adoc",
        filename: "a.adoc",
        frontmatter: { id: "SPEC-A", owner: "Team A" },
        body: "= Spec A Body\n",
        is_valid: true,
      },
      {
        id: "SPEC-B",
        title: "Spec B",
        type: "product/domain",
        schema: "product/domain",
        path: "eidos/domains/b.adoc",
        filename: "b.adoc",
        frontmatter: { id: "SPEC-B" },
        body: "",
        body_chunk: "specs/SPEC-B.json",
        is_valid: true,
      },
    ];
    registerSpecChunks(specs);

    expect(hasSpecBodyOrChunk("SPEC-EMPTY", "")).toBe(false);
    expect(hasSpecBodyOrChunk("SPEC-A", "")).toBe(true);
    expect(hasSpecBodyOrChunk("SPEC-B", "")).toBe(true);
    expect(hasSpecBodyOrChunk("SPEC-UNKNOWN", "= Inline")).toBe(true);
    expect(hasSpecBodyOrChunk("SPEC-UNKNOWN", "")).toBe(false);

    // Deferred fetch for SPEC-B chunk
    let resolveChunk!: (val: Response) => void;
    const fetchMock = vi.fn().mockImplementation(
      () =>
        new Promise<Response>((res) => {
          resolveChunk = res;
        })
    );
    vi.stubGlobal("fetch", fetchMock);

    const observedRenders: Array<{ specId: string; body: string; owner?: string; loading: boolean }> = [];
    function Probe({ specId, inlineBody }: { specId: string; inlineBody?: string }) {
      const res = useResolvedSpecBody(specId, inlineBody);
      observedRenders.push({
        specId,
        body: res.body,
        owner: res.frontmatter?.owner,
        loading: res.loading,
      });
      return React.createElement("div", { "data-body": res.body, "data-loading": String(res.loading) });
    }

    await mountElement(React.createElement(Probe, { specId: "SPEC-A" }));
    expect(observedRenders[observedRenders.length - 1]).toEqual({
      specId: "SPEC-A",
      body: "= Spec A Body\n",
      owner: "Team A",
      loading: false,
    });

    // Switch to SPEC-B while chunk fetch is pending -> NO render for SPEC-B may ever observe SPEC-A's body or frontmatter!
    await React.act(async () => {
      mountedRoot!.render(React.createElement(Probe, { specId: "SPEC-B", inlineBody: "" }));
    });
    const specBRendersWhilePending = observedRenders.filter((r) => r.specId === "SPEC-B");
    expect(specBRendersWhilePending.length).toBeGreaterThanOrEqual(1);
    for (const r of specBRendersWhilePending) {
      expect(r.body).toBe("");
      expect(r.owner).toBeUndefined();
      expect(r.loading).toBe(true);
    }

    // Now resolve SPEC-B chunk fetch
    await React.act(async () => {
      resolveChunk({
        ok: true,
        json: async () => ({ id: "SPEC-B", body: "= Spec B Loaded\n", frontmatter: { id: "SPEC-B", owner: "Team B" } }),
      } as unknown as Response);
    });
    expect(observedRenders[observedRenders.length - 1]).toEqual({
      specId: "SPEC-B",
      body: "= Spec B Loaded\n",
      owner: "Team B",
      loading: false,
    });
  });

  test("Bug 69 (HomeView & BusinessView): Scorecard validation badge, hasRealTestBinding, orphan capabilities, and case-insensitive selection", async () => {
    // 1. hasRealTestBinding helper
    expect(hasRealTestBinding("tests/test_app.py::test_ok")).toBe(true);
    expect(hasRealTestBinding("")).toBe(false);
    expect(hasRealTestBinding("   ")).toBe(false);
    expect(hasRealTestBinding("N/A")).toBe(false);
    expect(hasRealTestBinding("n/a")).toBe(false);
    expect(hasRealTestBinding("TBD")).toBe(false);
    expect(hasRealTestBinding("tbd")).toBe(false);
    expect(hasRealTestBinding("None")).toBe(false);
    expect(hasRealTestBinding(null)).toBe(false);

    // 2. Governance Health Scorecard badge: blocking errors, warnings-only, and clean
    const errData = buildGenericPortalData({
      governance_health: {
        ...buildGenericPortalData().governance_health!,
        validation: { is_clean: false, error_count: 2, warning_count: 0 },
      },
    });
    const cHomeErr = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: errData },
        React.createElement(HomeView, {
          data: errData,
          onNavigateTab: vi.fn(),
          onInspectSpec: vi.fn(),
        })
      )
    );
    const govCardErr = cHomeErr.querySelector("#governanceHealthCard")!;
    expect(govCardErr.textContent).toContain("2 Validation Errors");
    expect(govCardErr.textContent).not.toContain("Zero Advisory Warnings");
    expect(govCardErr.innerHTML).toContain("bg-red-500/15");
    // HomeView invariant row: only the first rule has a real binding; the TBD rule must NOT be Test Verified
    expect((cHomeErr.textContent || "").match(/Test Verified/g)?.length).toBe(1);

    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
    mountedContainer!.remove();
    mountedContainer = null;

    const warnData = buildGenericPortalData({
      governance_health: {
        ...buildGenericPortalData().governance_health!,
        validation: { is_clean: true, error_count: 0, warning_count: 3 },
      },
    });
    const cHomeWarn = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: warnData },
        React.createElement(HomeView, {
          data: warnData,
          onNavigateTab: vi.fn(),
          onInspectSpec: vi.fn(),
        })
      )
    );
    const govCardWarn = cHomeWarn.querySelector("#governanceHealthCard")!;
    expect(govCardWarn.textContent).toContain("3 Advisory Warnings");
    expect(govCardWarn.innerHTML).toContain("bg-amber-500/15");

    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
    mountedContainer!.remove();
    mountedContainer = null;

    // 3. BusinessView: orphan capabilities, all 4 Test Verified sites, and case-insensitive initialSelectedId
    const bizData = buildGenericPortalData();
    const cBiz = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: bizData },
        React.createElement(BusinessView, {
          data: bizData,
          initialSelectedId: "pol-sec",
          initialSelectedNonce: 1,
        })
      )
    );
    // Case-insensitive "pol-sec" opens Policy drawer; policy has 1 real binding & 1 "none" -> 1 Test Verified in table + 1 in Policy drawer = 2 total
    expect(document.body.textContent).toContain("Enforced Policy Rules (2)");
    const rulesTableText = cBiz.querySelector("#businessRulesTable")!.textContent || "";
    expect(rulesTableText.match(/Test Verified/g)?.length).toBe(1);
    expect(rulesTableText).toContain("Declared");
    expect((document.body.textContent || "").match(/Test Verified/g)?.length).toBe(2);

    // Orphan capability CAP-ORPHAN renders under Other Capabilities and opens on click
    const orphanSec = cBiz.querySelector("#businessOrphanCapabilities")!;
    expect(orphanSec).not.toBeNull();
    expect(orphanSec.textContent).toContain("Other Capabilities");
    expect(orphanSec.textContent).toContain("Standalone Audit Export");

    // Re-render with lowercase capability ID "cap-invoice" -> opens Capability drawer with only 1 real Test Verified (+ 1 in rules table = 2 total)
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data: bizData },
          React.createElement(BusinessView, {
            data: bizData,
            initialSelectedId: "cap-invoice",
            initialSelectedNonce: 2,
          })
        )
      );
    });
    expect(document.body.textContent).toContain("Verified Rules (2)");
    expect((document.body.textContent || "").match(/Test Verified/g)?.length).toBe(2);

    // Lowercase invariant ID opens Invariant drawer with NO Test Verified badge for "  tbd  " (only 1 in rules table)
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data: bizData },
          React.createElement(BusinessView, {
            data: bizData,
            initialSelectedId: invId("AUTH-002").toLowerCase(),
            initialSelectedNonce: 3,
          })
        )
      );
    });
    expect(document.body.textContent).toContain("Pending test verification rule.");
    expect((document.body.textContent || "").match(/Test Verified/g)?.length).toBe(1);
  });

  test("Bug 69 (MemoryView & ExplorationsView): expires_at footer without stray dot and case-insensitive selection", async () => {
    const data = buildGenericPortalData();

    // MemoryView: expires_at-only card renders Expires without leading '•', targeted card renders '• Expires', lowercase selection works
    const cMem = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(MemoryView, {
          data,
          initialSelectedId: "mem-expires-only",
          initialSelectedNonce: 1,
        })
      )
    );
    const expiresOnlyCard = cMem.querySelector('[data-memory-card="MEM-EXPIRES-ONLY"]')!;
    expect(expiresOnlyCard.textContent).toContain("Expires 2026-12-31");
    expect(expiresOnlyCard.textContent).not.toContain("• Expires 2026-12-31");

    const targetedCard = cMem.querySelector('[data-memory-card="MEM-WITH-TARGET"]')!;
    expect(targetedCard.textContent).toContain("• Expires 2027-01-15");

    // Drawer opened via lowercase initialSelectedId
    expect(document.body.textContent).toContain("Hold migrations during Q4 freeze.");

    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
    mountedContainer!.remove();
    mountedContainer = null;

    // ExplorationsView: lowercase initialSelectedId opens drawer
    await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(ExplorationsView, {
          data,
          initialSelectedId: "exp-001",
          initialSelectedNonce: 1,
        })
      )
    );
    expect(document.body.textContent).toContain("Local caching reduces latency.");
  });

  test("Bug 69 (App.tsx): live sync retry on failed /api/data, sequence-safe ordering, HTTP error offline state, and persona decision routing", async () => {
    vi.useFakeTimers();
    try {
      const dataV1 = buildGenericPortalData({
        overview: { ...buildGenericPortalData().overview, system_title: "Acme Title V1" },
      });
      const dataV2 = buildGenericPortalData({
        overview: { ...buildGenericPortalData().overview, system_title: "Acme Title V2" },
      });
      const dataV3 = buildGenericPortalData({
        overview: { ...buildGenericPortalData().overview, system_title: "Acme Title V3" },
      });

      // Disable EventSource so App uses fallback polling deterministically
      vi.stubGlobal("EventSource", undefined);

      let versionCall = 0;
      let dataCall = 0;
      let slowV2Signal: AbortSignal | undefined;
      let resolveSlowV2!: (resp: Response) => void;

      const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url === "/api/drift") {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({ is_clean: true, drift_detected: false }),
          } as unknown as Response);
        }
        if (url === "/api/version") {
          versionCall += 1;
          if (versionCall === 1) {
            return Promise.resolve({
              ok: true,
              status: 200,
              json: async () => ({ count: 1, max_mtime_ns: 100, total_size: 10 }),
            } as unknown as Response);
          }
          if (versionCall === 2) {
            // HTTP 500 -> must trigger Offline state
            return Promise.resolve({
              ok: false,
              status: 500,
              json: async () => ({}),
            } as unknown as Response);
          }
          if (versionCall === 3) {
            // Version changed to sig2 -> /api/data will fail (500), lastSig must NOT advance
            return Promise.resolve({
              ok: true,
              status: 200,
              json: async () => ({ count: 2, max_mtime_ns: 200, total_size: 20 }),
            } as unknown as Response);
          }
          if (versionCall === 4) {
            // Same sig2 -> must RETRY /api/data (and this one will stay slow)
            return Promise.resolve({
              ok: true,
              status: 200,
              json: async () => ({ count: 2, max_mtime_ns: 200, total_size: 20 }),
            } as unknown as Response);
          }
          // sig3 -> newer fast reload
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({ count: 3, max_mtime_ns: 300, total_size: 30 }),
          } as unknown as Response);
        }
        if (url === "/api/data") {
          dataCall += 1;
          if (dataCall === 1) {
            return Promise.resolve({
              ok: true,
              status: 200,
              json: async () => dataV1,
            } as unknown as Response);
          }
          if (dataCall === 2) {
            // Transient 500 during sig2 reload
            return Promise.resolve({
              ok: false,
              status: 500,
              json: async () => ({}),
            } as unknown as Response);
          }
          if (dataCall === 3) {
            // Slow sig2 retry (will resolve AFTER sig3)
            slowV2Signal = init?.signal ?? undefined;
            return new Promise<Response>((res) => {
              resolveSlowV2 = res;
            });
          }
          // Fast sig3 response
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => dataV3,
          } as unknown as Response);
        }
        return Promise.resolve({ ok: false, status: 404, json: async () => ({}) } as unknown as Response);
      });
      vi.stubGlobal("fetch", fetchMock);

      const container = await mountElement(React.createElement(App));
      await React.act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(container.textContent).toContain("Acme Title V1");
      expect(container.textContent).toContain("Live");

      // Poll #2: /api/version returns HTTP 500 -> status flips to Offline
      await React.act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(container.textContent).toContain("Offline");

      // Poll #3: sig2 arrives, /api/data fails with 500 -> stays on V1, lastSig NOT advanced
      await React.act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(dataCall).toBe(2);
      expect(container.textContent).toContain("Acme Title V1");

      // Poll #4: same sig2 arrives again -> retries /api/data (call #3, stays pending)
      await React.act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(dataCall).toBe(3);

      // Poll #5: sig3 arrives -> starts call #4 which resolves immediately to V3
      await React.act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(dataCall).toBe(4);
      expect(slowV2Signal?.aborted).toBe(true);
      expect(container.textContent).toContain("Acme Title V3");

      // Late resolution of stale call #3 (V2) must NOT overwrite V3!
      await React.act(async () => {
        resolveSlowV2({
          ok: true,
          status: 200,
          json: async () => dataV2,
        } as unknown as Response);
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(container.textContent).toContain("Acme Title V3");
      expect(container.textContent).not.toContain("Acme Title V2");

      // Persona decision navigation via SPEC_NAV_EVENT routes to BusinessView and selects PER-BUYER
      await React.act(async () => {
        window.dispatchEvent(new CustomEvent(SPEC_NAV_EVENT, { detail: { target: "DEC-PER-001" } }));
      });
      expect(window.location.hash).toBe("#/business/PER-BUYER");
      expect(document.body.textContent).toContain("Procurement Lead");
    } finally {
      vi.useRealTimers();
    }
  });

  test("F3: sanitizeMermaidCode blocks asymmetric indent, BOM, NBSP, and click-smuggled YAML frontmatter", async () => {
    const payloads = [
      "  ---\nconfig:\n  theme: forest\n  securityLevel: loose\n---\nflowchart TD\n  A --> B",
      "---\nconfig:\n  theme: forest\n  securityLevel: loose\n  ---\nflowchart TD\n  A --> B",
      "\uFEFF---\nconfig:\n  theme: forest\n  securityLevel: loose\n---\nflowchart TD\n  A --> B",
      "\u00a0---\nconfig:\n  theme: forest\n  securityLevel: loose\n---\nflowchart TD\n  A --> B",
      '\uFEFFclick A "javascript:alert(1)"\n\u00a0  ---\nconfig:\n  theme: forest\n  securityLevel: loose\n---\nflowchart TD\n  A --> B',
    ];
    mermaid.initialize({ startOnLoad: false, securityLevel: "strict" });
    for (const raw of payloads) {
      const cleaned = sanitizeMermaidCode(raw);
      expect(cleaned).toBe("flowchart TD\n  A --> B");
      expect(cleaned).not.toContain("securityLevel");
      expect(cleaned).not.toContain("theme: forest");
      expect(cleaned).not.toContain("javascript:");
      await expect(mermaid.parse(cleaned)).resolves.toBeTruthy();
    }
  });

  test("F6 (App.tsx): fallback polling does not abort an in-flight /api/data reload for the same version signature", async () => {
    vi.useFakeTimers();
    try {
      const dataV1 = buildGenericPortalData({
        overview: { ...buildGenericPortalData().overview, system_title: "Acme Slow V1" },
      });
      const dataV2 = buildGenericPortalData({
        overview: { ...buildGenericPortalData().overview, system_title: "Acme Slow V2" },
      });

      vi.stubGlobal("EventSource", undefined);

      let versionCall = 0;
      let dataCall = 0;
      let slowV2Signal: AbortSignal | undefined;
      let resolveSlowV2!: (resp: Response) => void;

      const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url === "/api/drift") {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({ is_clean: true, drift_detected: false }),
          } as unknown as Response);
        }
        if (url === "/api/version") {
          versionCall += 1;
          if (versionCall === 1) {
            return Promise.resolve({
              ok: true,
              status: 200,
              json: async () => ({ count: 1, max_mtime_ns: 100, total_size: 10 }),
            } as unknown as Response);
          }
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({ count: 2, max_mtime_ns: 200, total_size: 20 }),
          } as unknown as Response);
        }
        if (url === "/api/data") {
          dataCall += 1;
          if (dataCall === 1) {
            return Promise.resolve({
              ok: true,
              status: 200,
              json: async () => dataV1,
            } as unknown as Response);
          }
          slowV2Signal = init?.signal ?? undefined;
          return new Promise<Response>((res) => {
            resolveSlowV2 = res;
          });
        }
        return Promise.resolve({ ok: false, status: 404, json: async () => ({}) } as unknown as Response);
      });
      vi.stubGlobal("fetch", fetchMock);

      const container = await mountElement(React.createElement(App));
      await React.act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(container.textContent).toContain("Acme Slow V1");
      expect(dataCall).toBe(1);

      // Poll #2 (t=3s): sig2 arrives -> starts slow /api/data call #2
      await React.act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(dataCall).toBe(2);
      expect(slowV2Signal?.aborted).toBe(false);

      // Poll #3 (t=6s): same sig2 arrives again while call #2 is still in flight -> must NOT abort or restart
      await React.act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(versionCall).toBe(3);
      expect(dataCall).toBe(2);
      expect(slowV2Signal?.aborted).toBe(false);

      // Resolving slow call #2 applies V2 cleanly
      await React.act(async () => {
        resolveSlowV2({
          ok: true,
          status: 200,
          json: async () => dataV2,
        } as unknown as Response);
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(container.textContent).toContain("Acme Slow V2");
    } finally {
      vi.useRealTimers();
    }
  });

  test("F7: SpecReader, ArchitectureView, and DesignView use hasRealTestBinding to reject placeholder bindings", async () => {
    const baseData = buildGenericPortalData();

    // 1. SpecReader: only real test_binding shows "Test Verified"; TBD / none / N/A do not
    const cSpec = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: baseData },
        React.createElement(SpecReader, {
          spec: {
            id: "CAP-READER-RULES",
            title: "Reader Rules Spec",
            type: "product/capability",
            path: "eidos/domains/billing/capabilities/reader.adoc",
            body: "",
            frontmatter: {
              invariants: [
                { id: invId("SR-REAL"), rule: "Real spec binding.", test_binding: "tests/test_sr.py::test_ok" },
                { id: invId("SR-TBD"), rule: "Placeholder TBD.", test_binding: "TBD" },
                { id: invId("SR-NONE"), rule: "Placeholder none.", test_binding: "none" },
                { id: invId("SR-NA"), rule: "Placeholder N/A.", test_binding: "N/A" },
              ],
            },
          },
        })
      )
    );
    expect((cSpec.textContent || "").match(/Test Verified/g)?.length).toBe(1);

    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
    mountedContainer!.remove();
    mountedContainer = null;

    // 2. ArchitectureView: container & internal component invariants reject TBD / none / N/A
    vi.spyOn(mermaid, "render").mockResolvedValue({
      svg: '<svg viewBox="0 0 100 100"></svg>',
      diagramType: "flowchart",
    });
    const archData = buildGenericPortalData({
      components: [
        {
          id: "CNT-APP",
          title: "Core App Service",
          container_type: "service",
          runtime: "Python 3.12",
          source_path: "src/app",
          invariants: [
            { id: invId("CNT-REAL"), rule: "Container real rule.", test_binding: "tests/test_cnt.py::test_ok" },
            { id: invId("CNT-TBD"), rule: "Container placeholder TBD.", test_binding: "TBD" },
            { id: invId("CNT-NA"), rule: "Container placeholder N/A.", test_binding: "N/A" },
          ],
          internal_components: [
            {
              id: "CMP-AUTH",
              title: "Auth Module",
              responsibility: "Validates session tokens.",
              invariants: [
                { id: invId("CMP-REAL"), rule: "Component real rule.", test_binding: "tests/test_cmp.py::test_ok" },
                { id: invId("CMP-NONE"), rule: "Component placeholder none.", test_binding: "none" },
              ],
            },
          ],
          dependencies: { internal_containers: [], external_services: [] },
          contracts: { provides: [], consumes: [] },
        },
      ],
    });
    await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: archData },
        React.createElement(ArchitectureView, {
          data: archData,
          initialComponentId: "CNT-APP",
          initialComponentNonce: 1,
        })
      )
    );
    const drawer = document.getElementById("c4InspectorDrawer")!;
    expect(drawer).not.toBeNull();
    expect(drawer.textContent).toContain("Container real rule.");
    expect(drawer.textContent).toContain("Container placeholder TBD.");
    expect(drawer.textContent).toContain("Component real rule.");
    expect(drawer.textContent).toContain("Component placeholder none.");
    expect((drawer.textContent || "").match(/Test Verified/g)?.length).toBe(2);

    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
    mountedContainer!.remove();
    mountedContainer = null;

    // 3. DesignView: UI component cards reject TBD / none / N/A and check all invariants
    const designData = buildGenericPortalData({
      ui_components: [
        {
          id: "UIC-BTN-REAL",
          title: "Verified Button",
          design_system: "DS-ACME",
          category: "action",
          invariants: [
            { id: invId("UIC-REAL"), rule: "Real UI binding.", test_binding: "tests/test_ui.py::test_btn" },
          ],
        },
        {
          id: "UIC-BTN-SECOND-REAL",
          title: "Multi-Rule Button",
          design_system: "DS-ACME",
          category: "action",
          invariants: [
            { id: invId("UIC-TBD-FIRST"), rule: "Placeholder first.", test_binding: "TBD" },
            { id: invId("UIC-REAL-SECOND"), rule: "Real second binding.", test_binding: "tests/test_ui.py::test_focus" },
          ],
        },
        {
          id: "UIC-BTN-TBD",
          title: "Pending Button",
          design_system: "DS-ACME",
          category: "action",
          invariants: [
            { id: invId("UIC-TBD"), rule: "Placeholder TBD.", test_binding: "TBD" },
          ],
        },
        {
          id: "UIC-BTN-NONE",
          title: "Unbound Button",
          design_system: "DS-ACME",
          category: "action",
          invariants: [
            { id: invId("UIC-NONE"), rule: "Placeholder none.", test_binding: "none" },
            { id: invId("UIC-NA"), rule: "Placeholder N/A.", test_binding: "N/A" },
          ],
        },
      ],
    });
    const cDesign = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: designData },
        React.createElement(DesignView, { data: designData })
      )
    );
    expect(cDesign.textContent).toContain("Verified Button");
    expect(cDesign.textContent).toContain("Multi-Rule Button");
    expect(cDesign.textContent).toContain("Pending Button");
    expect(cDesign.textContent).toContain("Unbound Button");
    expect((cDesign.textContent || "").match(/Test Verified/g)?.length).toBe(2);
  });
});
