import { ArrowLeft } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";

interface ModalProps {
  onClose: () => void;
  title: string;
  actions?: ReactNode;
  children: ReactNode;
}

/** A page on top of the current one, which keeps its place meanwhile. */
export function Modal({ onClose, title, actions, children }: ModalProps) {
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    closeRef.current?.focus();
    document.body.classList.add("modal-open");
    return () => {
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
    <div className="modal" role="dialog" aria-modal="true" aria-label={title}>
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
