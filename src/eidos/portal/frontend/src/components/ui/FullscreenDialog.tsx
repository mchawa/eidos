import * as React from "react";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";

export interface FullscreenDialogProps {
  id?: string;
  open: boolean;
  onClose: () => void;
  title: string;
  headerIcon?: React.ReactNode;
  headerBadge?: React.ReactNode;
  headerActions?: React.ReactNode;
  closeAriaLabel?: string;
  className?: string;
  children?: React.ReactNode;
}

function supportsNativeClosedBy(): boolean {
  return typeof HTMLDialogElement !== "undefined" && "closedBy" in HTMLDialogElement.prototype;
}

function isPointerOutsideDialog(
  e: { clientX: number; clientY: number },
  dlg: HTMLDialogElement
): boolean {
  const r = dlg.getBoundingClientRect();
  return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
}

/**
 * Accessible top-layer modal `<dialog>` with declarative `closedby="any"`, feature-detected
 * light-dismiss pointer fallback, jsdom `open`-attribute fallback, and unified header chrome.
 */
export function FullscreenDialog({
  id,
  open,
  onClose,
  title,
  headerIcon,
  headerBadge,
  headerActions,
  closeAriaLabel = "Exit full screen",
  className,
  children,
}: FullscreenDialogProps) {
  const dialogRef = React.useRef<HTMLDialogElement>(null);
  const pressedOutsideRef = React.useRef<boolean>(false);
  const headingId = React.useId();

  React.useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open) {
      if (typeof dialog.showModal === "function") {
        if (!dialog.open) dialog.showModal();
      } else {
        dialog.setAttribute("open", "");
      }
    } else if (dialog.open || dialog.hasAttribute("open")) {
      if (typeof dialog.close === "function") {
        dialog.close();
      } else {
        dialog.removeAttribute("open");
      }
    }
  }, [open]);

  return (
    <dialog
      id={id}
      ref={dialogRef}
      aria-labelledby={headingId}
      {...({ closedby: "any" } as Record<string, string>)}
      onClose={() => {
        if (dialogRef.current) {
          dialogRef.current.returnValue = "";
        }
        onClose();
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape" && typeof dialogRef.current?.showModal !== "function") {
          e.stopPropagation();
          onClose();
        }
      }}
      onPointerDown={(e) => {
        const dlg = dialogRef.current;
        if (!dlg || supportsNativeClosedBy()) return;
        pressedOutsideRef.current = isPointerOutsideDialog(e, dlg);
      }}
      onPointerUp={(e) => {
        const dlg = dialogRef.current;
        if (!dlg || supportsNativeClosedBy() || !pressedOutsideRef.current) return;
        const outside = isPointerOutsideDialog(e, dlg);
        pressedOutsideRef.current = false;
        if (outside) onClose();
      }}
      className={cn(
        "open:flex flex-col w-[96vw] h-[94vh] max-w-none max-h-[94vh] m-auto rounded-2xl bg-card text-foreground border border-border shadow-2xl p-0 overflow-hidden overscroll-contain",
        className
      )}
    >
      {open && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 border-b border-border/80 bg-muted/30 shrink-0">
            <div className="flex items-center gap-2.5 min-w-0">
              {headerIcon}
              <h2 id={headingId} className="text-sm font-semibold truncate">
                {title}
              </h2>
              {headerBadge}
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {headerActions}
              <button
                type="button"
                onClick={onClose}
                aria-label={closeAriaLabel}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-muted hover:bg-muted/80 text-xs font-medium text-foreground cursor-pointer transition-colors shrink-0"
              >
                <X className="h-4 w-4" aria-hidden="true" />
                <span>Close</span>
              </button>
            </div>
          </div>
          {children}
        </>
      )}
    </dialog>
  );
}
