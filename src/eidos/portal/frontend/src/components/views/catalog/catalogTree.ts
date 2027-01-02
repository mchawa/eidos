import {
  AlertCircle,
  Box,
  Brain,
  Briefcase,
  FileCode,
  GitBranch,
  Layers,
  Lightbulb,
  Network,
  Palette,
  ShieldCheck,
  Smartphone,
  Users,
} from "lucide-react";
import {
  formatDisplayTitle,
  isArchivedSpecItem,
} from "@/lib/presentation";
import {
  resolveRelativeSpecPath,
  specPathSegmentsMatchResolved,
} from "@/lib/specNav";
import type { SpecItem } from "@/types";

export interface SpecCategoryDefinition {
  id: string;
  name: string;
  description: string;
  icon: any;
  color: string;
  badgeBg: string;
  types: string[];
}

export interface SubGroupNode {
  id: string;
  name: string;
  badge?: string;
  description?: string;
  icon?: any;
  parentSpec?: SpecItem;
  specs: SpecItem[];
}

export interface HierarchyBranch {
  id: string;
  name: string;
  description: string;
  icon: any;
  color: string;
  badgeBg: string;
  types: string[];
  subgroups: SubGroupNode[];
  total: number;
  validCount: number;
}

export const SPEC_CATEGORIES: SpecCategoryDefinition[] = [
  {
    id: "governance",
    name: "Overview & Policies",
    description: "System overview, security scope, and organization-wide governance policies",
    icon: ShieldCheck,
    color: "text-emerald-500",
    badgeBg: "bg-emerald-500/10 text-emerald-500 border-emerald-500/20",
    types: ["product/system", "tech/security", "product/policy"],
  },
  {
    id: "domains",
    name: "Domains & Capabilities",
    description: "Product areas, capabilities, and business rules",
    icon: Briefcase,
    color: "text-indigo-500",
    badgeBg: "bg-indigo-500/10 text-indigo-500 border-indigo-500/20",
    types: ["product/domain", "product/capability"],
  },
  {
    id: "architecture",
    name: "Architecture & Systems",
    description: "System structure, containers, components, and interfaces",
    icon: Network,
    color: "text-blue-500",
    badgeBg: "bg-blue-500/10 text-blue-500 border-blue-500/20",
    types: ["tech/architecture", "tech/container", "tech/component", "tech/contract"],
  },
  {
    id: "design",
    name: "Design Systems & Experience",
    description: "Design tokens, client apps, screens, UI components, and user flows",
    icon: Palette,
    color: "text-pink-500",
    badgeBg: "bg-pink-500/10 text-pink-500 border-pink-500/20",
    types: [
      "design/system",
      "design/client",
      "design/screen",
      "design/ui-component",
      "design/flow",
    ],
  },
  {
    id: "personas_research",
    name: "Personas & Explorations",
    description: "User personas and research explorations",
    icon: Lightbulb,
    color: "text-amber-500",
    badgeBg: "bg-amber-500/10 text-amber-500 border-amber-500/20",
    types: ["product/persona", "product/exploration"],
  },
  {
    id: "deltas",
    name: "Change Proposals",
    description: "Planned changes and system evolution history",
    icon: GitBranch,
    color: "text-purple-500",
    badgeBg: "bg-purple-500/10 text-purple-500 border-purple-500/20",
    types: ["delta/mutation"],
  },
  {
    id: "memory",
    name: "Team Memory",
    description: "Shared operational notes, lessons, and project context",
    icon: Brain,
    color: "text-teal-500",
    badgeBg: "bg-teal-500/10 text-teal-500 border-teal-500/20",
    types: ["agent/memory"],
  },
];

export interface OrderedSpecEntry {
  spec: SpecItem;
  branchId: string;
  branchName: string;
  subgroupId: string;
  subgroupName: string;
  isParent: boolean;
}

function normalizePosixPath(p: string): string {
  return p.replace(/\\/g, "/").replace(/\/+/g, "/").replace(/^\.\//, "").trim();
}

function splitPathSegments(p: string): string[] {
  return normalizePosixPath(p)
    .split("/")
    .filter((s) => Boolean(s) && s !== ".");
}

function sourcePathHasEidosRoot(sourcePath: string): boolean {
  const norm = sourcePath.replace(/\\/g, "/").trim();
  const segs = splitPathSegments(norm);
  if (norm.startsWith("/")) {
    return segs.some((s) => s.toLowerCase() === "eidos");
  }
  return segs[0]?.toLowerCase() === "eidos";
}

function matchesCanonicalResolvedPath(
  candidatePath: string,
  resolved: string,
  sourceHasEidos: boolean
): boolean {
  const candSegs = splitPathSegments(candidatePath);
  const resSegs = splitPathSegments(resolved);
  if (specPathSegmentsMatchResolved(candSegs, resSegs, sourceHasEidos, true)) {
    return true;
  }
  const candLow = candSegs.join("/").toLowerCase();
  const resLow = resSegs.join("/").toLowerCase();
  return Boolean(candLow && resLow && candLow.startsWith("eidos/") && resLow.endsWith(`/${candLow}`));
}

/**
 * Resolve a raw frontmatter reference (canonical ID, repo-relative path, or relative `.md` path)
 * against a list of candidate specs using canonical specNav relative path resolution and segment-boundary suffix matching.
 */
export function findMatchingSpecs<T extends Pick<SpecItem, "id" | "path">>(
  rawRef: unknown,
  candidates: T[],
  sourcePath?: string
): T[] {
  if (typeof rawRef !== "string") return [];
  const ref = rawRef.trim();
  if (!ref) return [];

  const refLow = ref.toLowerCase();
  const byId = candidates.filter((c) => c.id === ref || c.id.toLowerCase() === refLow);
  if (byId.length > 0) return byId;

  const cleanRef = ref.split("#")[0].replace(/\\/g, "/").trim();
  if (!cleanRef) return [];

  const isExplicitRelative = cleanRef.startsWith("./") || cleanRef.startsWith("../");
  if (isExplicitRelative && sourcePath) {
    const resolved = resolveRelativeSpecPath(cleanRef, sourcePath);
    if (!resolved) return [];
    const hasEidos = sourcePathHasEidosRoot(sourcePath);
    return candidates.filter((c) => matchesCanonicalResolvedPath(c.path || "", resolved, hasEidos));
  }

  const normRef = normalizePosixPath(cleanRef).toLowerCase();
  const exactPath = candidates.filter(
    (c) => normalizePosixPath(c.path || "").toLowerCase() === normRef
  );
  if (exactPath.length > 0) return exactPath;

  if (sourcePath && !cleanRef.startsWith("/")) {
    const resolved = resolveRelativeSpecPath(cleanRef, sourcePath);
    if (resolved) {
      const hasEidos = sourcePathHasEidosRoot(sourcePath);
      const relMatches = candidates.filter((c) =>
        matchesCanonicalResolvedPath(c.path || "", resolved, hasEidos)
      );
      if (relMatches.length > 0) return relMatches;
    }
  }

  const strippedRef = cleanRef.replace(/^(?:\.\.?\/)+/, "").replace(/^\/+/, "").toLowerCase();
  if (!strippedRef) return [];
  return candidates.filter((c) => {
    const targetLow = normalizePosixPath(c.path || "").toLowerCase();
    return Boolean(targetLow) && (targetLow === strippedRef || targetLow.endsWith(`/${strippedRef}`));
  });
}

export function buildExpandedAllMap(branches: HierarchyBranch[]): Record<string, boolean> {
  const next: Record<string, boolean> = {};
  branches.forEach((b) => {
    next[b.id] = true;
    b.subgroups.forEach((sg) => {
      next[sg.id] = true;
    });
  });
  return next;
}

export function buildCollapsedAllMap(branches: HierarchyBranch[]): Record<string, boolean> {
  const next: Record<string, boolean> = {};
  SPEC_CATEGORIES.forEach((c) => {
    next[c.id] = false;
  });
  branches.forEach((b) => {
    next[b.id] = false;
    b.subgroups.forEach((sg) => {
      next[sg.id] = false;
    });
  });
  return next;
}

export function buildCatalogHierarchy(
  filteredSpecs: SpecItem[],
  allSpecs: SpecItem[]
): HierarchyBranch[] {
  const branches: HierarchyBranch[] = SPEC_CATEGORIES.map((cat) => {
    const catSpecs = filteredSpecs.filter((s) => cat.types.includes(s.type));
    const subgroups: SubGroupNode[] = [];

    if (cat.id === "domains") {
      const domainSpecs = catSpecs.filter((s) => s.type === "product/domain");
      const capSpecs = catSpecs.filter((s) => s.type === "product/capability");
      const assignedCaps = new Set<string>();

      domainSpecs.forEach((dom) => {
        const domSlug = dom.id.toLowerCase().replace(/^dom-/, "");
        const domCaps = capSpecs.filter((c) => {
          const explicitDom = typeof c.frontmatter?.domain === "string" ? c.frontmatter.domain.trim() : "";
          if (explicitDom) {
            return findMatchingSpecs(explicitDom, domainSpecs, c.path).some((m) => m.id === dom.id);
          }
          const normPath = (c.path || "").replace(/\\/g, "/").toLowerCase();
          return normPath.includes(`/domains/${domSlug}/`) || normPath.startsWith(`domains/${domSlug}/`);
        });
        domCaps.forEach((c) => assignedCaps.add(c.id));

        subgroups.push({
          id: `subgroup-${dom.id}`,
          name: formatDisplayTitle(dom.title, dom.id),
          badge: "Domain",
          icon: Briefcase,
          parentSpec: dom,
          specs: domCaps,
        });
      });

      const orphanCaps = capSpecs.filter((c) => !assignedCaps.has(c.id));
      if (orphanCaps.length > 0) {
        subgroups.push({
          id: "subgroup-orphan-capabilities",
          name: "Other Capabilities",
          badge: "Capabilities",
          icon: Layers,
          specs: orphanCaps,
        });
      }
    } else if (cat.id === "design") {
      const dsSpecs = catSpecs.filter((s) => s.type === "design/system");
      const uicSpecs = catSpecs.filter((s) => s.type === "design/ui-component");
      const clientSpecs = catSpecs.filter((s) => s.type === "design/client");
      const screenSpecs = catSpecs.filter((s) => s.type === "design/screen");
      const flowSpecs = catSpecs.filter((s) => s.type === "design/flow");

      const dirOf = (p?: string) => (p ? p.replace(/\\/g, "/").substring(0, p.replace(/\\/g, "/").lastIndexOf("/")) : "");
      const allDsSpecs = allSpecs.filter((s) => s.type === "design/system");
      const dsDirCounts = new Map<string, number>();
      allDsSpecs.forEach((ds) => {
        const d = dirOf(ds.path);
        if (d) dsDirCounts.set(d, (dsDirCounts.get(d) ?? 0) + 1);
      });
      const bestPrefixOwner = (itemPath: string, owners: SpecItem[], dirCounts: Map<string, number>): string | null => {
        const normItem = (itemPath || "").replace(/\\/g, "/");
        let bestId: string | null = null;
        let bestLen = -1;
        owners.forEach((owner) => {
          const oDir = dirOf(owner.path);
          if (!oDir || !normItem.startsWith(`${oDir}/`)) return;
          if ((dirCounts.get(oDir) ?? 0) > 1) return;
          if (oDir.length > bestLen) {
            bestLen = oDir.length;
            bestId = owner.id;
          }
        });
        return bestId;
      };

      dsSpecs.forEach((ds) => {
        const boundUics = uicSpecs.filter((u) => {
          const rawDsRef = u.frontmatter?.design_system;
          if (typeof rawDsRef === "string" && rawDsRef.trim()) {
            const explicitMatches = findMatchingSpecs(rawDsRef, dsSpecs, u.path);
            return explicitMatches.some((m) => m.id === ds.id);
          }
          if (ds.id.toLowerCase() in (u.frontmatter || {})) {
            return true;
          }
          return bestPrefixOwner(u.path, allDsSpecs, dsDirCounts) === ds.id;
        });
        subgroups.push({
          id: `subgroup-${ds.id}`,
          name: formatDisplayTitle(ds.title, ds.id),
          badge: "Design System",
          icon: Palette,
          parentSpec: ds,
          specs: boundUics,
        });
      });

      const allClientSpecs = allSpecs.filter((s) => s.type === "design/client");
      const clientDirCounts = new Map<string, number>();
      allClientSpecs.forEach((clt) => {
        const d = dirOf(clt.path);
        if (d) clientDirCounts.set(d, (clientDirCounts.get(d) ?? 0) + 1);
      });

      const explicitScreensByClient = new Map<string, Set<string>>();
      const explicitFlowsByClient = new Map<string, Set<string>>();
      const allExplicitScreenIds = new Set<string>();
      const allExplicitFlowIds = new Set<string>();

      allClientSpecs.forEach((clt) => {
        const cltScreensList: string[] = Array.isArray(clt.frontmatter?.screens)
          ? clt.frontmatter.screens
          : [];
        const cltFlowsList: string[] = Array.isArray(clt.frontmatter?.flows)
          ? clt.frontmatter.flows
          : [];
        cltScreensList.forEach((ref) => {
          findMatchingSpecs(ref, screenSpecs, clt.path).forEach((m) => allExplicitScreenIds.add(m.id));
        });
        cltFlowsList.forEach((ref) => {
          findMatchingSpecs(ref, flowSpecs, clt.path).forEach((m) => allExplicitFlowIds.add(m.id));
        });
      });
      screenSpecs.forEach((sc) => {
        if (typeof sc.frontmatter?.client === "string" && sc.frontmatter.client.trim()) {
          allExplicitScreenIds.add(sc.id);
        }
      });
      flowSpecs.forEach((fl) => {
        const hasDirectClient =
          typeof fl.frontmatter?.client === "string" && fl.frontmatter.client.trim().length > 0;
        const hasStepClient =
          Array.isArray(fl.frontmatter?.steps) &&
          fl.frontmatter.steps.some(
            (st: any) => typeof st?.client === "string" && st.client.trim().length > 0
          );
        if (hasDirectClient || hasStepClient) {
          allExplicitFlowIds.add(fl.id);
        }
      });

      clientSpecs.forEach((clt) => {
        const cltScreensList: string[] = Array.isArray(clt.frontmatter?.screens)
          ? clt.frontmatter.screens
          : [];
        const cltFlowsList: string[] = Array.isArray(clt.frontmatter?.flows)
          ? clt.frontmatter.flows
          : [];
        const sSet = new Set(
          cltScreensList.flatMap((ref) =>
            findMatchingSpecs(ref, screenSpecs, clt.path).map((m) => m.id)
          )
        );
        const fSet = new Set(
          cltFlowsList.flatMap((ref) =>
            findMatchingSpecs(ref, flowSpecs, clt.path).map((m) => m.id)
          )
        );
        screenSpecs.forEach((sc) => {
          if (findMatchingSpecs(sc.frontmatter?.client, clientSpecs, sc.path).some((m) => m.id === clt.id)) {
            sSet.add(sc.id);
          }
        });
        flowSpecs.forEach((fl) => {
          const directMatch = findMatchingSpecs(fl.frontmatter?.client, clientSpecs, fl.path).some((m) => m.id === clt.id);
          const stepMatch =
            Array.isArray(fl.frontmatter?.steps) &&
            fl.frontmatter.steps.some((st: any) =>
              findMatchingSpecs(st?.client, clientSpecs, fl.path).some((m) => m.id === clt.id)
            );
          if (directMatch || stepMatch) {
            fSet.add(fl.id);
          }
        });
        explicitScreensByClient.set(clt.id, sSet);
        explicitFlowsByClient.set(clt.id, fSet);
        sSet.forEach((id) => allExplicitScreenIds.add(id));
        fSet.forEach((id) => allExplicitFlowIds.add(id));
      });

      clientSpecs.forEach((clt) => {
        const matchedScreenIds = explicitScreensByClient.get(clt.id) ?? new Set<string>();
        const matchedFlowIds = explicitFlowsByClient.get(clt.id) ?? new Set<string>();
        const clientScreens = screenSpecs.filter((sc) => {
          if (allExplicitScreenIds.has(sc.id)) {
            return matchedScreenIds.has(sc.id);
          }
          return bestPrefixOwner(sc.path, allClientSpecs, clientDirCounts) === clt.id;
        });
        const clientFlows = flowSpecs.filter((fl) => {
          if (allExplicitFlowIds.has(fl.id)) {
            return matchedFlowIds.has(fl.id);
          }
          return bestPrefixOwner(fl.path, allClientSpecs, clientDirCounts) === clt.id;
        });
        subgroups.push({
          id: `subgroup-${clt.id}`,
          name: formatDisplayTitle(clt.title, clt.id),
          badge: "Client App",
          icon: Smartphone,
          parentSpec: clt,
          specs: [...clientScreens, ...clientFlows],
        });
      });

      const boundIds = new Set(
        subgroups.flatMap((g) => [
          ...(g.parentSpec ? [g.parentSpec.id] : []),
          ...g.specs.map((s) => s.id),
        ])
      );
      const leftover = catSpecs.filter((s) => !boundIds.has(s.id));
      if (leftover.length > 0) {
        subgroups.push({
          id: "subgroup-other-design",
          name: "Other Design Documents",
          badge: "Design",
          icon: Palette,
          specs: leftover,
        });
      }
    } else if (cat.id === "architecture") {
      const archOverview = catSpecs.filter((s) => s.type === "tech/architecture");
      const containers = catSpecs.filter((s) => s.type === "tech/container");
      const components = catSpecs.filter((s) => s.type === "tech/component");
      const contracts = catSpecs.filter((s) => s.type === "tech/contract");

      archOverview.forEach((arch) => {
        subgroups.push({
          id: `subgroup-${arch.id}`,
          name: formatDisplayTitle(arch.title, arch.id),
          badge: "Architecture",
          icon: Network,
          parentSpec: arch,
          specs: [],
        });
      });

      if (containers.length > 0) {
        subgroups.push({
          id: "subgroup-c4-containers",
          name: "System Containers",
          badge: "Containers",
          icon: Box,
          specs: containers,
        });
      }

      if (components.length > 0) {
        subgroups.push({
          id: "arch-components",
          name: "Internal Components",
          badge: "Components",
          icon: Layers,
          specs: components,
        });
      }

      if (contracts.length > 0) {
        subgroups.push({
          id: "subgroup-c4-contracts",
          name: "Interface Contracts",
          badge: "Contracts",
          icon: FileCode,
          specs: contracts,
        });
      }
    } else if (cat.id === "governance") {
      const systemSpecs = catSpecs.filter((s) => s.type === "product/system");
      const securitySpecs = catSpecs.filter((s) => s.type === "tech/security");
      const policySpecs = catSpecs.filter((s) => s.type === "product/policy");

      systemSpecs.forEach((sys) => {
        subgroups.push({
          id: `subgroup-${sys.id}`,
          name: formatDisplayTitle(sys.title, sys.id),
          badge: "System Overview",
          icon: ShieldCheck,
          parentSpec: sys,
          specs: [],
        });
      });

      securitySpecs.forEach((sec) => {
        subgroups.push({
          id: `subgroup-${sec.id}`,
          name: formatDisplayTitle(sec.title, sec.id),
          badge: "Security Scope",
          icon: ShieldCheck,
          parentSpec: sec,
          specs: [],
        });
      });

      if (policySpecs.length > 0) {
        subgroups.push({
          id: "subgroup-policies",
          name: "Governance Policies",
          badge: "Policies",
          icon: ShieldCheck,
          specs: policySpecs,
        });
      }
    } else if (cat.id === "personas_research") {
      const personas = catSpecs.filter((s) => s.type === "product/persona");
      const explorations = catSpecs.filter((s) => s.type === "product/exploration");

      if (personas.length > 0) {
        subgroups.push({
          id: "subgroup-personas",
          name: "Personas",
          badge: "Personas",
          icon: Users,
          specs: personas,
        });
      }

      if (explorations.length > 0) {
        subgroups.push({
          id: "subgroup-explorations",
          name: "Explorations & Research",
          badge: "Explorations",
          icon: Lightbulb,
          specs: explorations,
        });
      }
    } else if (cat.id === "deltas") {
      const isArch = (s: SpecItem) =>
        isArchivedSpecItem({ path: s.path, status: s.frontmatter?.status }, "deltas/archive/");
      const archived = catSpecs.filter((s) => isArch(s));
      const applied = catSpecs.filter(
        (s) => !isArch(s) && String(s.frontmatter?.status ?? "").toLowerCase() === "applied"
      );
      const pending = catSpecs.filter(
        (s) => !isArch(s) && String(s.frontmatter?.status ?? "").toLowerCase() !== "applied"
      );

      if (pending.length > 0) {
        subgroups.push({
          id: "subgroup-deltas-pending",
          name: `Open Change Proposals`,
          badge: "Open",
          icon: GitBranch,
          specs: pending,
        });
      }

      if (applied.length > 0) {
        subgroups.push({
          id: "subgroup-deltas-applied",
          name: `Applied Changes`,
          badge: "Applied",
          icon: GitBranch,
          specs: applied,
        });
      }

      if (archived.length > 0) {
        subgroups.push({
          id: "subgroup-deltas-archived",
          name: `Archived Changes`,
          badge: "Archived",
          icon: GitBranch,
          specs: archived,
        });
      }
    } else if (cat.id === "memory") {
      const isArchMem = (s: SpecItem) =>
        isArchivedSpecItem(
          { path: s.path, status: s.frontmatter?.status },
          "memory/archive/",
          ["promoted"]
        );
      const archivedMems = catSpecs.filter((s) => isArchMem(s));
      const activeMems = catSpecs.filter((s) => !isArchMem(s));
      if (activeMems.length > 0) {
        subgroups.push({
          id: "subgroup-memory-active",
          name: `Active Team Notes`,
          badge: "Active",
          icon: Brain,
          specs: activeMems,
        });
      }
      if (archivedMems.length > 0) {
        subgroups.push({
          id: "subgroup-memory-archived",
          name: `Archived & Promoted Notes`,
          badge: "Archived",
          icon: Brain,
          specs: archivedMems,
        });
      }
    }

    const seenSubSpecKeys = new Set<string>();
    const allSubSpecs: SpecItem[] = [];
    const pushUniqueSubSpec = (spec: SpecItem) => {
      const key = spec.id || spec.path;
      if (!key || !seenSubSpecKeys.has(key)) {
        if (key) seenSubSpecKeys.add(key);
        allSubSpecs.push(spec);
      }
    };
    subgroups.forEach((sg) => {
      if (sg.parentSpec) pushUniqueSubSpec(sg.parentSpec);
      sg.specs.forEach(pushUniqueSubSpec);
    });
    const validCount = allSubSpecs.filter((s) => s.is_valid).length;

    return {
      ...cat,
      subgroups,
      total: allSubSpecs.length,
      validCount,
    };
  });

  const knownTypes = new Set(SPEC_CATEGORIES.flatMap((c) => c.types));
  const unknownSpecs = filteredSpecs.filter((s) => !knownTypes.has(s.type));
  if (unknownSpecs.length > 0) {
    branches.push({
      id: "unclassified",
      name: "Unclassified / Invalid",
      description: "Specifications with unknown or invalid frontmatter types",
      icon: AlertCircle,
      color: "text-rose-500",
      badgeBg: "bg-rose-500/10 text-rose-500 border-rose-500/20",
      types: Array.from(new Set(unknownSpecs.map((s) => s.type))),
      subgroups: [
        {
          id: "subgroup-unclassified",
          name: "Unclassified Specifications",
          badge: "Invalid",
          icon: AlertCircle,
          specs: unknownSpecs,
        },
      ],
      total: unknownSpecs.length,
      validCount: unknownSpecs.filter((s) => s.is_valid).length,
    });
  }
  return branches;
}

export function flattenOrderedSpecs(branches: HierarchyBranch[]): OrderedSpecEntry[] {
  const entries: OrderedSpecEntry[] = [];
  const seen = new Set<string>();
  branches.forEach((branch) => {
    branch.subgroups.forEach((sg) => {
      if (sg.parentSpec && !seen.has(sg.parentSpec.id)) {
        seen.add(sg.parentSpec.id);
        entries.push({
          spec: sg.parentSpec,
          branchId: branch.id,
          branchName: branch.name,
          subgroupId: sg.id,
          subgroupName: sg.name,
          isParent: true,
        });
      }
      sg.specs.forEach((sp) => {
        if (!seen.has(sp.id)) {
          seen.add(sp.id);
          entries.push({
            spec: sp,
            branchId: branch.id,
            branchName: branch.name,
            subgroupId: sg.id,
            subgroupName: sg.name,
            isParent: false,
          });
        }
      });
    });
  });
  return entries;
}
