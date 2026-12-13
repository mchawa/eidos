import type {
  SpecCapability,
  SpecDomain,
  SpecInvariant,
  SpecPersona,
  SpecPolicy,
} from "@/types";

export type SelectedBusinessEntity =
  | { type: "domain"; item: SpecDomain }
  | { type: "capability"; item: SpecCapability }
  | { type: "policy"; item: SpecPolicy }
  | { type: "persona"; item: SpecPersona }
  | { type: "invariant"; item: SpecInvariant };

export function normalizeSpecRefPath(raw: string): string {
  return raw
    .trim()
    .replace(/\\/g, "/")
    .replace(/^(?:\.\.\/|\.\/)+/, "")
    .replace(/^\/+/, "");
}

export function matchesEntityRef(
  ref: string | undefined | null,
  entity: { id: string; path?: string }
): boolean {
  const cleanedRef = (ref || "").trim();
  if (!cleanedRef || !entity.id) return false;
  if (cleanedRef === entity.id) return true;

  if (entity.path) {
    const cleanedPath = entity.path.trim();
    if (cleanedRef === cleanedPath) return true;
    const normRef = normalizeSpecRefPath(cleanedRef);
    const normPath = normalizeSpecRefPath(cleanedPath);
    if (
      normRef &&
      normPath &&
      (normRef === normPath ||
        normPath.endsWith(`/${normRef}`) ||
        normRef.endsWith(`/${normPath}`))
    ) {
      return true;
    }
  }

  const escaped = entity.id.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?<![A-Za-z0-9_-])${escaped}(?![A-Za-z0-9_-])`, "i").test(cleanedRef);
}

export function resolveEntityByRef<T extends { id: string; path?: string }>(
  byId: Map<string, T>,
  ref: string
): T | undefined {
  const cleanedRef = (ref || "").trim();
  if (!cleanedRef) return undefined;
  if (byId.has(cleanedRef)) return byId.get(cleanedRef);
  const seen = new Set<T>();
  for (const item of byId.values()) {
    if (seen.has(item)) continue;
    seen.add(item);
    if (matchesEntityRef(cleanedRef, item)) {
      return item;
    }
  }
  return undefined;
}

export function domainOwnsCapability(dom: SpecDomain, cap: SpecCapability): boolean {
  return (
    cap.domain === dom.id ||
    (Boolean(dom.path) && cap.domain === dom.path) ||
    Boolean(dom.capabilities?.includes(cap.id))
  );
}

export function domainMatchesQuery(dom: SpecDomain, q: string): boolean {
  return (
    (dom.id || "").toLowerCase().includes(q) ||
    (dom.title || "").toLowerCase().includes(q) ||
    (dom.mission || "").toLowerCase().includes(q) ||
    (dom.classification || "").toLowerCase().includes(q) ||
    Boolean(dom.boundaries?.responsibilities?.some((r) => (r || "").toLowerCase().includes(q)))
  );
}

export function capabilityMatchesQuery(cap: SpecCapability, q: string): boolean {
  return (
    (cap.id || "").toLowerCase().includes(q) ||
    (cap.title || "").toLowerCase().includes(q) ||
    (cap.summary || "").toLowerCase().includes(q) ||
    (cap.status || "").toLowerCase().includes(q) ||
    (cap.business?.jtbd || "").toLowerCase().includes(q)
  );
}
