import * as React from "react";

export interface IdentifiableEntity {
  id: string;
}

/**
 * Exact-then-case-insensitive entity lookup matching portal deep-link semantics.
 */
export function findEntityById<T extends IdentifiableEntity>(
  items: readonly T[] | undefined | null,
  targetId: string | null | undefined,
): T | undefined {
  if (!targetId || !items || items.length === 0) {
    return undefined;
  }
  const trimmed = String(targetId ?? "").trim();
  if (!trimmed) {
    return undefined;
  }
  const exact = items.find((item) => item.id === trimmed);
  if (exact) {
    return exact;
  }
  const upper = trimmed.toUpperCase();
  return items.find((item) => item.id != null && String(item.id).toUpperCase() === upper);
}

export interface TaggedSelection<K extends string> {
  kind: K;
  id: string;
}

/**
 * Store only a lightweight `{ kind, id }` selection key in React state and derive the live
 * entity payload from current portal `data` via `useMemo`. Automatically clears the selection
 * (and invokes `onClearSelected`) whenever a selected entity disappears after an SSE live reload.
 */
export function useSelectedEntity<K extends string, V>(
  resolve: (selection: TaggedSelection<K>) => V | null,
  onClearSelected?: () => void,
): {
  selection: TaggedSelection<K> | null;
  selected: V | null;
  select: (kind: K, id: string) => void;
  clear: (notify?: boolean) => void;
} {
  const [selection, setSelection] = React.useState<TaggedSelection<K> | null>(null);

  const selected = React.useMemo<V | null>(() => {
    if (!selection) return null;
    return resolve(selection);
  }, [selection, resolve]);

  React.useEffect(() => {
    if (selection && selected === null) {
      setSelection(null);
      onClearSelected?.();
    }
  }, [selection, selected, onClearSelected]);

  const select = React.useCallback((kind: K, id: string) => {
    setSelection({ kind, id });
  }, []);

  const clear = React.useCallback(
    (notify = false) => {
      setSelection(null);
      if (notify) {
        onClearSelected?.();
      }
    },
    [onClearSelected],
  );

  return { selection, selected, select, clear };
}
