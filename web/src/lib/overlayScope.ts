import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
} from "react";
import { useHoverGesture } from "./hooks/use-hover-gesture";

/**
 * A portaled child overlay (combobox / multi-select list) is rendered under the
 * parent overlay in the React tree, but its DOM lives on document.body. The
 * parent registers the child element so outside-pointer checks and hover-close
 * treat the portaled list as part of the parent panel.
 */
export interface OverlayParent {
  registerChild: (el: HTMLElement) => () => void;
  childPointerEnter: () => void;
  childPointerLeave: (event: ReactPointerEvent) => void;
}

export const OverlayParentContext = createContext<OverlayParent | null>(null);

/**
 * Hook for a portaled overlay surface: registers its DOM node with the nearest
 * parent overlay (if any) and returns pointer handlers that keep the parent
 * open while the pointer is inside the child surface.
 */
export function useNestedOverlay(ref: RefObject<HTMLElement | null>, enabled: boolean) {
  const parent = useContext(OverlayParentContext);
  const hover = useHoverGesture();

  useEffect(() => {
    const el = ref.current;
    if (!parent || !enabled || !el) return;
    return parent.registerChild(el);
  }, [parent, enabled, ref]);

  return useMemo(() => {
    if (!parent) return {};
    return {
      onPointerEnter: (event: ReactPointerEvent) => {
        if (hover.enter(event)) parent.childPointerEnter();
      },
      onPointerLeave: (event: ReactPointerEvent) => {
        if (hover.leave(event)) parent.childPointerLeave(event);
      },
    };
  }, [parent, hover]);
}
