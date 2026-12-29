import * as React from "react";
import type { SpecItem, SpecMutation } from "@/types";

export interface LoadedSpecChunk {
  id: string;
  body: string;
  frontmatter?: Record<string, any>;
}

function normalizeRawMutation(raw: Record<string, any>): SpecMutation {
  const normalized: SpecMutation = {
    ...raw,
    operation: String(raw.operation ?? "modify").trim().toLowerCase() || "modify",
    target: String(raw.target ?? "").trim(),
  };
  if (raw.title != null) {
    const titleStr = String(raw.title);
    if (titleStr.trim()) normalized.title = titleStr;
    else delete normalized.title;
  }
  if (raw.details != null) {
    const detailsStr = String(raw.details);
    if (detailsStr.trim()) normalized.details = detailsStr;
    else delete normalized.details;
  }
  return normalized;
}

/** Merge full frontmatter mutations (from a loaded ./specs/<id>.json chunk or inline spec frontmatter) into a delta's mutations list. */
export function hydrateDeltaMutations(
  baseMutations?: ReadonlyArray<SpecMutation> | null,
  chunkMutations?: ReadonlyArray<any> | null
): SpecMutation[] | undefined {
  const normalizedChunk = Array.isArray(chunkMutations)
    ? chunkMutations
        .filter((m): m is Record<string, any> => Boolean(m) && typeof m === "object" && !Array.isArray(m))
        .map(normalizeRawMutation)
    : [];

  const baseList = Array.isArray(baseMutations) ? [...baseMutations] : [];
  if (normalizedChunk.length === 0) {
    return baseMutations ? baseList : undefined;
  }
  if (baseList.length === 0) {
    return normalizedChunk;
  }
  if (baseList.length === normalizedChunk.length) {
    let changed = false;
    const merged = baseList.map((base, idx) => {
      const full = normalizedChunk[idx];
      const nextDetails = base.details || full.details;
      const nextExpect = base.expect ?? full.expect;
      const nextTitle = base.title || full.title;
      if (nextDetails !== base.details || nextExpect !== base.expect || nextTitle !== base.title) {
        changed = true;
        return {
          ...full,
          ...base,
          ...(nextTitle ? { title: nextTitle } : {}),
          ...(nextDetails ? { details: nextDetails } : {}),
          ...(nextExpect !== undefined ? { expect: nextExpect } : {}),
        };
      }
      return base;
    });
    return changed ? merged : baseList;
  }
  const baseHasDetails = baseList.some((m) => Boolean(m?.details));
  const chunkHasDetails = normalizedChunk.some((m) => Boolean(m.details));
  if (!baseHasDetails && chunkHasDetails) {
    return normalizedChunk;
  }
  return baseList;
}

const chunkCache = new Map<string, LoadedSpecChunk>();
const inflightRequests = new Map<string, Promise<LoadedSpecChunk | null>>();
const chunkPathById = new Map<string, string>();
const specPathById = new Map<string, string>();
const specPathByUpperId = new Map<string, string>();
const chunkListeners = new Set<() => void>();
let chunkCacheVersion = 0;
let registerGeneration = 0;

function subscribeChunkCache(listener: () => void): () => void {
  chunkListeners.add(listener);
  return () => {
    chunkListeners.delete(listener);
  };
}

function getChunkCacheVersion(): number {
  return chunkCacheVersion;
}

function notifyChunkListeners(): void {
  chunkCacheVersion += 1;
  chunkListeners.forEach((listener) => listener());
}

/** Register spec metadata from PortalData so views can lazily fetch ./specs/<id>.json chunks. */
export function registerSpecChunks(specs: SpecItem[] = []): void {
  registerGeneration += 1;
  inflightRequests.clear();
  const seenIds = new Set<string>();
  const seenUpperIds = new Set<string>();
  specs.forEach((s) => {
    if (!s || !s.id) return;
    seenIds.add(s.id);
    const upperId = s.id.toUpperCase();
    seenUpperIds.add(upperId);
    if (s.path) {
      specPathById.set(s.id, s.path);
      specPathByUpperId.set(upperId, s.path);
    } else {
      specPathById.delete(s.id);
      specPathByUpperId.delete(upperId);
    }
    const prevChunkPath = chunkPathById.get(s.id);
    if (s.body_chunk) {
      chunkPathById.set(s.id, s.body_chunk);
      if (prevChunkPath && prevChunkPath !== s.body_chunk && !(typeof s.body === "string" && s.body.length > 0)) {
        chunkCache.delete(s.id);
      }
    } else {
      chunkPathById.delete(s.id);
    }
    if (typeof s.body === "string" && (s.body.length > 0 || !s.body_chunk)) {
      chunkCache.set(s.id, {
        id: s.id,
        body: s.body,
        frontmatter: s.frontmatter,
      });
    }
  });
  for (const existingId of Array.from(chunkCache.keys())) {
    if (!seenIds.has(existingId)) {
      chunkCache.delete(existingId);
    }
  }
  for (const existingId of Array.from(chunkPathById.keys())) {
    if (!seenIds.has(existingId)) {
      chunkPathById.delete(existingId);
    }
  }
  for (const existingId of Array.from(specPathById.keys())) {
    if (!seenIds.has(existingId)) {
      specPathById.delete(existingId);
    }
  }
  for (const existingUpper of Array.from(specPathByUpperId.keys())) {
    if (!seenUpperIds.has(existingUpper)) {
      specPathByUpperId.delete(existingUpper);
    }
  }
  notifyChunkListeners();
}

/** Return the repo-relative path for a specification ID from an optional specs list or registered portal metadata. */
export function getSpecPathById(
  specId?: string | null,
  specs?: ReadonlyArray<{ id?: string; path?: string }>
): string | undefined {
  if (!specId) return undefined;
  if (specs && specs.length > 0) {
    const upper = specId.toUpperCase();
    const matched =
      specs.find((s) => s.id === specId && Boolean(s.path)) ??
      specs.find((s) => Boolean(s.id) && s.id!.toUpperCase() === upper && Boolean(s.path));
    if (matched?.path) return matched.path;
  }
  return specPathById.get(specId) ?? specPathByUpperId.get(specId.toUpperCase());
}

/** True when either an inline body is already available or a local static chunk exists for specId. */
export function hasSpecBodyOrChunk(specId?: string, inlineBody?: string): boolean {
  if (typeof inlineBody === "string" && inlineBody.length > 0) return true;
  if (!specId) return false;
  return Boolean(chunkCache.get(specId)?.body) || chunkPathById.has(specId);
}

/** Lazily load and memoize a local ./specs/<id>.json chunk emitted by `eidos portal build`. */
export async function loadSpecChunk(
  specId: string,
  explicitChunkPath?: string
): Promise<LoadedSpecChunk | null> {
  if (!specId) return null;
  const cached = chunkCache.get(specId);
  if (cached) return cached;

  const chunkRel = explicitChunkPath || chunkPathById.get(specId);
  if (!chunkRel) return null;

  const cleanRel = chunkRel.replace(/^\.?\//, "");
  const inflightKey = `${specId}\u0000${cleanRel}`;
  const pending = inflightRequests.get(inflightKey);
  if (pending) return pending;

  const startGen = registerGeneration;
  const request = fetch(`./${cleanRel}`)
    .then((res) => (res.ok ? res.json() : null))
    .then((payload) => {
      if (inflightRequests.get(inflightKey) === request) {
        inflightRequests.delete(inflightKey);
      }
      // Discard stale fetch completions if registerSpecChunks ran while the request was in flight.
      if (registerGeneration !== startGen) {
        return null;
      }
      if (payload && typeof payload.body === "string") {
        const loaded: LoadedSpecChunk = {
          id: payload.id || specId,
          body: payload.body,
          frontmatter:
            payload.frontmatter && typeof payload.frontmatter === "object"
              ? payload.frontmatter
              : undefined,
        };
        chunkCache.set(specId, loaded);
        notifyChunkListeners();
        return loaded;
      }
      return null;
    })
    .catch(() => {
      if (inflightRequests.get(inflightKey) === request) {
        inflightRequests.delete(inflightKey);
      }
      return null;
    });

  inflightRequests.set(inflightKey, request);
  return request;
}

/** React hook resolving inline spec prose or lazily fetching its local ./specs/<id>.json chunk. */
export function useResolvedSpecBody(
  specId?: string,
  inlineBody?: string,
  explicitChunkPath?: string
): {
  body: string;
  frontmatter?: Record<string, any>;
  loading: boolean;
} {
  // Subscribe to module-level cache mutations so SSE live reloads (including frontmatter-only edits)
  // immediately reflect fresh chunkCache values without split-brain React state.
  React.useSyncExternalStore(
    subscribeChunkCache,
    getChunkCacheVersion,
    getChunkCacheVersion
  );

  const hasInlineBody = typeof inlineBody === "string" && inlineBody.length > 0;
  const cached = specId ? chunkCache.get(specId) : undefined;
  const chunkPath = specId ? explicitChunkPath || chunkPathById.get(specId) : undefined;
  const fetchKey =
    !hasInlineBody && specId && !cached && chunkPath
      ? `${registerGeneration}\u0000${specId}\u0000${chunkPath}`
      : null;
  const [settledFetchKey, setSettledFetchKey] = React.useState<string | null>(null);

  React.useEffect(() => {
    if (!fetchKey || !specId) return;
    let cancelled = false;
    loadSpecChunk(specId, explicitChunkPath).finally(() => {
      if (!cancelled) {
        setSettledFetchKey(fetchKey);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [fetchKey, specId, explicitChunkPath]);

  if (hasInlineBody) {
    return {
      body: inlineBody,
      frontmatter: cached?.frontmatter,
      loading: false,
    };
  }
  if (!specId) {
    return { body: "", frontmatter: undefined, loading: false };
  }
  if (cached) {
    return {
      body: cached.body,
      frontmatter: cached.frontmatter,
      loading: false,
    };
  }
  return {
    body: "",
    frontmatter: undefined,
    loading: Boolean(fetchKey && settledFetchKey !== fetchKey),
  };
}
