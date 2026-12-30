import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CustomPartForm } from "../CustomPartForm";

/** A file with this text, which jsdom can read as text and as bytes. */
function file(name: string, text: string): File {
  const made = new File([text], name);
  Object.assign(made, {
    text: async () => text,
    arrayBuffer: async () => new TextEncoder().encode(text).buffer,
  });
  return made;
}

describe("the form of your own gripper", () => {
  it("says plainly that a file is no mesh, and offers nothing to add (#186)", async () => {
    render(<CustomPartForm type="end_effector" onAdd={vi.fn()} onCancel={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/mesh file/i), {
      target: { files: [file("bad.stl", "hello, this is no mesh")] },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "bad.stl is not an STL file that can be read",
    );
    expect(screen.getByLabelText(/mesh file/i).closest(".drop-zone")).toHaveClass("invalid");
    expect(screen.getByLabelText(/mesh file/i)).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("button", { name: /add gripper/i })).toBeDisabled();
    expect(screen.getByLabelText("Name")).toBeDisabled();
  });

  it("takes an ASCII STL", async () => {
    const stl = "solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid t\n";
    render(<CustomPartForm type="end_effector" onAdd={vi.fn()} onCancel={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/mesh file/i), { target: { files: [file("ok.stl", stl)] } });
    await waitFor(() => expect(screen.getByRole("button", { name: /add gripper/i })).toBeEnabled());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toBeEnabled();
  });
});
