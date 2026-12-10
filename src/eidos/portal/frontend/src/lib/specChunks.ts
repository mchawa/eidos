import * as React from "react";
import type { SpecItem } from "@/types";

export interface LoadedSpecChunk {
  id: string;
  body: string;
  frontmatter?: Record<string, any>;
}

const chunkCache = new Map<string, LoadedSpecChunk>();
const inflightRequests = new Map<string, Promise<LoadedSpecChunk | null>>();
const chunkPathById = new Map<string, string>();
const specPathById = new Map<string, string>();
const specPathByUpperId = new Map<string, string>();

/** Register spec metadata from PortalData so views can lazily fetch ./specs/<id>.json chunks. */
export function registerSpecChunks(specs: SpecItem[] = []): void {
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
    if (s.body_chunk) {
      chunkPathById.set(s.id, s.body_chunk);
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

  const pending = inflightRequests.get(specId);
  if (pending) return pending;

  const cleanRel = chunkRel.replace(/^\.?\//, "");
  const request = fetch(`./${cleanRel}`)
    .then((res) => (res.ok ? res.json() : null))
    .then((payload) => {
      inflightRequests.delete(specId);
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
        return loaded;
      }
      return null;
    })
    .catch(() => {
      inflightRequests.delete(specId);
      return null;
    });

  inflightRequests.set(specId, request);
  return request;
}

interface ResolvedSpecState {
  specId?: string;
  body: string;
  frontmatter?: Record<string, any>;
  loading: boolean;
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
  const hasInlineBody = typeof inlineBody === "string" && inlineBody.length > 0;
  const cached = specId ? chunkCache.get(specId) : undefined;
  const hasChunk = Boolean(specId && (explicitChunkPath || chunkPathById.has(specId)));

  const computeSyncState = (): ResolvedSpecState => {
    if (hasInlineBody) {
      return {
        specId,
        body: inlineBody,
        frontmatter: cached?.frontmatter,
        loading: false,
      };
    }
    if (!specId) {
      return { specId: undefined, body: "", frontmatter: undefined, loading: false };
    }
    if (cached) {
      return {
        specId,
        body: cached.body,
        frontmatter: cached.frontmatter,
        loading: false,
      };
    }
    return {
      specId,
      body: "",
      frontmatter: undefined,
      loading: hasChunk,
    };
  };

  const [state, setState] = React.useState<ResolvedSpecState>(computeSyncState);

  React.useEffect(() => {
    let cancelled = false;
    if (hasInlineBody) {
      setState({
        specId,
        body: inlineBody,
        frontmatter: specId ? chunkCache.get(specId)?.frontmatter : undefined,
        loading: false,
      });
      return;
    }
    if (!specId) {
      setState({ specId: undefined, body: "", frontmatter: undefined, loading: false });
      return;
    }
    const hit = chunkCache.get(specId);
    if (hit) {
      setState({
        specId,
        body: hit.body,
        frontmatter: hit.frontmatter,
        loading: false,
      });
      return;
    }
    if (!explicitChunkPath && !chunkPathById.has(specId)) {
      setState({ specId, body: "", frontmatter: undefined, loading: false });
      return;
    }
    setState({ specId, body: "", frontmatter: undefined, loading: true });
    loadSpecChunk(specId, explicitChunkPath).then((loaded) => {
      if (cancelled) return;
      if (loaded) {
        setState({
          specId,
          body: loaded.body,
          frontmatter: loaded.frontmatter,
          loading: false,
        });
      } else {
        setState({ specId, body: "", frontmatter: undefined, loading: false });
      }
    });
    return () => {
      cancelled = true;
    };
  }, [specId, inlineBody, explicitChunkPath, hasInlineBody]);

  if (hasInlineBody) {
    return {
      body: inlineBody,
      frontmatter: state.specId === specId ? state.frontmatter : cached?.frontmatter,
      loading: false,
    };
  }
  if (state.specId !== specId) {
    const sync = computeSyncState();
    return {
      body: sync.body,
      frontmatter: sync.frontmatter,
      loading: sync.loading,
    };
  }
  return {
    body: state.body,
    frontmatter: state.frontmatter,
    loading: state.loading,
  };
}
