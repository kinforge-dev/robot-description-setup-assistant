import { useEffect, useRef, type ReactNode } from "react";

/** A small dialog in the page: focus goes in, Escape closes, focus comes back. */
export function Dialog({ title, onClose, children, actions }: { title: string; onClose: () => void; children: ReactNode; actions: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    ref.current?.querySelector<HTMLElement>("input, select, button.primary, button")?.focus();
    return () => before?.focus();
  }, []);
  return (
    <div className="designer-dialog-backdrop">
      <div
        ref={ref}
        className="designer-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.stopPropagation();
            onClose();
          }
        }}
      >
        <h3>{title}</h3>
        {children}
        <div className="button-row">{actions}</div>
      </div>
    </div>
  );
}
