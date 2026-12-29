import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Modal } from "../Modal";

describe("Modal", () => {
  it("renders a title and children", () => {
    render(<Modal onClose={vi.fn()} title="UR3"><p>body</p></Modal>);
    expect(screen.getByText("UR3")).toBeInTheDocument();
    expect(screen.getByText("body")).toBeInTheDocument();
  });

  it("closes via the close button", () => {
    const onClose = vi.fn();
    render(<Modal onClose={onClose} title="UR3"><p>body</p></Modal>);
    fireEvent.click(screen.getByRole("button", { name: /close viewer/i }));
    expect(onClose).toHaveBeenCalled();
  });

  it("returns the focus to where it was", () => {
    render(<button type="button">card</button>);
    const card = screen.getByRole("button", { name: "card" });
    card.focus();
    const { unmount } = render(<Modal onClose={vi.fn()} title="UR3"><p>body</p></Modal>);
    expect(screen.getByRole("button", { name: /close viewer/i })).toHaveFocus();
    unmount();
    expect(card).toHaveFocus();
  });

  it("closes on Escape", () => {
    const onClose = vi.fn();
    render(<Modal onClose={onClose} title="UR3"><p>body</p></Modal>);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });

  it("keeps the page behind out of reach while it is open", () => {
    const { container: page } = render(<button type="button">Builder</button>);
    const { unmount } = render(<Modal onClose={vi.fn()} title="UR3"><p>body</p></Modal>, {
      container: document.body.appendChild(document.createElement("div")),
    });
    expect(page).toHaveAttribute("inert");
    unmount();
    expect(page).not.toHaveAttribute("inert");
  });
});
