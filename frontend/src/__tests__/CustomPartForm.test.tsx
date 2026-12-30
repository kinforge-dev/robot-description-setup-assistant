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

// A box of 10 × 20 × 30 mm that stands on z = 0, off to the side: its corners are all that
// the form looks at. Its bottom is the side nearest the origin.
const BOX = [
  "solid box",
  "facet normal 0 0 1",
  "outer loop",
  "vertex 2 3 0",
  "vertex 12 23 30",
  "vertex 2 23 0",
  "endloop",
  "endfacet",
  "endsolid box",
  "",
].join("\n");

const triple = (legend: RegExp) =>
  Array.from(
    screen.getByRole("group", { name: legend }).querySelectorAll("input"),
    (input) => (input as HTMLInputElement).value,
  );

describe("the snap and the result (#205)", () => {
  it("centres the gripper on the flange, puts the tool point on top, and adds it", async () => {
    const onAdd = vi.fn();
    render(<CustomPartForm type="end_effector" onAdd={onAdd} onCancel={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/mesh file/i), {
      target: { files: [file("box.stl", BOX)] },
    });
    await waitFor(() => expect(screen.getByRole("button", { name: /add gripper/i })).toBeEnabled());
    expect(screen.getByLabelText("Name")).toHaveValue("box");
    expect(await screen.findByText(/Size: 10 × 20 × 30 mm/)).toBeInTheDocument();
    await waitFor(() => expect(triple(/mesh offset/i)).toEqual(["-7", "-13", "0"]));
    await waitFor(() => expect(triple(/tool point/i)).toEqual(["0", "0", "30"]));

    fireEvent.change(screen.getByLabelText(/mass/i), { target: { value: "1.5" } });
    fireEvent.click(screen.getByRole("button", { name: /add gripper/i }));
    expect(onAdd).toHaveBeenCalledTimes(1);
    const part = onAdd.mock.calls[0][0];
    expect(part).toMatchObject({ type: "end_effector", name: "box", mesh: "box.stl", scale: 0.001 });
    expect(part.mass).toBe(1.5);
    expect(part.meshXyz).toEqual([-0.007, -0.013, 0]);
    expect(part.mountXyz).toEqual([0, 0, 0.03]);
    expect(part.size.map((s: number) => Math.round(s * 1000))).toEqual([10, 20, 30]);
  });

  it("stands a base on the floor, and a new unit moves the frame with it", async () => {
    render(<CustomPartForm type="base" onAdd={vi.fn()} onCancel={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/mesh file/i), {
      target: { files: [file("box.stl", BOX)] },
    });
    await waitFor(() => expect(screen.getByRole("button", { name: /add base/i })).toBeEnabled());
    await waitFor(() => expect(triple(/where the arm goes/i)).toEqual(["0", "0", "30"]));
    fireEvent.change(screen.getByLabelText(/unit of the file/i), { target: { value: "0.01" } });
    await waitFor(() => expect(triple(/where the arm goes/i)).toEqual(["0", "0", "300"]));
  });

  it("can be left without adding anything", () => {
    const onCancel = vi.fn();
    render(<CustomPartForm type="end_effector" onAdd={vi.fn()} onCancel={onCancel} />);
    fireEvent.click(screen.getByRole("button", { name: /cancel/i }));
    expect(onCancel).toHaveBeenCalled();
  });
});

describe("the form of your own arm", () => {
  it("says so when the URDF file cannot be read (#206)", async () => {
    render(<CustomPartForm type="arm" onAdd={vi.fn()} onCancel={vi.fn()} />);
    const broken = new File([""], "robot.urdf");
    Object.assign(broken, { text: () => Promise.reject(new Error("the disk is gone")) });
    fireEvent.change(screen.getByLabelText("URDF and mesh files"), { target: { files: [broken] } });
    expect(await screen.findByRole("alert")).toHaveTextContent(/cannot be read.*the disk is gone/);
  });
});
