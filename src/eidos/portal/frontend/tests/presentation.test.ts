import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import { App } from "@/App";
import { NavigationRail } from "@/components/layout/NavigationRail";
import { CommandDialog, type CommandItem } from "@/components/ui/command";
import { MarkdownRenderer } from "@/components/ui/MarkdownRenderer";
import { SpecReader } from "@/components/ui/SpecReader";
import { HomeView } from "@/components/views/HomeView";
import { BusinessView } from "@/components/views/BusinessView";
import { ArchitectureView } from "@/components/views/ArchitectureView";
import { DesignView } from "@/components/views/DesignView";
import { DeltasView } from "@/components/views/DeltasView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { MemoryView } from "@/components/views/MemoryView";
import { ShieldCheck } from "lucide-react";
import { CatalogView } from "@/components/views/CatalogView";
import {
  buildCatalogHierarchy,
  flattenOrderedSpecs,
} from "@/components/views/catalog/catalogTree";
import { EntityMemoriesStrip, MemoryFreshnessIcon } from "@/components/ui/EntityMemoriesStrip";
import {
  EntityLabelProvider,
  buildEntityLabelIndex,
  extractHeadingSearchText,
  formatCommandCategory,
  formatContainerType,
  formatDeltaKind,
  formatDisplayTitle,
  formatFlowType,
  formatHumanProse,
  formatMemoryCategory,
  formatMemoryFreshness,
  formatMemoryFreshnessReason,
  formatMutationOperation,
  formatProtocol,
  formatSeverity,
  formatSpecType,
  formatStatus,
  formatTabLabel,
  hasRealTestBinding,
  humanizeInvariantTitle,
  humanizeToken,
  humanizeTokenPath,
  isArchivedSpecItem,
  looksLikeRawEntityId,
  resolveEntityTitle,
} from "@/lib/presentation";
import type { PortalData } from "@/types";
import {
  RAW_ENTITY_ID_RE,
  makePortalData,
  makeSpecItem,
  mountElement,
  setInputValue,
  unmountAllMounted,
  waitUi,
} from "./helpers";

afterEach(async () => {
  await unmountAllMounted();
  delete (window as { __EIDOS_DATA__?: PortalData }).__EIDOS_DATA__;
  window.history.replaceState(null, "", "#/");
  vi.restoreAllMocks();
});

function extractVisibleText(html: string): string {
  return html
    .replace(/<script[\s\S]*?<\/script>/gi, " ")
    .replace(/<style[\s\S]*?<\/style>/gi, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#x27;/g, "'")
    .replace(/\s+/g, " ")
    .trim();
}

function extractUserFacingAttributes(html: string): string[] {
  const attrs: string[] = [];
  const re = /\b(?:title|placeholder|aria-label)="([^"]*)"/gi;
  let match: RegExpExecArray | null;
  while ((match = re.exec(html)) !== null) {
    attrs.push(
      match[1]
        .replace(/&amp;/g, "&")
        .replace(/&lt;/g, "<")
        .replace(/&gt;/g, ">")
        .replace(/&quot;/g, '"')
        .replace(/&#x27;/g, "'")
    );
  }
  return attrs;
}

const RAW_SCHEMA_TYPE_RE =
  /\b(?:product|tech|design|delta|agent)\/(?:system|domain|capability|policy|persona|exploration|architecture|security|container|component|contract|ui-component|client|screen|flow|mutation|memory)\b/i;

const BANNED_JARGON = [
  "DDD Strategic Layer",
  "Whitebox",
  "W3C DTCG",
  "SSE Live Stream",
  "POL-002 Traceability",
  "1–2 Hop Graph BFS",
  "1-2 Hop Graph BFS",
  "Zero ADR Policy",
  "Planned Mode",
  "SCR-PORTAL-BUSINESS",
  "JTBD",
  "Schema Conformance",
  "Inspect Raw YAML",
];

function buildFixture(): PortalData {
  return makePortalData({
    overview: {
      system_id: "SYS-ACME-001",
      system_title: "Acme Commerce Platform",
      total_specs: 14,
      valid_specs: 13,
      is_clean: false,
      flows_count: 1,
      explorations_count: 1,
      memories_count: 3,
      active_memories_count: 2,
      domains_count: 1,
      capabilities_count: 1,
      policies_count: 1,
      personas_count: 1,
      components_count: 2,
      deltas_count: 1,
      invariants_count: 1,
      decisions_count: 1,
    },
    validation: {
      is_clean: false,
      total_docs: 14,
      valid_docs: 13,
      schema_errors: {
        "specs/architecture/containers/web.md": ["Missing summary section"],
      },
    },
    specs: [
      makeSpecItem({
        id: "SYS-ACME-001",
        title: "Acme Commerce Platform",
        type: "product/system",
        path: "specs/system.md",
        frontmatter: { id: "SYS-ACME-001", domain: "DOM-EXPERIENCE-WEB", status: "active" },
        body: "System overview body.",
      }),
      makeSpecItem({
        id: "DOM-EXPERIENCE-WEB",
        title: "Experience & Storefront",
        type: "product/domain",
        path: "specs/domains/experience/domain.md",
        frontmatter: { id: "DOM-EXPERIENCE-WEB", status: "active" },
        body: "Domain body.",
      }),
      makeSpecItem({
        id: "CAP-WEB-STOREFRONT",
        title: "Interactive Web Storefront",
        type: "product/capability",
        path: "specs/domains/experience/capabilities/web-storefront.md",
        frontmatter: {
          id: "CAP-WEB-STOREFRONT",
          domain: "DOM-EXPERIENCE-WEB",
          container: "CNT-ACME-WEB",
          status: "active",
        },
        body: "Capability body.",
      }),
      makeSpecItem({
        id: "CNT-ACME-WEB",
        title: "Acme Web Application",
        type: "tech/container",
        path: "specs/architecture/containers/web.md",
        is_valid: false,
        frontmatter: { id: "CNT-ACME-WEB", domain: "DOM-EXPERIENCE-WEB", status: "active" },
        body: "Container body.",
      }),
      makeSpecItem({
        id: "UIC-APP-SHELL",
        title: "Application Shell",
        type: "design/ui-component",
        path: "specs/design/systems/acme/components/app-shell.md",
        frontmatter: { id: "UIC-APP-SHELL", status: "active" },
        body: "UI component body.",
      }),
    ],
    components: [
      {
        id: "CNT-ACME-WEB",
        title: "Acme Web Application",
        domain: "DOM-EXPERIENCE-WEB",
        container_type: "web_app",
        runtime: "React / TypeScript",
        source_path: "src/acme/web/generator.py",
        dependencies: { internal_containers: ["CNT-ACME-API"], external_services: [] },
        contracts: { provides: ["CTR-ACME-HTTP"], consumes: [] },
        internal_components: [
          {
            id: "CMP-WEB-ASSETS",
            title: "Web Frontend Assets",
            responsibility: "Renders interactive storefront screens.",
            file_path: "src/acme/web/frontend/src/App.tsx",
            spec_path: "specs/architecture/components/web-assets.md",
            invariants: [
              {
                id: "INV-WEB-HUMAN-READABLE-UI",
                rule: "Always render human-readable titles and labels.",
                test_binding: "tests/test_web.py::test_web_human_readable_ui",
              },
            ],
          },
        ],
      },
      {
        id: "CNT-ACME-API",
        title: "Core Commerce Engine",
        domain: "DOM-EXPERIENCE-WEB",
        container_type: "library",
        runtime: "Python",
        source_path: "src/acme/core.py",
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: [], consumes: [] },
        internal_components: [],
      },
    ],
    contracts: [
      {
        id: "CTR-ACME-HTTP",
        title: "Storefront HTTP Interface",
        container: "CNT-ACME-WEB",
        protocol: "http_json",
        specification_file: "",
        description: "Contract documentation.",
      },
    ],
    domains: [
      {
        id: "DOM-EXPERIENCE-WEB",
        title: "Experience & Storefront",
        mission: "Experience domain description.",
        classification: "core",
        path: "specs/domains/experience/domain.md",
        capabilities: ["CAP-WEB-STOREFRONT"],
        body: "Experience domain description.",
      },
    ],
    capabilities: [
      {
        id: "CAP-WEB-STOREFRONT",
        title: "Interactive Web Storefront",
        domain: "DOM-EXPERIENCE-WEB",
        summary: "Capability details.",
        status: "active",
        version: "1.3.0",
        path: "specs/domains/experience/capabilities/web-storefront.md",
        business: {
          personas: ["PER-SOFTWARE-ENGINEER"],
          policies: ["POL-DEMO-GIT-SOURCE"],
        },
        technical: {
          containers: ["CNT-ACME-WEB"],
          contracts: ["CTR-ACME-HTTP"],
        },
        invariants: [
          {
            id: "INV-WEB-HUMAN-READABLE-UI",
            rule: "Always render human-readable titles and labels.",
            test_binding: "tests/test_web.py::test_web_human_readable_ui",
          },
        ],
        body: "Capability details.",
      },
    ],
    personas: [
      {
        id: "PER-SOFTWARE-ENGINEER",
        title: "Software Engineer",
        role: "Human Architect",
        archetype: "human_architect",
        path: "specs/personas/software-engineer.md",
        body: "Engineer persona details.",
      },
    ],
    policies: [
      {
        id: "POL-DEMO-GIT-SOURCE",
        title: "Git as Single Source of Truth",
        category: "governance",
        severity: "blocking",
        status: "active",
        path: "specs/policies/git-source.md",
        invariants: [
          {
            id: "INV-GIT-SOURCE",
            rule: "Specs live in Git.",
            test_binding: "tests/test_core.py::test_git_source",
          },
        ],
        body: "Policy details.",
      },
    ],
    invariants: [
      {
        id: "INV-WEB-HUMAN-READABLE-UI",
        title: "Web Human Readable UI",
        source_title: "Interactive Web Storefront",
        source_type: "capability",
        category: "usability",
        rule: "Always render human-readable titles and labels.",
        test_binding: "tests/test_web.py::test_web_human_readable_ui",
        path: "specs/domains/experience/capabilities/web-storefront.md",
      },
    ],
    decisions: [
      {
        id: "DEC-WEB-HUMAN-FIRST-PRESENTATION",
        title: "Human-First Presentation Layer",
        source_id: "CNT-ACME-WEB",
        source_type: "container",
        decision: "Render human titles while keeping canonical IDs internal.",
        rationale: "Improves readability for every stakeholder.",
      },
    ],
    deltas: {
      proposed: [
        {
          id: "DLT-2026-140-CLEAN-UI",
          title: "Remove Slugs and Technical Jargon Across the App",
          status: "in_review",
          kind: "enabler",
          motivation: "Keep every screen approachable.",
          vcs: { branch: "feat/clean-ui" },
          path: "specs/deltas/dlt-2026-140-clean-ui.md",
          mutations: [
            {
              operation: "modify",
              target: "CNT-ACME-WEB",
              details: "Use human titles everywhere.",
              expect: { frontmatter: { status: "active" } },
            },
          ],
          affects: {
            containers: ["CNT-ACME-WEB"],
            capabilities: ["CAP-WEB-STOREFRONT"],
          },
          body: "Change proposal body.",
        },
      ],
    },
    explorations: [
      {
        id: "EXP-2026-006",
        title: "Readable Navigation Research",
        status: "in_progress",
        hypothesis: "How can every view avoid raw identifiers?",
        path: "specs/explorations/exp-2026-006.md",
        resulting_deltas: ["DLT-2026-140-CLEAN-UI"],
        decision: { outcome: "adopted", resulting_deltas: ["DLT-2026-140-CLEAN-UI"] },
        body: "Exploration findings.",
      },
    ],
    design_systems: [
      {
        id: "DS-ACME",
        title: "Acme Design System",
        brand_name: "Acme",
        tokens: {
          color: {
            brand: {
              primary: { $value: "#2563eb", $type: "color", $description: "Primary action blue" },
            },
          },
          spacing: {
            card_padding: { $value: "16px", $type: "dimension" },
          },
          border: {
            radius: {
              card_lg: { $value: "12px", $type: "dimension" },
            },
          },
          typography: {
            font_family: {
              sans_body: { $value: "Inter, sans-serif", $type: "fontFamily" },
            },
          },
        },
      },
    ],
    clients: [
      {
        id: "CLT-ACME-WEB",
        title: "Acme Web Application",
        platform: "web_app",
        container: "CNT-ACME-WEB",
        design_system: "DS-ACME",
        screens: ["SCR-ACME-HOME"],
        capabilities: ["CAP-WEB-STOREFRONT"],
      },
    ],
    ui_components: [
      {
        id: "UIC-APP-SHELL",
        title: "Application Shell",
        design_system: "DS-ACME",
        category: "layout_chrome",
        variants: [{ name: "focused-prose", description: "Readable editorial width." }],
        states: [{ name: "mobile_drawer_open", description: "Navigation drawer expanded." }],
        invariants: [
          {
            id: "INV-SHELL-A11Y",
            rule: "Keyboard navigation works.",
            test_binding: "tests/test_web.py::test_shell_a11y",
          },
        ],
      },
    ],
    screens: [
      {
        id: "SCR-ACME-HOME",
        title: "Overview Screen",
        route: "/",
        path: "specs/design/clients/acme-web/screens/acme-home.md",
        slots: {
          hero_archetype_banner: "UIC-APP-SHELL",
        },
        states: [{ name: "loading", description: "Loading documentation." }],
        capabilities: ["CAP-WEB-STOREFRONT"],
      },
    ],
    flows: [
      {
        id: "FLOW-WEB-EXPLORATION",
        title: "Storefront Exploration Flow",
        flow_type: "client_internal",
        clients: ["CLT-ACME-WEB"],
        capabilities: ["CAP-WEB-STOREFRONT"],
        mermaid: "sequenceDiagram\n  participant User",
      },
    ],
    edges: [{ source: "CNT-ACME-WEB", target: "CNT-ACME-API", type: "depends_on" }],
    memories: [
      {
        id: "MEM-REAL-DB-TESTS-A1B2",
        title: "Use real temporary storage in integration tests",
        category: "feedback",
        status: "active",
        summary: "Always construct a real temporary database instead of mocking storage queries.",
        targets: {
          entities: ["CNT-ACME-WEB", "DOM-EXPERIENCE-WEB", "CAP-WEB-STOREFRONT"],
          paths: ["src/acme/web/*.ts"],
        },
        verified_at: "2026-11-24",
        verified_commit: "abc1234",
        expires_at: null,
        promoted_to: null,
        freshness: "fresh",
        freshness_reason: "0 commit(s) on target path(s) since abc1234",
        is_archived: false,
        path: "specs/memory/mem-real-db-tests-a1b2.md",
        relative_path: "specs/memory/mem-real-db-tests-a1b2.md",
        body: "## Guidance\nUse temporary databases.",
      },
      {
        id: "MEM-RELEASE-FREEZE-C3D4",
        title: "Checkout release window freeze",
        category: "project",
        status: "active",
        summary: "Avoid breaking payment checkout contracts during the Q4 freeze.",
        targets: {
          entities: ["CNT-ACME-API"],
          paths: ["specs/architecture/containers/web.md"],
        },
        verified_at: "2026-11-01",
        verified_commit: "def5678",
        expires_at: "2026-11-15",
        promoted_to: null,
        freshness: "stale",
        freshness_reason:
          "missing target entity ID(s): CMP-REMOVED-MODULE and specs/architecture/containers/web.md and tests/test_checkout.py",
        is_archived: false,
        path: "specs/memory/mem-release-freeze-c3d4.md",
        relative_path: "specs/memory/mem-release-freeze-c3d4.md",
        body: "## Guidance\nCoordinate freezes before merging.",
      },
      {
        id: "MEM-PROMOTED-NOTE-E5F6",
        title: "Strict storage security guideline",
        category: "feedback",
        status: "promoted",
        summary: "Promoted into formal governance policy.",
        targets: { entities: [], paths: [] },
        verified_at: "2026-10-15",
        verified_commit: null,
        expires_at: null,
        promoted_to: "POL-ZERO-TRUST",
        freshness: "archived",
        freshness_reason: "",
        is_archived: true,
        path: "specs/memory/archive/mem-promoted-note-e5f6.md",
        relative_path: "specs/memory/archive/mem-promoted-note-e5f6.md",
        body: "## Guidance\nEnforced formally.",
      },
    ],
    memory_audit: {
      total: 3,
      active: 2,
      promoted: 1,
      archived: 1,
      fresh: 1,
      stale: 1,
      stale_memories: [
        {
          id: "MEM-RELEASE-FREEZE-C3D4",
          title: "Checkout release window freeze",
          reason: "missing target entity ID(s): CMP-REMOVED-MODULE",
        },
      ],
      duplicate_pairs: [
        {
          memory_a: "MEM-REAL-DB-TESTS-A1B2",
          memory_b: "MEM-RELEASE-FREEZE-C3D4",
          score: 0.62,
          method: "bm25",
        },
      ],
      spec_overlaps: [
        {
          memory_id: "MEM-REAL-DB-TESTS-A1B2",
          spec_id: "POL-ZERO-TRUST",
          spec_type: "product/policy",
          spec_title: "Zero Trust Access Policy",
          score: 0.64,
          method: "bm25",
        },
      ],
    },
    diagrams: {
      c4_context: 'graph TD\n  SYS["<b>Acme Commerce Platform</b><br/><i>Software System</i>"]',
      c4_containers: 'graph TD\n  CNT_ACME_WEB["<b>Acme Web Application</b><br/><i>Web App</i>"]',
      c4_components: {
        "CNT-ACME-WEB": 'graph TD\n  mod_CMP_WEB_ASSETS["<b>Web Frontend Assets</b>"]',
      },
    },
  });
}

describe("INV-PORTAL-HUMAN-READABLE-UI: presentation formatters", () => {
  test("humanizes tokens, schema types, enums, statuses, tabs, and entity references", () => {
    expect(looksLikeRawEntityId("CNT-ACME-WEB")).toBe(true);
    expect(looksLikeRawEntityId("MEM-REAL-DB-TESTS-A1B2")).toBe(true);
    expect(looksLikeRawEntityId("Acme Web Application")).toBe(false);

    expect(formatTabLabel("memory")).toBe("Team Memory");
    expect(formatSpecType("agent/memory")).toBe("Team Memory");
    expect(formatMemoryCategory("project")).toBe("Project Context");
    expect(formatMemoryFreshness("stale")).toBe("Needs Verification");
    expect(formatCommandCategory("memories")).toBe("Team Memory");

    expect(humanizeToken("mobile_drawer_open")).toBe("Mobile Drawer Open");
    expect(humanizeToken("http_json")).toBe("HTTP JSON");
    expect(humanizeToken("UIC-APP-SHELL")).toBe("App Shell");
    expect(humanizeTokenPath("color.brand.primary_bg")).toBe("Color · Brand · Primary Background");

    expect(formatDisplayTitle("PortalShell")).toBe("Portal Shell");
    expect(formatDisplayTitle("in_review")).toBe("In Review");
    expect(formatDisplayTitle("CNT-ACME-WEB", "CNT-ACME-WEB")).toBe("Acme Web");

    expect(formatTabLabel("deltas")).toBe("Changes");
    expect(formatTabLabel("catalog")).toBe("Catalog");
    expect(formatSpecType("tech/container")).toBe("Container");
    expect(formatSpecType("design/ui-component")).toBe("UI Component");
    expect(formatContainerType("web_app")).toBe("Web App");
    expect(formatProtocol("rest_http")).toBe("REST HTTP");
    expect(formatProtocol("code_interface")).toBe("Code Interface");
    expect(formatProtocol("wsdl")).toBe("WSDL");
    expect(formatProtocol("avro")).toBe("Avro");
    expect(formatProtocol("sql_ddl")).toBe("SQL DDL");
    expect(formatProtocol("trpc")).toBe("tRPC");
    expect(formatProtocol("websocket")).toBe("WebSocket");
    expect(formatProtocol("mcp")).toBe("MCP");
    expect(formatProtocol("other", "NATS JetStream")).toBe("NATS JetStream");
    expect(formatProtocol("http_json")).toBe("HTTP JSON");
    expect(formatStatus("in_review")).toBe("In Review");
    expect(formatDeltaKind("enabler")).toBe("Improvement");
    expect(formatFlowType("client_internal")).toBe("Single-Client Flow");
    expect(formatSeverity("blocking")).toBe("Mandatory");
    expect(formatCommandCategory("deltas")).toBe("Change");
    expect(formatMutationOperation("modify")).toBe("Update");

    const invPfx = "INV";
    expect(
      humanizeInvariantTitle({
        id: `${invPfx}-WEB-HUMAN-READABLE-UI`,
        title: `${invPfx}-WEB-HUMAN-READABLE-UI`,
      })
    ).toBe("Web Human Readable UI");

    const data = buildFixture();
    const index = buildEntityLabelIndex(data);
    expect(resolveEntityTitle("CNT-ACME-WEB", index)).toBe("Acme Web Application");
    expect(resolveEntityTitle("specs/domains/experience/capabilities/web-storefront.md", index)).toBe(
      "Interactive Web Storefront"
    );
    expect(resolveEntityTitle("SCR-UNINDEXED-CHECKOUT", index)).toBe("Unindexed Checkout");
    expect(resolveEntityTitle("MEM-REAL-DB-TESTS-A1B2", index)).toBe(
      "Use real temporary storage in integration tests"
    );
    const cleanedReason = formatMemoryFreshnessReason(
      "verified_commit abc1234 unreachable; missing target entity ID(s): ARCH-MISSING, CNT-ACME-WEB and eidos/memory/*.md and tests\\test_web.py; TTL expired",
      index
    );
    expect(cleanedReason).not.toMatch(RAW_ENTITY_ID_RE);
    expect(cleanedReason).not.toContain(".md");
    expect(cleanedReason).not.toContain("tests/test_");
    expect(cleanedReason).not.toContain("verified_commit");
    expect(cleanedReason).not.toContain("TTL");
    expect(cleanedReason).toContain("Acme Web Application");
    expect(cleanedReason).toContain("last verified revision");
  });
});

describe("INV-PORTAL-HUMAN-READABLE-UI: slug-free and jargon-free SSR across all portal views", () => {
  test("renders zero raw entity IDs, schema type slugs, backticks, raw paths, CSS colons, or banned jargon", () => {
    const data = buildFixture();
    const commandItems: CommandItem[] = [
      {
        id: "CNT-ACME-WEB",
        title: "Acme Web Application",
        subtitle: "Web App • Experience & Storefront",
        searchText: "CNT-ACME-WEB web_app",
        category: "components",
        raw: data.components[0],
      },
      {
        id: "DLT-2026-140-CLEAN-UI",
        title: "Remove Slugs and Technical Jargon Across the App",
        subtitle: "In Review • Improvement",
        searchText: "DLT-2026-140-CLEAN-UI",
        category: "deltas",
        raw: data.deltas.proposed[0],
      },
    ];

    const surfaces: Array<{ name: string; element: React.ReactElement }> = [
      {
        name: "NavigationRail",
        element: React.createElement(NavigationRail, {
          activeTab: "home",
          onTabChange: () => {},
          collapsed: false,
          onToggleCollapse: () => {},
          darkMode: false,
          onToggleDarkMode: () => {},
          onOpenCommand: () => {},
          totalSpecs: data.overview.total_specs,
          deltasCount: data.overview.deltas_count,
          explorationsCount: data.explorations?.length,
          memoriesCount: data.memories?.length,
          memoryAttentionCount: 1,
        }),
      },
      {
        name: "CommandDialog",
        element: React.createElement(CommandDialog, {
          open: true,
          onOpenChange: () => {},
          items: commandItems,
          onSelect: () => {},
        }),
      },
      {
        name: "SpecReader",
        element: React.createElement(SpecReader, {
          spec: data.specs[2],
        }),
      },
      {
        name: "HomeView",
        element: React.createElement(HomeView, {
          data,
          onNavigate: () => {},
          onOpenSpec: () => {},
        }),
      },
      {
        name: "BusinessView",
        element: React.createElement(BusinessView, { data }),
      },
      {
        name: "ArchitectureView",
        element: React.createElement(ArchitectureView, { data }),
      },
      {
        name: "DesignView",
        element: React.createElement(DesignView, { data }),
      },
      {
        name: "DeltasView",
        element: React.createElement(DeltasView, { data }),
      },
      {
        name: "ExplorationsView",
        element: React.createElement(ExplorationsView, { data }),
      },
      {
        name: "MemoryView (populated)",
        element: React.createElement(MemoryView, { data }),
      },
      {
        name: "MemoryView (open detail sheet)",
        element: React.createElement(MemoryView, {
          data,
          initialSelectedId: "MEM-RELEASE-FREEZE-C3D4",
        }),
      },
      {
        name: "MemoryView (empty)",
        element: React.createElement(MemoryView, {
          data: { ...data, memories: [], memory_audit: { ...data.memory_audit!, total: 0, active: 0, fresh: 0, stale: 0, duplicate_pairs: [], spec_overlaps: [] } },
        }),
      },
      {
        name: "EntityMemoriesStrip",
        element: React.createElement(EntityMemoriesStrip, {
          entityId: "CNT-ACME-WEB",
          memories: data.memories,
        }),
      },
      {
        name: "CatalogView",
        element: React.createElement(CatalogView, { data }),
      },
    ];

    for (const { name, element } of surfaces) {
      const html = renderToStaticMarkup(
        React.createElement(EntityLabelProvider, { data }, element)
      );
      const visibleText = extractVisibleText(html);
      const userAttrs = extractUserFacingAttributes(html).join(" | ");
      const combined = `${visibleText} || ${userAttrs}`;

      expect(visibleText, `${name} leaked raw entity ID in text: ${visibleText}`).not.toMatch(
        RAW_ENTITY_ID_RE
      );
      expect(userAttrs, `${name} leaked raw entity ID in tooltip/placeholder: ${userAttrs}`).not.toMatch(
        RAW_ENTITY_ID_RE
      );
      expect(combined, `${name} leaked raw schema type slug`).not.toMatch(RAW_SCHEMA_TYPE_RE);
      expect(visibleText, `${name} leaked literal backtick`).not.toContain("`");
      expect(combined, `${name} leaked raw .md path`).not.toContain(".md");
      expect(combined, `${name} leaked raw pytest test_binding`).not.toContain("tests/test_");
      expect(visibleText, `${name} leaked CSS state colon`).not.toMatch(
        /:(?:loading|mobile_drawer_open|populated)\b/i
      );

      for (const jargon of BANNED_JARGON) {
        expect(combined, `${name} leaked banned jargon "${jargon}"`).not.toContain(jargon);
      }
    }

    // Spot-check key human-readable labels appear on rendered surfaces
    const navHtml = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, surfaces[0].element)
    );
    expect(navHtml).toContain("Changes");
    expect(navHtml).toContain("Catalog");
    expect(navHtml).toContain("Search documentation");

    const archHtml = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, surfaces[5].element)
    );
    expect(archHtml).toContain("System Context");
    expect(archHtml).toContain("Acme Web Application");
    expect(archHtml).toContain("Web App");
    expect(archHtml).toContain("HTTP JSON");

    const catalogHtml = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, surfaces[surfaces.length - 1].element)
    );
    expect(catalogHtml).toContain("Category");
    expect(catalogHtml).toContain("Needs Attention");
    expect(catalogHtml).toContain("UI Component");
    expect(catalogHtml).not.toContain("uppercase font-mono");

    const memoryHtml = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, surfaces[9].element)
    );
    expect(memoryHtml).toContain("Team Operational Memory");
    expect(memoryHtml).toContain("Use real temporary storage in integration tests");
    expect(memoryHtml).toContain("Needs Verification");
    expect(memoryHtml).toContain("Acme Web Application");

    const emptyMemoryHtml = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, surfaces[11].element)
    );
    expect(emptyMemoryHtml).toContain("No Team Memories Recorded Yet");
    expect(emptyMemoryHtml).toContain("eidos memory add");
  });
});

describe("Presentation boundaries, entity label resolution, and CommandDialog search", () => {
  test("D-1 & helpers: strict ID boundaries, hasRealTestBinding, isArchivedSpecItem, extractHeadingSearchText, and MemoryFreshnessIcon", () => {
    const data = makePortalData({
      personas: [{ id: "PER-ADMIN", title: "Billing Administrator", role: "Admin", archetype: "admin" }],
      capabilities: [
        { id: "CAP-AUTH", title: "Tenant Authentication", domain: "DOM-BILLING", summary: "Auth." },
      ],
    });
    const index = buildEntityLabelIndex(data);

    // Lowercase hyphenated technical words must NEVER be detected or rewritten as entity IDs
    expect(looksLikeRawEntityId("per-thread")).toBe(false);
    expect(looksLikeRawEntityId("per-file")).toBe(false);
    expect(looksLikeRawEntityId("per-parse")).toBe(false);
    expect(looksLikeRawEntityId("flow-fullscreen")).toBe(false);
    expect(looksLikeRawEntityId("PER-ADMIN")).toBe(true);
    expect(looksLikeRawEntityId("CAP-AUTH")).toBe(true);

    const prose =
      "Uses per-thread locks, per-file caching, and data-flow-fullscreen mode for PER-ADMIN on CAP-AUTH.";
    const formatted = formatHumanProse(prose, index);
    expect(formatted).toContain("per-thread");
    expect(formatted).toContain("per-file");
    expect(formatted).toContain("data-flow-fullscreen");
    expect(formatted).toContain("Billing Administrator");
    expect(formatted).toContain("Tenant Authentication");

    // hasRealTestBinding rejects empty and placeholder values
    expect(hasRealTestBinding("tests/test_app.py::test_ok")).toBe(true);
    expect(hasRealTestBinding("")).toBe(false);
    expect(hasRealTestBinding("   ")).toBe(false);
    expect(hasRealTestBinding("N/A")).toBe(false);
    expect(hasRealTestBinding("n/a")).toBe(false);
    expect(hasRealTestBinding("TBD")).toBe(false);
    expect(hasRealTestBinding("tbd")).toBe(false);
    expect(hasRealTestBinding("None")).toBe(false);
    expect(hasRealTestBinding(null)).toBe(false);

    expect(
      isArchivedSpecItem({ path: "eidos/memory/mem-1.md", status: "promoted" }, "memory/archive/", [
        "promoted",
      ]),
    ).toBe(true);
    expect(
      isArchivedSpecItem({ path: "eidos/deltas/archive/dlt-1.md", status: "applied" }, "deltas/archive/"),
    ).toBe(true);
    expect(extractHeadingSearchText("# Title\nProse\n## Section One")).toBe("# Title ## Section One");
    expect(
      renderToStaticMarkup(React.createElement(MemoryFreshnessIcon, { freshness: "stale" })),
    ).toContain("svg");
  });

  test("resolveEntityTitle, buildEntityLabelIndex, and MarkdownRenderer disambiguate colliding basenames, .. paths, sourcePath, and eidos-root-relative catalogs", async () => {
    const data = makePortalData({
      overview: { system_id: "SYS-ACME", system_title: "Acme Commerce Platform" },
      specs: [
        makeSpecItem({ id: "SYS-ACME", title: "Acme Commerce Platform", type: "product/system", path: "eidos/system.md" }),
        makeSpecItem({ id: "ARCH-ACME", title: "System Architecture", type: "tech/architecture", path: "eidos/architecture/system-architecture.md" }),
        makeSpecItem({ id: "DOM-AUTH", title: "Auth Domain", type: "product/domain", path: "eidos/domains/auth/domain.md" }),
        makeSpecItem({ id: "DOM-BILLING", title: "Billing Operations", type: "product/domain", path: "eidos/domains/billing/domain.md" }),
        makeSpecItem({ id: "DOM-IDENTITY", title: "Identity Access", type: "product/domain", path: "eidos/domains/identity/domain.md" }),
        makeSpecItem({ id: "CNT-PORTAL-SVC", title: "Web Portal Container", type: "tech/container", path: "eidos/architecture/containers/portal.md" }),
        makeSpecItem({ id: "CNT-CHECKOUT-API", title: "Checkout Service", type: "tech/container", path: "eidos/architecture/containers/checkout.md" }),
        makeSpecItem({ id: "CLT-WEB", title: "Web Portal Client", type: "design/client", path: "eidos/design/clients/portal.md" }),
        makeSpecItem({ id: "DS-WEB", title: "Web Design System", type: "design/system", path: "eidos/design/systems/web/system.md" }),
      ],
    });
    const index = buildEntityLabelIndex(data);

    // Colliding basenames must NOT overwrite each other in bare index
    expect(index.has("domain.md")).toBe(false);
    expect(index.has("domain")).toBe(false);
    expect(index.has("portal.md")).toBe(false);
    expect(index.has("system.md")).toBe(false);

    // Suffix disambiguation, #fragment stripping, and '..' stack popping
    expect(resolveEntityTitle("domains/billing/domain.md#vision", index)).toBe("Billing Operations");
    expect(resolveEntityTitle("../../domains/identity/domain.md", index)).toBe("Identity Access");
    expect(resolveEntityTitle("../containers/portal.md#boundary", index)).toBe("Web Portal Container");
    expect(resolveEntityTitle("../clients/portal.md", index)).toBe("Web Portal Client");
    expect(resolveEntityTitle("../design/systems/web/system.md#tokens", index)).toBe("Web Design System");
    expect(resolveEntityTitle("eidos/system.md", index)).toBe("Acme Commerce Platform");
    expect(resolveEntityTitle("eidos/domains/billing/capabilities/../domain.md", index)).toBe("Billing Operations");
    expect(resolveEntityTitle("domains/identity/../billing/domain.md#vision", index)).toBe("Billing Operations");
    expect(resolveEntityTitle("../domain.md", index)).toBe("Domain");
    expect(resolveEntityTitle("../domain.md", index)).not.toBe("Identity Access");
    expect(resolveEntityTitle("domains/billing/missing-spec.md#sec", index)).toBe("Missing Spec");

    // Source-relative resolution without hijacking
    expect(resolveEntityTitle("../domain.md", index, undefined, "eidos/domains/billing/capabilities/invoices.md")).toBe("Billing Operations");
    expect(resolveEntityTitle("../system.md#tokens", index, undefined, "eidos/design/systems/web/components/button.md")).toBe("Web Design System");
    expect(resolveEntityTitle("../system.md", index, undefined, "eidos/architecture/system-architecture.md")).toBe("Acme Commerce Platform");
    expect(resolveEntityTitle("../containers/checkout.md", index, undefined, "eidos/architecture/components/payment-router.md")).toBe("Checkout Service");
    expect(resolveEntityTitle("../domain.md", index, undefined, "eidos/domains/unlisted/capabilities/foo.md")).toBe("Domain");
    expect(resolveEntityTitle("eidos/domains/auth/domain.md", index, undefined, "eidos/domains/billing/capabilities/invoices.md")).toBe("Auth Domain");

    // Eidos-root-relative catalog (no leading eidos/) resolves root ../system.md without DS-only hijacking
    const eidosRelativeSpecs = data.specs.map((s) => ({ ...s, path: s.path.replace(/^eidos\//, "") }));
    const relIndex = buildEntityLabelIndex({ ...data, specs: eidosRelativeSpecs });
    expect(resolveEntityTitle("../system.md", relIndex, undefined, "architecture/system-architecture.md")).toBe("Acme Commerce Platform");
    expect(resolveEntityTitle("../system.md", relIndex, undefined, "eidos/architecture/system-architecture.md")).toBe("Acme Commerce Platform");
    expect(resolveEntityTitle("../system.md", relIndex, undefined, "design/systems/web/components/button.md")).toBe("Web Design System");
    expect(resolveEntityTitle("../system.md", relIndex, undefined, "eidos/design/systems/web/components/button.md")).toBe("Web Design System");

    const dsOnlyIndex = buildEntityLabelIndex({
      ...data,
      overview: { ...data.overview, system_id: "", system_title: "" },
      specs: eidosRelativeSpecs.filter((s) => s.id !== "SYS-ACME"),
    });
    expect(resolveEntityTitle("../system.md", dsOnlyIndex, undefined, "architecture/system-architecture.md")).toBe("System");
    expect(resolveEntityTitle("../../system.md", dsOnlyIndex, undefined, "domains/billing/domain.md")).toBe("System");

    // MarkdownRenderer replaces auto-generated .md link text while preserving custom labels
    const { container } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(MarkdownRenderer, {
          content: [
            "## Cross References",
            "",
            "Auto fragment: [domains/billing/domain.md#vision](domains/billing/domain.md#vision).",
            "Auto plain: [../containers/portal.md](../containers/portal.md).",
            "Custom text: [Custom Identity Link](domains/identity/domain.md#overview).",
          ].join("\n"),
        }),
      ),
    );
    await waitUi(60);

    const links = Array.from(container.querySelectorAll<HTMLAnchorElement>("a[data-spec-ref]"));
    expect(links).toHaveLength(3);
    expect(links[0].textContent).toBe("Billing Operations");
    expect(links[1].textContent).toBe("Web Portal Container");
    expect(links[2].textContent).toBe("Custom Identity Link");
    expect(container.textContent).not.toContain(".md");
  });

  test("CommandDialog handles missing IDs, trims queries, clamps selection on shrink, scrolls active item, toggles Cmd+K, and indexes archived/custom delta buckets (D-7)", async () => {
    // Missing/undefined item id must not crash
    const missingIdItems = [
      { id: undefined as unknown as string, title: "Draft Domain Without ID", category: "Domains" },
      { id: "DOM-CORE", title: "Core Domain", category: "Domains" },
    ] as CommandItem[];
    const { container: cMissing } = await mountElement(
      React.createElement(CommandDialog, {
        open: true,
        onOpenChange: () => {},
        items: missingIdItems,
        onSelect: () => {},
      }),
    );
    const missingInput = cMissing.querySelector<HTMLInputElement>("input")!;
    await React.act(async () => {
      setInputValue(missingInput, "draft");
    });
    expect(cMissing.textContent).toContain("Draft Domain Without ID");

    // C7: Keyboard navigation, list shrink clamping, trimmed query, Cmd+K toggle, scrollIntoView
    const items: CommandItem[] = [
      { id: "CMP-ONE", title: "One", searchText: "cmp-one one", category: "components", raw: {} },
      { id: "CMP-TWO", title: "Two", searchText: "cmp-two two", category: "components", raw: {} },
      { id: "CMP-THREE", title: "Three", searchText: "cmp-three three", category: "components", raw: {} },
    ];
    const onOpenChange = vi.fn();
    const onSelect = vi.fn();
    const scrollSpy = vi.fn();
    const origScrollIntoView = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = scrollSpy;
    try {
      const { container: c7, rerender } = await mountElement(
        React.createElement(CommandDialog, { open: true, onOpenChange, items, onSelect }),
      );
      await React.act(async () => {
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
      });
      await React.act(async () => {
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
      });
      expect(scrollSpy).toHaveBeenCalled();

      await rerender(
        React.createElement(CommandDialog, { open: true, onOpenChange, items: [items[0]], onSelect }),
      );
      await React.act(async () => {
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
      expect(onSelect).toHaveBeenCalledWith(items[0]);

      await rerender(
        React.createElement(CommandDialog, { open: true, onOpenChange, items, onSelect }),
      );
      const input = c7.querySelector<HTMLInputElement>("input")!;
      await React.act(async () => {
        setInputValue(input, "  CMP-TWO  ");
      });
      expect(c7.textContent).toContain("Two");
      expect(c7.textContent).not.toContain("No matching documents");

      onOpenChange.mockClear();
      const cmdKEvent = new KeyboardEvent("keydown", {
        key: "k",
        metaKey: true,
        bubbles: true,
        cancelable: true,
      });
      await React.act(async () => {
        window.dispatchEvent(cmdKEvent);
      });
      expect(cmdKEvent.defaultPrevented).toBe(true);
      expect(onOpenChange).toHaveBeenCalledWith(false);
    } finally {
      Element.prototype.scrollIntoView = origScrollIntoView;
    }

    // D-7: CMD+K in mounted App indexes archived and custom delta status buckets
    await unmountAllMounted();
    window.__EIDOS_DATA__ = makePortalData({
      deltas: {
        proposed: [],
        in_review: [],
        approved: [],
        applied: [],
        archived: [
          {
            id: "DLT-2025-099",
            title: "Archived Ledger Migration",
            status: "applied",
            kind: "enabler",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2025-099.md",
            body: "Archived migration body.",
          },
        ],
        superseded: [
          {
            id: "DLT-2025-088",
            title: "Superseded Billing Schema",
            status: "superseded",
            kind: "enabler",
            path: "eidos/deltas/dlt-2025-088.md",
            body: "Custom status body.",
          },
        ],
      } as PortalData["deltas"],
    });
    await mountElement(React.createElement(App));
    await React.act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true, bubbles: true }));
    });
    const appSearch = document.querySelector<HTMLInputElement>('input[placeholder*="Search"]')!;
    expect(appSearch).not.toBeNull();
    await React.act(async () => {
      setInputValue(appSearch, "Archived Ledger");
    });
    expect(document.body.textContent).toContain("Archived Ledger Migration");
    await React.act(async () => {
      setInputValue(appSearch, "Superseded Billing");
    });
    expect(document.body.textContent).toContain("Superseded Billing Schema");
  });
});

describe("INV-PORTAL-SECURITY-SPEC-COMPATIBILITY: tech/security presentation & catalog Security Scope hierarchy", () => {
  test("humanizes tech/security and SEC|TRUST|TB|OOS prefixes without misfiring on lowercase or compound tokens", () => {
    expect(formatSpecType("tech/security")).toBe("Security Scope");

    expect(looksLikeRawEntityId("SEC-ACME")).toBe(true);
    expect(looksLikeRawEntityId("TRUST-DEVELOPER-WORKSTATION")).toBe(true);
    expect(looksLikeRawEntityId("TB-PORTAL-LOCALHOST-HTTP")).toBe(true);
    expect(looksLikeRawEntityId("OOS-SAME-USER-TOCTOU")).toBe(true);

    // Lowercase hyphenated words must never match as entity IDs
    expect(looksLikeRawEntityId("sec-fetch-mode")).toBe(false);
    expect(looksLikeRawEntityId("trust-store")).toBe(false);
    expect(looksLikeRawEntityId("tb-row")).toBe(false);
    expect(looksLikeRawEntityId("oos-state")).toBe(false);

    expect(humanizeToken("SEC-ACME")).toBe("Acme");
    expect(humanizeToken("TRUST-DEVELOPER-WORKSTATION")).toBe("Developer Workstation");
    expect(humanizeToken("TB-PORTAL-LOCALHOST-HTTP")).toBe("Portal Localhost HTTP");
    expect(humanizeToken("OOS-SAME-USER-TOCTOU")).toBe("Same User Toctou");

    const data = makePortalData({
      specs: [
        makeSpecItem({
          id: "SEC-ACME",
          title: "Acme Security Scope",
          type: "tech/security",
          path: "eidos/security.md",
          frontmatter: { id: "SEC-ACME", type: "tech/security", status: "active" },
          body: "# Security Scope\n",
        }),
      ],
    });
    const index = buildEntityLabelIndex(data);
    expect(resolveEntityTitle("SEC-ACME", index)).toBe("Acme Security Scope");
    expect(resolveEntityTitle("eidos/security.md", index)).toBe("Acme Security Scope");

    const prose = formatHumanProse(
      "SEC-ACME enforces TB-PORTAL-LOCALHOST-HTTP with TRUST-DEVELOPER-WORKSTATION and excludes OOS-SAME-USER-TOCTOU while preserving sec-fetch-site, trust-anchor, and 10-TB-DISK.",
      index,
    );
    expect(prose).toContain("Acme Security Scope");
    expect(prose).toContain("Portal Localhost HTTP");
    expect(prose).toContain("Developer Workstation");
    expect(prose).toContain("Same User Toctou");
    expect(prose).toContain("sec-fetch-site");
    expect(prose).toContain("trust-anchor");
    expect(prose).toContain("10-TB-DISK");
    expect(prose).not.toMatch(
      /(?<![A-Za-z0-9_-])(?:SEC|TRUST|TB|OOS)-[A-Z0-9][A-Z0-9_-]*(?![A-Za-z0-9_-])/,
    );
  });

  test("groups tech/security under Overview & Policies as Security Scope between System Overview and Governance Policies without landing in Unclassified", () => {
    const sysSpec = makeSpecItem({
      id: "SYS-ACME",
      title: "Acme Platform",
      type: "product/system",
      path: "eidos/system.md",
      frontmatter: { id: "SYS-ACME", type: "product/system", status: "active" },
      body: "# System: Acme Platform\n",
    });
    const secSpec = makeSpecItem({
      id: "SEC-ACME",
      title: "Acme Security Scope",
      type: "tech/security",
      path: "eidos/security.md",
      frontmatter: { id: "SEC-ACME", type: "tech/security", status: "active" },
      body: "# Security Scope: Acme Security Scope\n\n## Security Posture\nSingle-user CLI.\n",
    });
    const polSpec = makeSpecItem({
      id: "POL-ACME-GIT",
      title: "Git Source of Truth",
      type: "product/policy",
      path: "eidos/policies/git-source.md",
      frontmatter: { id: "POL-ACME-GIT", type: "product/policy", status: "active" },
      body: "# Policy: Git Source of Truth\n",
    });

    const specs = [polSpec, secSpec, sysSpec];
    const branches = buildCatalogHierarchy(specs, specs);
    expect(branches.some((b) => b.id === "unclassified")).toBe(false);

    const governance = branches.find((b) => b.id === "governance");
    expect(governance).toBeDefined();
    expect(governance!.name).toBe("Overview & Policies");
    expect(governance!.total).toBe(3);
    expect(governance!.validCount).toBe(3);
    expect(governance!.subgroups).toHaveLength(3);

    // Ordering: System Overview -> Security Scope -> Governance Policies
    expect(governance!.subgroups[0]).toMatchObject({
      id: "subgroup-SYS-ACME",
      badge: "System Overview",
      parentSpec: sysSpec,
      specs: [],
    });
    expect(governance!.subgroups[1]).toMatchObject({
      id: "subgroup-SEC-ACME",
      name: "Acme Security Scope",
      badge: "Security Scope",
      icon: ShieldCheck,
      parentSpec: secSpec,
      specs: [],
    });
    expect(governance!.subgroups[2]).toMatchObject({
      id: "subgroup-policies",
      name: "Governance Policies",
      specs: [polSpec],
    });

    const ordered = flattenOrderedSpecs(branches);
    expect(ordered.map((e) => e.spec.id)).toEqual(["SYS-ACME", "SEC-ACME", "POL-ACME-GIT"]);
    expect(ordered[1].isParent).toBe(true);

    // SSR CatalogView with tech/security never leaks tech/security slug or raw SEC-* IDs
    const data = makePortalData({
      overview: {
        system_id: "SYS-ACME",
        system_title: "Acme Platform",
        total_specs: 3,
        valid_specs: 3,
        is_clean: true,
        policies_count: 1,
      },
      specs,
    });
    const html = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, React.createElement(CatalogView, { data })),
    );
    const visibleText = extractVisibleText(html);
    const userAttrs = extractUserFacingAttributes(html).join(" | ");
    expect(visibleText).toContain("Acme Security Scope");
    expect(visibleText).toContain("Security Scope");
    expect(visibleText).not.toContain("Unclassified / Invalid");
    expect(`${visibleText} || ${userAttrs}`).not.toMatch(RAW_SCHEMA_TYPE_RE);
    expect(visibleText).not.toMatch(/\b(?:SEC|TRUST|TB|OOS)-[A-Z0-9_-]+\b/);
  });
});


