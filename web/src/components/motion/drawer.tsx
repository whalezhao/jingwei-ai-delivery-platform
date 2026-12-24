"use client";
// beui.dev/components/motion/drawer

import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useTranslation } from "react-i18next";
import { useEffect, useRef, type ReactNode } from "react";
import { EASE_OUT, SPRING_PANEL } from "@/lib/ease";
import { useFocusTrap } from "@/lib/hooks/use-focus-trap";
import { PresenceGate } from "@/lib/presence-gate";
import { cn } from "@/lib/utils";
import { confirmDiscard } from "../../lib/dirty";
import { lockBodyScroll } from "@/lib/scrollLock";

export interface DrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  side?: "left" | "right";
  children: ReactNode;
  /** Class for the panel surface. */
  className?: string;
  /** Class for the backdrop. */
  backdropClassName?: string;
  ariaLabel?: string;
  /** Close when the backdrop is clicked or Escape is pressed. Default true. */
  dismissable?: boolean;
  /** 关闭前若为 true，先确认是否放弃未保存的修改。 */
  dirty?: boolean;
}

export function Drawer({
  open,
  onOpenChange,
  side = "right",
  children,
  className,
  backdropClassName,
  ariaLabel,
  dismissable = true,
  dirty = false,
}: DrawerProps) {
  const { t } = useTranslation();
  const reduce = useReducedMotion();
  const panelRef = useRef<HTMLDivElement>(null);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const openRef = useRef(open);
  openRef.current = open;
  const requestClose = () => {
    if (!dismissable) return;
    if (dirtyRef.current) {
      void confirmDiscard().then((ok) => {
        if (ok && openRef.current) onOpenChange(false);
      });
      return;
    }
    onOpenChange(false);
  };

  // Focus moves into the panel on open, Tab stays inside it, and focus returns
  // to the opener on close.
  useFocusTrap(open, panelRef, {
    onEscape: dismissable ? requestClose : undefined,
  });

  useEffect(() => {
    if (!open) return;
    return lockBodyScroll();
  }, [open]);

  const offscreen = side === "right" ? "100%" : "-100%";

  // Two fixed siblings, no wrapper: the backdrop spans the viewport edges but
  // paints the scrim, and the panel is inset off one side and paints its own
  // surface, so neither is a transparent edge-spanning layer. Both hang off
  // `PresenceGate`, so interaction releases in the same commit that starts the
  // exit rather than when it ends.
  return (
    <AnimatePresence>
      {open ? (
        <PresenceGate key="backdrop">
          {({ gate }) => (
            <motion.button
              type="button"
              aria-label={t("common.close")}
              // Outside the panel, so the focus trap never lands on it; it is
              // a pointer target only.
              tabIndex={-1}
              onClick={requestClose}
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.25, ease: EASE_OUT }}
              {...gate}
              className={cn(
                "fixed inset-0 z-[var(--z-drawer)] h-full w-full cursor-default bg-black/40 backdrop-blur-sm",
                backdropClassName,
              )}
            />
          )}
        </PresenceGate>
      ) : null}
      {open ? (
        <PresenceGate key="panel">
          {({ gate }) => (
            <motion.div
              ref={panelRef}
              tabIndex={-1}
              role="dialog"
              aria-modal="true"
              aria-label={ariaLabel}
              initial={reduce ? { opacity: 0 } : { x: offscreen }}
              animate={reduce ? { opacity: 1 } : { x: 0 }}
              exit={reduce ? { opacity: 0 } : { x: offscreen }}
              transition={
                reduce ? { duration: 0.2, ease: EASE_OUT } : SPRING_PANEL
              }
              {...gate}
              className={cn(
                "fixed inset-y-0 z-[var(--z-drawer)] flex w-80 max-w-[85vw] flex-col bg-background shadow-2xl outline-none",
                side === "right"
                  ? "right-0 border-l border-border"
                  : "left-0 border-r border-border",
                className,
              )}
            >
              {children}
            </motion.div>
          )}
        </PresenceGate>
      ) : null}
    </AnimatePresence>
  );
}
