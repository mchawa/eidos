import * as React from "react";

let activeLockCount = 0;
let savedBodyOverflow: string | null = null;

/** Test-only helper to clear module-level scroll-lock state between isolated unit tests. */
export function _resetBodyScrollLockForTests(): void {
  activeLockCount = 0;
  savedBodyOverflow = null;
}

/**
 * Ref-counted global `document.body.style.overflow` scroll lock.
 *
 * Only mutates `document.body.style.overflow` on `0 -> 1` and `1 -> 0` lock transitions,
 * preventing unmounted or closed `<Sheet open={false}>` instances and stacked overlays
 * (e.g. Full-Page C4 + Inspector Sheet, Contract -> Container transitions) from clobbering
 * active scroll locks or erasing pre-existing body overflow styles.
 */
export function useBodyScrollLock(locked: boolean): void {
  React.useEffect(() => {
    if (!locked) return;
    if (activeLockCount === 0) {
      savedBodyOverflow = document.body.style.overflow;
      document.body.style.overflow = "hidden";
    }
    activeLockCount += 1;
    return () => {
      activeLockCount = Math.max(0, activeLockCount - 1);
      if (activeLockCount === 0) {
        document.body.style.overflow = savedBodyOverflow ?? "";
        savedBodyOverflow = null;
      }
    };
  }, [locked]);
}
