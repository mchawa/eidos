import * as React from "react";

export interface SvgDimensions {
  width: number;
  height: number;
}

/**
 * Extract natural SVG width/height from `viewBox` or `getBBox()` (guarded in try/catch so
 * hidden, detached, or jsdom SVG nodes never throw).
 */
export function getSvgNaturalDimensions(
  svgEl: SVGSVGElement | null | undefined,
  fallback?: SvgDimensions
): SvgDimensions {
  if (!svgEl) return { width: 0, height: 0 };

  let width = 0;
  let height = 0;

  const viewBoxAttr = svgEl.getAttribute("viewBox");
  if (viewBoxAttr) {
    const parts = viewBoxAttr
      .trim()
      .split(/[\s,]+/)
      .map(Number);
    if (
      parts.length >= 4 &&
      Number.isFinite(parts[2]) &&
      Number.isFinite(parts[3]) &&
      parts[2] > 0 &&
      parts[3] > 0
    ) {
      width = parts[2];
      height = parts[3];
    }
  }

  if ((!width || !height) && svgEl.viewBox?.baseVal) {
    const bv = svgEl.viewBox.baseVal;
    if (Number.isFinite(bv.width) && Number.isFinite(bv.height) && bv.width > 0 && bv.height > 0) {
      width = bv.width;
      height = bv.height;
    }
  }

  if (!width || !height) {
    if (typeof svgEl.getBBox === "function") {
      try {
        const bbox = svgEl.getBBox();
        if (
          bbox &&
          Number.isFinite(bbox.width) &&
          Number.isFinite(bbox.height) &&
          bbox.width > 0 &&
          bbox.height > 0
        ) {
          width = bbox.width;
          height = bbox.height;
        }
      } catch {
        // Ignore getBBox exceptions on hidden/jsdom SVG elements
      }
    }
  }

  if (!width || !height) {
    if (svgEl.clientWidth > 0 && svgEl.clientHeight > 0) {
      width = svgEl.clientWidth;
      height = svgEl.clientHeight;
    } else if (fallback) {
      width = fallback.width;
      height = fallback.height;
    }
  }

  return { width, height };
}

/**
 * Normalize an SVG element (and optional wrapper container) to 1:1 natural pixel dimensions
 * so CSS `scale(zoom)` maps 1 SVG coordinate unit to `zoom` physical pixels.
 */
export function applySvgNaturalSizing(
  svgEl: SVGSVGElement,
  wrapperEl?: HTMLElement | null,
  options?: { setMinDimensions?: boolean; fallback?: SvgDimensions }
): SvgDimensions {
  const { width, height } = getSvgNaturalDimensions(svgEl, options?.fallback);
  if (width <= 0 || height <= 0) {
    return { width: 0, height: 0 };
  }

  svgEl.removeAttribute("width");
  svgEl.removeAttribute("height");
  svgEl.style.width = `${width}px`;
  svgEl.style.height = `${height}px`;
  svgEl.style.maxWidth = "none";
  svgEl.style.maxHeight = "none";
  if (options?.setMinDimensions) {
    svgEl.style.minWidth = `${width}px`;
    svgEl.style.minHeight = `${height}px`;
  }

  if (wrapperEl) {
    wrapperEl.style.width = `${width}px`;
    wrapperEl.style.height = `${height}px`;
  }

  return { width, height };
}

export interface UseDiagramPanZoomOptions {
  padding?: number;
  minZoom?: number;
  maxZoom?: number;
  autoFitMinZoom?: number;
  autoFitMaxZoom?: number;
  emptySvgZoom?: number;
  wheelStep?: number;
  wheelZoom?: "always" | "modifier";
  moveThresholdPx?: number;
  observeResize?: boolean;
  setMinSvgDimensions?: boolean;
  svgFallbackDimensions?: SvgDimensions;
}

export function useDiagramPanZoom({
  padding = 48,
  minZoom = 0.35,
  maxZoom = 3.5,
  autoFitMinZoom = 0.35,
  autoFitMaxZoom = 1.0,
  emptySvgZoom = 1.0,
  wheelStep = 0.12,
  wheelZoom = "always",
  moveThresholdPx = 2,
  observeResize = false,
  setMinSvgDimensions = false,
  svgFallbackDimensions,
}: UseDiagramPanZoomOptions = {}) {
  const containerRef = React.useRef<HTMLDivElement>(null);
  const diagramRef = React.useRef<HTMLDivElement>(null);
  const isDraggingRef = React.useRef<boolean>(false);
  const hasMovedRef = React.useRef<boolean>(false);
  const userInteractedRef = React.useRef<boolean>(false);
  const dragStartRef = React.useRef<{ x: number; y: number; panX: number; panY: number }>({
    x: 0,
    y: 0,
    panX: 0,
    panY: 0,
  });

  const [zoom, setZoom] = React.useState<number>(1.0);
  const [pan, setPan] = React.useState<{ x: number; y: number }>({ x: 0, y: 0 });

  const autoFit = React.useCallback(() => {
    if (!containerRef.current || !diagramRef.current) return;
    const svgEl = diagramRef.current.querySelector("svg");
    if (!svgEl) return;

    const { width: svgWidth, height: svgHeight } = applySvgNaturalSizing(svgEl, diagramRef.current, {
      setMinDimensions: setMinSvgDimensions,
      fallback: svgFallbackDimensions,
    });
    if (svgWidth <= 0 || svgHeight <= 0) {
      setZoom(emptySvgZoom);
      setPan({ x: 0, y: 0 });
      return;
    }

    const containerWidth = containerRef.current.clientWidth - padding;
    const containerHeight = containerRef.current.clientHeight - padding;
    if (containerWidth <= 0 || containerHeight <= 0) {
      setZoom(1.0);
      setPan({ x: 0, y: 0 });
      return;
    }

    const naturalFit = Math.min(containerWidth / svgWidth, containerHeight / svgHeight);
    const clampedZoom = Number(
      Math.max(autoFitMinZoom, Math.min(autoFitMaxZoom, naturalFit)).toFixed(2)
    );
    setZoom(clampedZoom);
    setPan({ x: 0, y: 0 });
  }, [
    padding,
    autoFitMinZoom,
    autoFitMaxZoom,
    emptySvgZoom,
    setMinSvgDimensions,
    svgFallbackDimensions,
  ]);

  const autoFitRef = React.useRef(autoFit);
  autoFitRef.current = autoFit;

  const fitToScreen = React.useCallback(
    (maxFitScale = 2.5) => {
      userInteractedRef.current = false;
      if (!containerRef.current || !diagramRef.current) return;
      const svgEl = diagramRef.current.querySelector("svg");
      if (!svgEl) return;
      const { width: svgWidth, height: svgHeight } = getSvgNaturalDimensions(
        svgEl,
        svgFallbackDimensions
      );
      if (svgWidth <= 0 || svgHeight <= 0) {
        setZoom(emptySvgZoom);
        setPan({ x: 0, y: 0 });
        return;
      }

      const containerWidth = containerRef.current.clientWidth - padding;
      const containerHeight = containerRef.current.clientHeight - padding;
      if (containerWidth <= 0 || containerHeight <= 0) {
        setZoom(1.0);
        setPan({ x: 0, y: 0 });
        return;
      }

      const fitScale = Number(
        Math.min(containerWidth / svgWidth, containerHeight / svgHeight).toFixed(2)
      );
      setZoom(Math.max(minZoom, Math.min(maxFitScale, fitScale)));
      setPan({ x: 0, y: 0 });
    },
    [padding, minZoom, emptySvgZoom, svgFallbackDimensions]
  );

  const resetZoom = React.useCallback((targetZoom = 1.0, markInteracted = true) => {
    userInteractedRef.current = markInteracted;
    setZoom(targetZoom);
    setPan({ x: 0, y: 0 });
  }, []);

  const zoomBy = React.useCallback(
    (delta: number) => {
      userInteractedRef.current = true;
      setZoom((prev) => Math.min(maxZoom, Math.max(minZoom, Number((prev + delta).toFixed(2)))));
    },
    [minZoom, maxZoom]
  );

  React.useEffect(() => {
    if (!observeResize) return;
    const el = containerRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let rafId = 0;
    const observer = new ResizeObserver(() => {
      if (userInteractedRef.current) return;
      if (el.clientWidth <= 0 || el.clientHeight <= 0) return;
      if (rafId) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(() => {
        if (!userInteractedRef.current && el.clientWidth > 0 && el.clientHeight > 0) {
          autoFitRef.current();
        }
      });
    });
    observer.observe(el);
    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      observer.disconnect();
    };
  }, [observeResize]);

  React.useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const onNativeWheel = (e: WheelEvent) => {
      if (wheelZoom === "modifier" && !(e.ctrlKey || e.metaKey)) {
        return;
      }
      e.preventDefault();
      e.stopPropagation();
      userInteractedRef.current = true;
      const delta = e.deltaY < 0 ? wheelStep : -wheelStep;
      setZoom((prev) => Math.min(maxZoom, Math.max(minZoom, Number((prev + delta).toFixed(2)))));
    };
    el.addEventListener("wheel", onNativeWheel, { passive: false });
    return () => el.removeEventListener("wheel", onNativeWheel);
  }, [wheelZoom, wheelStep, minZoom, maxZoom]);

  const handleMouseDown = React.useCallback(
    (e: React.MouseEvent) => {
      if (e.button !== 0) return;
      isDraggingRef.current = true;
      hasMovedRef.current = false;
      dragStartRef.current = {
        x: e.clientX,
        y: e.clientY,
        panX: pan.x,
        panY: pan.y,
      };
    },
    [pan.x, pan.y]
  );

  const handleMouseMove = React.useCallback(
    (e: React.MouseEvent) => {
      if (!isDraggingRef.current) return;
      const dx = e.clientX - dragStartRef.current.x;
      const dy = e.clientY - dragStartRef.current.y;
      if (Math.abs(dx) > moveThresholdPx || Math.abs(dy) > moveThresholdPx) {
        hasMovedRef.current = true;
        userInteractedRef.current = true;
      }
      setPan({
        x: dragStartRef.current.panX + dx,
        y: dragStartRef.current.panY + dy,
      });
    },
    [moveThresholdPx]
  );

  const handleMouseUp = React.useCallback(() => {
    isDraggingRef.current = false;
    if (hasMovedRef.current) {
      window.setTimeout(() => {
        hasMovedRef.current = false;
      }, 0);
    }
  }, []);

  return {
    containerRef,
    diagramRef,
    zoom,
    setZoom,
    pan,
    setPan,
    hasMovedRef,
    userInteractedRef,
    autoFit,
    autoFitRef,
    fitToScreen,
    resetZoom,
    zoomBy,
    stageHandlers: {
      onMouseDown: handleMouseDown,
      onMouseMove: handleMouseMove,
      onMouseUp: handleMouseUp,
      onMouseLeave: handleMouseUp,
    },
  };
}
