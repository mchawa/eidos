import * as React from "react";
import { BookOpen, ExternalLink } from "lucide-react";
import { AsciiDocRenderer } from "@/components/ui/AsciiDocRenderer";
import { hasSpecBodyOrChunk } from "@/lib/specChunks";
import { requestSpecNavigation } from "@/lib/specNav";
import { cn } from "@/lib/utils";

export interface OpenInReaderButtonProps {
  specId: string;
  onBeforeNavigate?: () => void;
  label?: string;
  compact?: boolean;
  className?: string;
}

/**
 * Shared drawer button escalating an inspected entity directly into `CatalogView`'s full-screen
 * `SpecReader` (`mode: "reader"`).
 */
export function OpenInReaderButton({
  specId,
  onBeforeNavigate,
  label = "Open in Full Reader",
  compact = false,
  className,
}: OpenInReaderButtonProps) {
  return (
    <button
      type="button"
      onClick={() => {
        onBeforeNavigate?.();
        requestSpecNavigation(specId, { mode: "reader" });
      }}
      className={cn(
        compact
          ? "inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-primary/10 hover:bg-primary/20 text-primary border border-primary/20 cursor-pointer transition-colors"
          : "inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-border text-xs font-medium text-muted-foreground hover:text-foreground hover:bg-muted/50 cursor-pointer transition-colors",
        className
      )}
    >
      <ExternalLink className={compact ? "h-3 w-3" : "h-3.5 w-3.5"} aria-hidden="true" />
      <span>{label}</span>
    </button>
  );
}

export interface DrawerSpecDocumentSectionProps {
  specId?: string | null;
  sourcePath?: string;
  content?: string | null;
  title?: string;
  heading?: string;
  iconClassName?: string;
  headerAction?: React.ReactNode;
  className?: string;
}

/**
 * Shared drawer specification body renderer enforcing `measure="full"` and `hideLeadingTitle={true}`
 * so entity drawers never render duplicate leading `<h1>` document titles beneath the Sheet header.
 */
export function DrawerSpecDocumentSection({
  specId,
  sourcePath,
  content,
  title,
  heading = "Full Specification",
  iconClassName = "text-primary",
  headerAction,
  className,
}: DrawerSpecDocumentSectionProps) {
  if (!specId || !hasSpecBodyOrChunk(specId, content || undefined)) {
    return null;
  }

  return (
    <div className={cn("space-y-2 pt-1", className)}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-[11px] font-bold text-muted-foreground uppercase tracking-wider flex items-center gap-1.5">
          <BookOpen className={cn("h-3.5 w-3.5", iconClassName)} aria-hidden="true" />
          <span>{heading}</span>
        </h4>
        {headerAction}
      </div>
      <AsciiDocRenderer
        specId={specId}
        sourcePath={sourcePath}
        content={content || ""}
        title={title}
        measure="full"
        hideLeadingTitle={true}
      />
    </div>
  );
}
