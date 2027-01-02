import * as React from "react";
import { resolveRelativeSpecPath, specPathSegmentsMatchResolved } from "@/lib/specNav";
import { safeDecodeURIComponent } from "@/lib/utils";
import type { PortalData, SpecInvariant } from "@/types";

const ACRONYMS: Record<string, string> = {
  ui: "UI",
  ux: "UX",
  api: "API",
  cli: "CLI",
  http: "HTTP",
  https: "HTTPS",
  json: "JSON",
  sql: "SQL",
  ai: "AI",
  kpi: "KPI",
  html: "HTML",
  css: "CSS",
  svg: "SVG",
  url: "URL",
  sdk: "SDK",
  db: "DB",
  id: "ID",
  ast: "AST",
  spa: "SPA",
  yaml: "YAML",
  toc: "TOC",
  xss: "XSS",
  cors: "CORS",
  wal: "WAL",
  rrf: "RRF",
  fts: "FTS",
  onnx: "ONNX",
  ios: "iOS",
  macos: "macOS",
  tui: "TUI",
  wpf: "WPF",
  wcf: "WCF",
  wcag: "WCAG",
  aria: "ARIA",
  bg: "Background",
};

const ENTITY_PREFIX_RE =
  /^(?:SYS|ARCH|DOM|CAP|POL|PER|INV|DEC|CNT|CMP|CTR|DS|CLT|SCR|UIC|FLOW|DLT|EXP|MEM|SEC|TRUST|TB|OOS)-/i;

const RAW_ENTITY_ID_RE =
  /^(?:SYS|ARCH|DOM|CAP|POL|PER|INV|DEC|CNT|CMP|CTR|DS|CLT|SCR|UIC|FLOW|DLT|EXP|MEM|SEC|TRUST|TB|OOS)-[A-Z0-9_-]+$/;

const EMBEDDED_ENTITY_ID_RE =
  /(?<![A-Za-z0-9_-])(?:SYS|ARCH|DOM|CAP|POL|PER|INV|DEC|CNT|CMP|CTR|DS|CLT|SCR|UIC|FLOW|DLT|EXP|MEM|SEC|TRUST|TB|OOS)-[A-Z0-9][A-Z0-9_-]*(?![A-Za-z0-9_-])/g;

const EMBEDDED_SPEC_PATH_RE = /(?:\.?\/)?[A-Za-z0-9_.*{}\[\],/-]+\.md\b/gi;
const EMBEDDED_TEST_PATH_RE = /(?:[A-Za-z0-9_.-]+\/)*tests\/[^\s,;)]+/gi;
const EMBEDDED_SRC_PATH_RE = /(?:src|lib|app|packages)\/[^\s,;)]+\.[A-Za-z0-9]+/gi;

const PLACEHOLDER_TEST_BINDINGS = new Set(["n/a", "tbd", "none"]);

/** True when a test_binding points to a real test rather than an empty string or placeholder (N/A, TBD, none). */
export function hasRealTestBinding(binding?: string | null): boolean {
  const trimmed = String(binding ?? "").trim();
  return Boolean(trimmed) && !PLACEHOLDER_TEST_BINDINGS.has(trimmed.toLowerCase());
}

export function looksLikeRawEntityId(value?: string | null): boolean {
  const trimmed = String(value || "").trim();
  return Boolean(trimmed) && RAW_ENTITY_ID_RE.test(trimmed);
}

const MIXED_CASE_ACRONYMS = Object.values(ACRONYMS)
  .filter((val) => /[a-z]/.test(val) && /[A-Z]/.test(val) && !/^[A-Z][a-z]+$/.test(val))
  .sort((a, b) => b.length - a.length);

const MIXED_CASE_ACRONYM_RE =
  MIXED_CASE_ACRONYMS.length > 0
    ? new RegExp(
        `(${MIXED_CASE_ACRONYMS.map((v) => v.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})(?=$|[A-Z0-9])`
      )
    : null;

function formatHumanizedWord(word: string): string {
  const low = word.toLowerCase();
  if (Object.hasOwn(ACRONYMS, low)) return ACRONYMS[low];
  if (/^[0-9]+$/.test(word)) return word;
  return word.charAt(0).toUpperCase() + word.slice(1).toLowerCase();
}

/** Convert snake_case, kebab-case, dotted tokens, CamelCase, or prefixed slugs into clean Title Case. */
export function humanizeToken(raw?: string | null): string {
  const input = String(raw || "").trim();
  if (!input) return "";

  const withoutPrefix = input.replace(ENTITY_PREFIX_RE, "").replace(/\.md$/i, "");
  const segments = withoutPrefix.split(/[_./\-\s]+/).filter(Boolean);
  if (segments.length === 0) return "";

  const words: string[] = [];
  for (const seg of segments) {
    const segLow = seg.toLowerCase();
    if (Object.hasOwn(ACRONYMS, segLow)) {
      words.push(ACRONYMS[segLow]);
      continue;
    }

    const pieces = MIXED_CASE_ACRONYM_RE
      ? seg.split(MIXED_CASE_ACRONYM_RE).filter(Boolean)
      : [seg];
    for (const piece of pieces) {
      const pieceLow = piece.toLowerCase();
      if (Object.hasOwn(ACRONYMS, pieceLow)) {
        words.push(ACRONYMS[pieceLow]);
        continue;
      }
      const splitWords = piece
        .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
        .replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2")
        .split(/\s+/)
        .filter(Boolean);
      for (const word of splitWords) {
        words.push(formatHumanizedWord(word));
      }
    }
  }

  return words.join(" ");
}

/** Normalize a display title (humanizing single-word CamelCase identifiers or raw slugs). */
export function formatDisplayTitle(title?: string | null, fallbackId?: string | null): string {
  const raw = String(title || "").trim();
  if (!raw || looksLikeRawEntityId(raw) || raw.endsWith(".md")) {
    return humanizeToken(fallbackId || raw) || "Untitled";
  }
  if (!/\s/.test(raw) && (/[a-z][A-Z]/.test(raw) || /^[a-z0-9_-]+$/.test(raw))) {
    return humanizeToken(raw);
  }
  return raw;
}

const TAB_LABELS: Record<string, string> = {
  home: "Overview",
  business: "Business & Domains",
  architecture: "Architecture",
  deltas: "Changes",
  explorations: "Explorations",
  memory: "Team Memory",
  catalog: "Catalog",
  design: "Design Systems",
};

export function formatTabLabel(tab?: string | null): string {
  const key = String(tab || "").trim().toLowerCase();
  return TAB_LABELS[key] || humanizeToken(tab) || "Overview";
}

const SPEC_TYPE_LABELS: Record<string, string> = {
  "product/system": "System Overview",
  "product/domain": "Domain",
  "product/capability": "Capability",
  "product/policy": "Policy",
  "product/persona": "Persona",
  "product/exploration": "Exploration",
  "tech/architecture": "Architecture",
  "tech/security": "Security Scope",
  "tech/container": "Container",
  "tech/component": "Component",
  "tech/contract": "Interface Contract",
  "design/system": "Design System",
  "design/client": "Client App",
  "design/screen": "Screen",
  "design/ui-component": "UI Component",
  "design/flow": "User Flow",
  "delta/mutation": "Change Proposal",
  "agent/memory": "Team Memory",
};

export function formatSpecType(specType?: string | null): string {
  const key = String(specType || "").trim().toLowerCase();
  return SPEC_TYPE_LABELS[key] || humanizeToken(key.split("/").pop() || specType) || "Document";
}

const CONTAINER_TYPE_LABELS: Record<string, string> = {
  web_app: "Web App",
  cli_app: "CLI App",
  frontend_spa: "Web App",
  mobile_app: "Mobile App",
  desktop_app: "Desktop App",
  library: "Library",
  service: "Service",
  microservice: "Microservice",
  database: "Database",
  storage: "Storage",
  plugin: "Plugin",
  extension: "Extension",
  worker: "Background Worker",
  background_worker: "Background Worker",
  gateway: "API Gateway",
  api_gateway: "API Gateway",
  engine: "Engine",
  package: "Package",
};

export function formatContainerType(raw?: string | null): string {
  const key = String(raw || "").trim().toLowerCase();
  return CONTAINER_TYPE_LABELS[key] || humanizeToken(raw) || "Container";
}

const PROTOCOL_LABELS: Record<string, string> = {
  rest_http: "REST HTTP",
  cli_args: "CLI",
  python_protocol: "Python API",
  openapi: "OpenAPI",
  graphql: "GraphQL",
  protobuf: "Protobuf",
  asyncapi: "AsyncAPI",
  json_schema: "JSON Schema",
  json_rpc_stdio: "JSON-RPC Stdio",
  code_interface: "Code Interface",
  wsdl: "WSDL",
  avro: "Avro",
  sql_ddl: "SQL DDL",
  trpc: "tRPC",
  websocket: "WebSocket",
  mcp: "MCP",
};

export function formatProtocol(
  raw?: string | null,
  customProtocol?: string | null
): string {
  const key = String(raw || "").trim().toLowerCase();
  if (key === "other") {
    const custom = String(customProtocol || "").trim();
    if (custom) return custom;
  }
  return PROTOCOL_LABELS[key] || humanizeToken(raw) || "API";
}

const STATUS_LABELS: Record<string, string> = {
  proposed: "Proposed",
  in_review: "In Review",
  approved: "Approved",
  applied: "Applied",
  rejected: "Rejected",
  archived: "Archived",
  in_progress: "In Progress",
  adopted: "Adopted",
  discarded: "Discarded",
  pivoted: "Pivoted",
  active: "Active",
  draft: "Draft",
  planned: "Planned",
  deprecated: "Deprecated",
  retired: "Retired",
  promoted: "Promoted",
  fresh: "Fresh",
  stale: "Stale",
  expired: "Expired",
  unverifiable: "Unverifiable",
};

export function formatStatus(raw?: string | null): string {
  const key = String(raw || "").trim().toLowerCase();
  return STATUS_LABELS[key] || humanizeToken(raw) || "Active";
}

const DELTA_KIND_LABELS: Record<string, string> = {
  feature: "Feature",
  enabler: "Improvement",
  bug: "Bug Fix",
};

export function formatDeltaKind(raw?: string | null): string {
  const key = String(raw || "").trim().toLowerCase();
  return DELTA_KIND_LABELS[key] || humanizeToken(raw) || "Change";
}

const FLOW_TYPE_LABELS: Record<string, string> = {
  client_internal: "Single-Client Flow",
  cross_client: "Cross-Client Flow",
  omnichannel: "Cross-Client Flow",
};

export function formatFlowType(raw?: string | null): string {
  const key = String(raw || "").trim().toLowerCase();
  return FLOW_TYPE_LABELS[key] || humanizeToken(raw) || "User Flow";
}

const SEVERITY_LABELS: Record<string, string> = {
  blocking: "Mandatory",
  warning: "Warning",
  advisory: "Advisory",
};

export function formatSeverity(raw?: string | null): string {
  const key = String(raw || "").trim().toLowerCase();
  return SEVERITY_LABELS[key] || humanizeToken(raw) || "";
}

const COMMAND_CATEGORY_LABELS: Record<string, string> = {
  components: "Architecture",
  contracts: "Contract",
  decisions: "Decision",
  design: "Design",
  invariants: "Rule",
  deltas: "Change",
  specs: "Document",
  policies: "Policy",
  domains: "Domain",
  capabilities: "Capability",
  personas: "Persona",
  explorations: "Exploration",
  memories: "Team Memory",
};

const MEMORY_CATEGORY_LABELS: Record<string, string> = {
  feedback: "Feedback",
  project: "Project Context",
  reference: "Reference",
};

export function formatMemoryCategory(category?: string | null): string {
  const key = String(category || "").trim().toLowerCase();
  return MEMORY_CATEGORY_LABELS[key] || humanizeToken(category) || "Feedback";
}

const MEMORY_FRESHNESS_LABELS: Record<string, string> = {
  fresh: "Fresh",
  stale: "Needs Verification",
  expired: "Expired",
  unverifiable: "History Unavailable",
  archived: "Archived",
};

export function formatMemoryFreshness(freshness?: string | null): string {
  const key = String(freshness || "").trim().toLowerCase();
  return MEMORY_FRESHNESS_LABELS[key] || humanizeToken(freshness) || "Fresh";
}

/** Sanitize prose snippets (summaries, titles, diagnostics) so raw IDs, .md paths, backticks, and test paths never leak. */
export function formatHumanProse(
  text?: string | null,
  index?: Map<string, string>
): string {
  const raw = String(text || "").replace(/\\/g, "/").trim();
  if (!raw) return "";
  return raw
    .replace(/`/g, "")
    .replace(EMBEDDED_SPEC_PATH_RE, (match) => {
      if (/[*{}[\]]/.test(match)) return "specification files";
      return resolveEntityTitle(match, index) || humanizeToken(match) || "specification";
    })
    .replace(EMBEDDED_ENTITY_ID_RE, (match) => resolveEntityTitle(match, index) || humanizeToken(match))
    .replace(EMBEDDED_TEST_PATH_RE, "test suite files");
}

/** Humanize raw freshness diagnostic reasons so canonical IDs, YAML keys, and raw paths never leak in visible UI. */
export function formatMemoryFreshnessReason(
  reason?: string | null,
  index?: Map<string, string>
): string {
  const prose = formatHumanProse(reason, index);
  if (!prose) return "";
  return prose
    .replace(/\bverified_commit\b/g, "last verified revision")
    .replace(/\bentity ID\(s\)/gi, "linked specifications")
    .replace(/\bTTL\b/g, "expiration window")
    .replace(EMBEDDED_SRC_PATH_RE, "source files");
}

/** Humanize a target path or glob pattern for display inside MemoryView's Anchored Scope panel. */
export function formatMemoryScopePath(
  rawPath?: string | null,
  index?: Map<string, string>
): string {
  const norm = String(rawPath || "").replace(/\\/g, "/").replace(/^\.\//, "").trim();
  if (!norm) return "";
  if (/\.md$/i.test(norm)) {
    if (/[*{}[\]]/.test(norm)) {
      const parent = norm.split("/").slice(0, -1).pop() || "";
      return parent ? `${humanizeToken(parent)} specifications` : "Specification files";
    }
    return resolveEntityTitle(norm, index) || humanizeToken(norm) || "Specification";
  }
  if (/(?:^|\/)tests\//i.test(norm)) {
    return "Test suite scope";
  }
  const cleanSegments = norm
    .replace(/\*+/g, "")
    .split("/")
    .filter((seg) => seg && seg !== "." && !seg.startsWith("{"));
  if (cleanSegments.length === 0) return "Repository scope";
  const last = cleanSegments[cleanSegments.length - 1];
  const baseNoExt = last.replace(/\.[A-Za-z0-9]+$/, "");
  const label = humanizeToken(baseNoExt || last);
  if (cleanSegments.length >= 2) {
    const parentLabel = humanizeToken(cleanSegments[cleanSegments.length - 2]);
    return parentLabel && parentLabel !== label ? `${parentLabel} · ${label}` : label || "Repository scope";
  }
  return label || "Repository scope";
}

export function formatCommandCategory(category?: string | null): string {
  const key = String(category || "").trim().toLowerCase();
  return COMMAND_CATEGORY_LABELS[key] || humanizeToken(category) || "Document";
}

export function formatMutationOperation(op?: string | null): string {
  const key = String(op || "").trim().toLowerCase();
  switch (key) {
    case "add":
      return "Add";
    case "modify":
      return "Update";
    case "remove":
      return "Remove";
    case "deprecate":
      return "Deprecate";
    default:
      return humanizeToken(op) || "Update";
  }
}

export function humanizeInvariantTitle(
  inv?: Pick<SpecInvariant, "id" | "title" | "category"> | null
): string {
  if (!inv) return "System Rule";
  const rawTitle = String(inv.title || "").trim();
  if (rawTitle && !looksLikeRawEntityId(rawTitle)) {
    return rawTitle;
  }
  const fromId = humanizeToken(inv.id);
  if (fromId) return fromId;
  return humanizeToken(inv.category) || "System Rule";
}

export function humanizeTokenPath(path?: string | null): string {
  const raw = String(path || "").trim();
  if (!raw) return "";
  return raw
    .split(".")
    .filter(Boolean)
    .map((seg) => humanizeToken(seg))
    .join(" · ");
}

function normalizePathKey(path?: string | null): string {
  return String(path || "")
    .replace(/\\/g, "/")
    .replace(/^\.\//, "")
    .trim();
}

function cleanSpecPathSegments(path: string): string[] {
  const stack: string[] = [];
  for (const seg of path.replace(/\\/g, "/").split("#")[0].split("/")) {
    if (!seg || seg === ".") continue;
    if (seg === "..") {
      if (stack.length > 0) stack.pop();
    } else {
      stack.push(seg);
    }
  }
  return stack;
}

function suffixMatchLength(a: string[], b: string[]): number {
  const minLen = Math.min(a.length, b.length);
  if (minLen === 0) return 0;
  for (let i = 1; i <= minLen; i += 1) {
    if (a[a.length - i].toLowerCase() !== b[b.length - i].toLowerCase()) {
      return 0;
    }
  }
  return minLen;
}

type PathOwnerEntry = { path: string; label: string } | "AMBIGUOUS";

interface LabelRegistryTracker {
  baseOwners: Map<string, PathOwnerEntry>;
  stemOwners: Map<string, PathOwnerEntry>;
}

function recordUnambiguousKey(
  trackerMap: Map<string, PathOwnerEntry>,
  key: string,
  cleanPath: string,
  label: string
): void {
  if (!key) return;
  const prev = trackerMap.get(key);
  if (!prev) {
    trackerMap.set(key, { path: cleanPath, label });
    return;
  }
  if (prev === "AMBIGUOUS") return;
  if (prev.path === cleanPath) {
    prev.label = label;
    return;
  }
  if (prev.label !== label) {
    trackerMap.set(key, "AMBIGUOUS");
  }
}

function registerLabel(
  map: Map<string, string>,
  id?: string | null,
  title?: string | null,
  path?: string | null,
  tracker?: LabelRegistryTracker
): void {
  const label = formatDisplayTitle(title, id);
  if (!label) return;
  const cleanId = String(id || "").trim();
  if (cleanId) {
    map.set(cleanId, label);
    map.set(cleanId.toUpperCase(), label);
  }
  const cleanPath = normalizePathKey(path);
  if (cleanPath) {
    map.set(cleanPath, label);
    const base = cleanPath.split("/").pop() || "";
    if (base) {
      const stem = base.replace(/\.md$/i, "");
      if (tracker) {
        recordUnambiguousKey(tracker.baseOwners, base, cleanPath, label);
        if (stem) recordUnambiguousKey(tracker.stemOwners, stem, cleanPath, label);
      } else {
        map.set(base, label);
        if (stem) map.set(stem, label);
      }
    }
  }
}

/** Build a lookup index mapping canonical IDs, repo-relative paths, and unambiguous stems to human titles. */
export function buildEntityLabelIndex(data?: PortalData | null): Map<string, string> {
  const map = new Map<string, string>();
  if (!data) return map;

  const tracker: LabelRegistryTracker = {
    baseOwners: new Map(),
    stemOwners: new Map(),
  };

  if (data.overview?.system_id) {
    registerLabel(map, data.overview.system_id, data.overview.system_title, undefined, tracker);
  }
  for (const s of data.specs || []) {
    registerLabel(map, s.id, s.title, s.path, tracker);
  }
  for (const c of data.components || []) {
    registerLabel(map, c.id, c.title, undefined, tracker);
    for (const ic of c.internal_components || []) {
      registerLabel(map, ic.id, ic.title, ic.spec_path, tracker);
    }
  }
  for (const ct of data.contracts || []) {
    registerLabel(map, ct.id, ct.title, undefined, tracker);
  }
  for (const d of data.domains || []) {
    registerLabel(map, d.id, d.title, d.path, tracker);
  }
  for (const cap of data.capabilities || []) {
    registerLabel(map, cap.id, cap.title, cap.path, tracker);
  }
  for (const per of data.personas || []) {
    registerLabel(map, per.id, per.title, per.path, tracker);
  }
  for (const pol of data.policies || []) {
    registerLabel(map, pol.id, pol.title, pol.path, tracker);
  }
  for (const inv of data.invariants || []) {
    registerLabel(map, inv.id, humanizeInvariantTitle(inv), undefined, tracker);
  }
  for (const dec of data.decisions || []) {
    registerLabel(map, dec.id, dec.title, undefined, tracker);
  }
  for (const ds of data.design_systems || []) {
    registerLabel(map, ds.id, ds.title || ds.brand_name, undefined, tracker);
  }
  for (const clt of data.clients || []) {
    registerLabel(map, clt.id, clt.title, undefined, tracker);
  }
  for (const scr of data.screens || []) {
    registerLabel(map, scr.id, scr.title, scr.path, tracker);
  }
  for (const uic of data.ui_components || []) {
    registerLabel(map, uic.id, uic.title, undefined, tracker);
  }
  for (const fl of data.flows || []) {
    registerLabel(map, fl.id, fl.title, undefined, tracker);
  }
  for (const exp of data.explorations || []) {
    registerLabel(map, exp.id, exp.title, exp.path, tracker);
  }
  for (const mem of data.memories || []) {
    registerLabel(map, mem.id, mem.title, mem.relative_path || mem.path, tracker);
  }
  for (const list of Object.values(data.deltas || {})) {
    if (!Array.isArray(list)) continue;
    for (const d of list) {
      registerLabel(map, d.id, d.title, d.path, tracker);
    }
  }

  for (const [base, owner] of tracker.baseOwners.entries()) {
    if (owner !== "AMBIGUOUS" && !map.has(base)) {
      map.set(base, owner.label);
    }
  }
  for (const [stem, owner] of tracker.stemOwners.entries()) {
    if (owner !== "AMBIGUOUS" && !map.has(stem)) {
      map.set(stem, owner.label);
    }
  }
  return map;
}

function lookupSourceRelativeTitle(
  index: Map<string, string>,
  rawTarget: string,
  sourcePath: string
): string | undefined {
  const resolved = resolveRelativeSpecPath(rawTarget, sourcePath);
  if (!resolved) return undefined;
  const resolvedSegs = resolved.split("/");
  const cleanSource = safeDecodeURIComponent(sourcePath)
    .trim()
    .split("#")[0]
    .replace(/\\/g, "/");
  const sourceEidosIdx = cleanSource.startsWith("/") ? cleanSource.lastIndexOf("/eidos/") : -1;
  const normSource =
    sourceEidosIdx >= 0 ? cleanSource.slice(sourceEidosIdx + 1) : cleanSource.replace(/^\/+/, "");
  const sourceDirSegs = cleanSpecPathSegments(normSource).slice(0, -1);
  const sourceHasEidos = sourceDirSegs[0]?.toLowerCase() === "eidos";

  if (!sourceHasEidos) {
    const withEidos = index.get(`eidos/${resolved}`);
    if (withEidos) return withEidos;
  }
  if (resolvedSegs.length > 1) {
    const direct = index.get(resolved);
    if (direct) return direct;
    if (sourceHasEidos && resolvedSegs[0]?.toLowerCase() === "eidos") {
      const withoutEidos = resolvedSegs.slice(1).join("/");
      if (withoutEidos.includes("/")) {
        const strippedDirect = index.get(withoutEidos);
        if (strippedDirect) return strippedDirect;
      }
    }
  }

  let ciMatch: string | undefined;
  let singleSegExact: string | undefined;
  let singleSegCi: string | undefined;
  const singleTargetLower =
    resolvedSegs.length === 1
      ? resolvedSegs[0].toLowerCase()
      : sourceHasEidos && resolvedSegs.length === 2 && resolvedSegs[0]?.toLowerCase() === "eidos"
      ? resolvedSegs[1].toLowerCase()
      : null;
  const nestedSameBasenameLabels = new Set<string>();

  for (const [key, val] of index.entries()) {
    if (!/\.md$/i.test(key)) continue;
    const keySegs = cleanSpecPathSegments(key);
    if (keySegs.length === 0) continue;

    if (
      singleTargetLower &&
      keySegs.length > 1 &&
      keySegs[keySegs.length - 1].toLowerCase() === singleTargetLower
    ) {
      const isRootEidosFile = keySegs.length === 2 && keySegs[0].toLowerCase() === "eidos";
      if (!isRootEidosFile) {
        nestedSameBasenameLabels.add(val);
      }
    }

    if (keySegs.length === 1) {
      if (specPathSegmentsMatchResolved(keySegs, resolvedSegs, sourceHasEidos, false)) {
        singleSegExact = val;
      } else if (
        singleSegCi === undefined &&
        specPathSegmentsMatchResolved(keySegs, resolvedSegs, sourceHasEidos, true)
      ) {
        singleSegCi = val;
      }
      continue;
    }

    if (specPathSegmentsMatchResolved(keySegs, resolvedSegs, sourceHasEidos, false)) {
      return val;
    }
    if (
      ciMatch === undefined &&
      specPathSegmentsMatchResolved(keySegs, resolvedSegs, sourceHasEidos, true)
    ) {
      ciMatch = val;
    }
  }

  if (ciMatch) return ciMatch;
  if (singleSegExact && !nestedSameBasenameLabels.has(singleSegExact)) {
    return singleSegExact;
  }
  if (singleSegCi && !nestedSameBasenameLabels.has(singleSegCi)) {
    return singleSegCi;
  }
  return undefined;
}

/** Resolve any entity ID, repo-relative path, or stem to its human-readable title. */
export function resolveEntityTitle(
  ref?: string | null,
  index?: Map<string, string>,
  fallback?: string,
  sourcePath?: string | null
): string {
  const raw = String(ref || "").trim();
  if (!raw || raw.toUpperCase() === "N/A") return fallback || "";

  const stripped = raw.split("(")[0].trim();
  const withoutFragment = stripped.startsWith("#")
    ? stripped.slice(1).trim()
    : stripped.split("#")[0].trim();
  const decodedWithoutFragment = safeDecodeURIComponent(withoutFragment);
  const slashTarget = decodedWithoutFragment.replace(/\\/g, "/").trim();
  const rawNormPath = normalizePathKey(decodedWithoutFragment);
  const base = rawNormPath.split("/").pop() || "";
  const stem = base.replace(/\.md$/i, "");

  if (index) {
    const isPathRef =
      rawNormPath.includes("/") || /\.md$/i.test(decodedWithoutFragment);
    const hasSourcePath = Boolean(sourcePath && sourcePath.trim());
    const isExplicitRelative =
      slashTarget.startsWith("./") ||
      slashTarget.startsWith("../") ||
      slashTarget.split("/").includes("..");

    if (isPathRef && slashTarget.startsWith("/")) {
      const hasRootEscape = (rooted: string): boolean => {
        let depth = 0;
        for (const seg of rooted.split("/")) {
          if (!seg || seg === ".") continue;
          if (seg === "..") {
            if (depth === 0) return true;
            depth -= 1;
          } else {
            depth += 1;
          }
        }
        return false;
      };
      const rawEidosIdx = slashTarget.lastIndexOf("/eidos/");
      const escapesEidos =
        rawEidosIdx >= 0 && hasRootEscape("/" + slashTarget.slice(rawEidosIdx + "/eidos/".length));
      if (hasRootEscape(slashTarget) || escapesEidos) {
        return humanizeToken(stem || decodedWithoutFragment) || fallback || "";
      }
    }

    if (isPathRef && hasSourcePath && !slashTarget.startsWith("/")) {
      const relTitle = lookupSourceRelativeTitle(index, withoutFragment, sourcePath!);
      if (relTitle) return relTitle;
      if (isExplicitRelative) {
        return humanizeToken(stem || decodedWithoutFragment) || fallback || "";
      }
    }

    const direct =
      index.get(raw) ||
      index.get(stripped) ||
      index.get(withoutFragment) ||
      index.get(withoutFragment.toUpperCase()) ||
      index.get(rawNormPath);
    if (direct) return direct;

    let hadAmbiguousPathMatch = false;
    if (isPathRef) {
      const wantedSegs = cleanSpecPathSegments(rawNormPath);
      if (wantedSegs.length > 0) {
        let bestLen = 0;
        const bestLabels = new Set<string>();
        for (const [key, val] of index.entries()) {
          if (!/\.md$/i.test(key)) continue;
          const haveSegs = cleanSpecPathSegments(key);
          const mLen = suffixMatchLength(haveSegs, wantedSegs);
          if (mLen <= 0) continue;
          if (mLen > bestLen) {
            bestLen = mLen;
            bestLabels.clear();
            bestLabels.add(val);
          } else if (mLen === bestLen) {
            bestLabels.add(val);
          }
        }
        if (bestLen > 0) {
          if (bestLabels.size === 1) {
            return Array.from(bestLabels)[0];
          }
          hadAmbiguousPathMatch = true;
        }
      }
    }

    if (!hadAmbiguousPathMatch) {
      const baseDirect = index.get(base) || index.get(stem);
      if (baseDirect) return baseDirect;
    }
  }

  if (
    looksLikeRawEntityId(withoutFragment) ||
    /\.md$/i.test(decodedWithoutFragment) ||
    decodedWithoutFragment.includes("/")
  ) {
    return humanizeToken(stem || decodedWithoutFragment) || fallback || "";
  }
  return formatDisplayTitle(withoutFragment, withoutFragment) || fallback || "";
}

export interface ArchivableItemLike {
  is_archived?: boolean;
  status?: string | null;
  path?: string | null;
  relative_path?: string | null;
}

/** Check whether a spec, delta, exploration, or memory item resides in an archive directory or carries an archived status. */
export function isArchivedSpecItem(
  item?: ArchivableItemLike | null,
  archiveDirSegment = "/archive/",
  extraArchivedStatuses: string[] = []
): boolean {
  if (!item) return false;
  if (item.is_archived) return true;
  const status = String(item.status || "").trim().toLowerCase();
  if (status === "archived" || extraArchivedStatuses.some((s) => s.toLowerCase() === status)) {
    return true;
  }
  const needle = archiveDirSegment.replace(/\\/g, "/");
  const matchesArchiveDir = (p?: string | null) =>
    Boolean(p && p.replace(/\\/g, "/").includes(needle));
  return matchesArchiveDir(item.relative_path) || matchesArchiveDir(item.path);
}

/** Extract Markdown ATX heading lines (`# ...`) from a specification body for full-text search indexing. */
export function extractHeadingSearchText(body?: string | null): string {
  const lines = String(body || "").replace(/\r\n?/g, "\n").split("\n");
  const headings: string[] = [];
  let activeFenceChar: "`" | "~" | null = null;
  let activeFenceLen = 0;

  for (const line of lines) {
    if (activeFenceChar !== null) {
      const closeMatch = /^[ ]{0,3}(`{3,}|~{3,})[ \t]*$/.exec(line);
      if (
        closeMatch &&
        closeMatch[1][0] === activeFenceChar &&
        closeMatch[1].length >= activeFenceLen
      ) {
        activeFenceChar = null;
        activeFenceLen = 0;
      }
      continue;
    }

    const openMatch = /^[ ]{0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (openMatch) {
      const fenceChar = openMatch[1][0] as "`" | "~";
      const info = openMatch[2];
      if (fenceChar === "~" || !info.includes("`")) {
        activeFenceChar = fenceChar;
        activeFenceLen = openMatch[1].length;
        continue;
      }
    }

    if (/^#{1,6}\s/.test(line)) {
      headings.push(line);
    }
  }

  return headings.join(" ");
}

/** Prefer a pre-resolved human title when distinct from its raw entity ID, otherwise resolve via `index`. */
export function resolvePrecomputedTitle(
  precomputedTitle?: string | null,
  entityId?: string | null,
  index?: Map<string, string>,
  fallback = ""
): string {
  const id = String(entityId || "").trim();
  const title = String(precomputedTitle || "").trim();
  if (title && title !== id && !looksLikeRawEntityId(title)) {
    return title;
  }
  if (!id) return fallback;
  return resolveEntityTitle(id, index, fallback);
}

const EntityLabelContext = React.createContext<Map<string, string>>(new Map());

export function EntityLabelProvider({
  data,
  children,
}: {
  data?: PortalData | null;
  children: React.ReactNode;
}) {
  const index = React.useMemo(() => buildEntityLabelIndex(data), [data]);
  return React.createElement(EntityLabelContext.Provider, { value: index }, children);
}

export function useEntityLabels(): Map<string, string> {
  return React.useContext(EntityLabelContext);
}
