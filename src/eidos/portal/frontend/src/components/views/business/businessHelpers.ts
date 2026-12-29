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
  return String(raw ?? "")
    .trim()
    .replace(/\\/g, "/")
    .replace(/^(?:\.\.\/|\.\/)+/, "")
    .replace(/^\/+/, "");
}

export function matchesEntityRef(
  ref: string | undefined | null,
  entity: { id: string; path?: string }
): boolean {
  const cleanedRef = String(ref ?? "").trim();
  const entityId = String(entity.id ?? "");
  if (!cleanedRef || !entityId) return false;
  if (cleanedRef === entityId) return true;

  if (entity.path) {
    const cleanedPath = String(entity.path ?? "").trim();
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

  const escaped = entityId.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?<![A-Za-z0-9_-])${escaped}(?![A-Za-z0-9_-])`, "i").test(cleanedRef);
}

export function resolveEntityByRef<T extends { id: string; path?: string }>(
  byId: Map<string, T>,
  ref: string
): T | undefined {
  const cleanedRef = String(ref ?? "").trim();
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
    String(dom.id ?? "").toLowerCase().includes(q) ||
    String(dom.title ?? "").toLowerCase().includes(q) ||
    String(dom.mission ?? "").toLowerCase().includes(q) ||
    String(dom.classification ?? "").toLowerCase().includes(q) ||
    Boolean(
      Array.isArray(dom.boundaries?.responsibilities) &&
        dom.boundaries.responsibilities.some((r) => String(r ?? "").toLowerCase().includes(q))
    )
  );
}

export function capabilityMatchesQuery(cap: SpecCapability, q: string): boolean {
  return (
    String(cap.id ?? "").toLowerCase().includes(q) ||
    String(cap.title ?? "").toLowerCase().includes(q) ||
    String(cap.summary ?? "").toLowerCase().includes(q) ||
    String(cap.status ?? "").toLowerCase().includes(q) ||
    String(cap.business?.jtbd ?? "").toLowerCase().includes(q)
  );
}
