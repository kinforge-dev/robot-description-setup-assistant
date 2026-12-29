import { ArrowLeft } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";

interface ModalProps {
  onClose: () => void;
  title: string;
  actions?: ReactNode;
  children: ReactNode;
}

/** The elements beside the dialog and beside each of its ancestors that are not inert yet. */
function outside(dialog: HTMLElement | null): HTMLElement[] {
  const found: HTMLElement[] = [];
  for (let node = dialog; node && node !== document.body; node = node.parentElement) {
    for (const sibling of node.parentElement?.children ?? []) {
      if (sibling !== node && sibling instanceof HTMLElement && !sibling.hasAttribute("inert")) {
        found.push(sibling);
      }
    }
  }
  return found;
}

/** A page on top of the current one, which keeps its place meanwhile. */
export function Modal({ onClose, title, actions, children }: ModalProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    // The page behind can neither be reached with Tab nor clicked, as aria-modal promises.
    const hidden = outside(dialogRef.current);
    for (const element of hidden) element.setAttribute("inert", "");
    closeRef.current?.focus();
    document.body.classList.add("modal-open");
    return () => {
      for (const element of hidden) element.removeAttribute("inert");
      document.body.classList.remove("modal-open");
      before?.focus();
    };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div ref={dialogRef} className="modal" role="dialog" aria-modal="true" aria-label={title}>
      <header className="modal-bar">
        <button
          ref={closeRef}
          type="button"
          className="button"
          onClick={onClose}
          aria-label="Close viewer"
        >
          <ArrowLeft aria-hidden /> Catalog
        </button>
        <h2>{title}</h2>
        {actions}
      </header>
      {children}
    </div>
  );
}
