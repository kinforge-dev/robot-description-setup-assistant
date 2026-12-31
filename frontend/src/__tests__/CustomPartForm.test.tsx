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

/** Once the mesh is read, says what unit its numbers are in. */
async function chooseUnit(unit: string) {
  await waitFor(() => expect(screen.getByLabelText(/unit of the file/i)).toBeEnabled());
  fireEvent.change(screen.getByLabelText(/unit of the file/i), { target: { value: unit } });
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
    await chooseUnit("mm");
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
    await chooseUnit("mm");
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
    await chooseUnit("mm");
    await waitFor(() => expect(screen.getByRole("button", { name: /add base/i })).toBeEnabled());
    await waitFor(() => expect(triple(/where the arm goes/i)).toEqual(["0", "0", "30"]));
    fireEvent.change(screen.getByLabelText(/unit of the file/i), { target: { value: "cm" } });
    await waitFor(() => expect(triple(/where the arm goes/i)).toEqual(["0", "0", "300"]));
  });

  it("can be left without adding anything", () => {
    const onCancel = vi.fn();
    render(<CustomPartForm type="end_effector" onAdd={vi.fn()} onCancel={onCancel} />);
    fireEvent.click(screen.getByRole("button", { name: /cancel/i }));
    expect(onCancel).toHaveBeenCalled();
  });
});

const dae = (unit: string) =>
  '<?xml version="1.0"?><COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">' +
  `<asset>${unit}<up_axis>Z_UP</up_axis></asset>` +
  '<library_images><image id="i"><init_from>skin.png</init_from></image></library_images>' +
  '<library_geometries><geometry id="g"><mesh><source id="p">' +
  '<float_array id="pa" count="9">0 0 0 10 0 0 0 20 30</float_array>' +
  '<technique_common><accessor source="#pa" count="3" stride="3"><param name="X" type="float"/>' +
  '<param name="Y" type="float"/><param name="Z" type="float"/></accessor></technique_common></source>' +
  '<vertices id="v"><input semantic="POSITION" source="#p"/></vertices>' +
  '<triangles count="1"><input semantic="VERTEX" source="#v" offset="0"/><p>0 1 2</p></triangles>' +
  "</mesh></geometry></library_geometries>" +
  '<library_visual_scenes><visual_scene id="s"><node id="n"><instance_geometry url="#g"/></node>' +
  '</visual_scene></library_visual_scenes><scene><instance_visual_scene url="#s"/></scene></COLLADA>';

describe("the unit of a mesh is never assumed (#293)", () => {
  it("waits for the unit of an STL file before it shows a size or adds the part", async () => {
    render(<CustomPartForm type="end_effector" onAdd={vi.fn()} onCancel={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/mesh file/i), { target: { files: [file("box.stl", BOX)] } });
    expect(await screen.findByText(/choose the unit of the file to see its size/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/unit of the file/i)).toHaveValue("");
    expect(screen.getByRole("button", { name: /add gripper/i })).toBeDisabled();
    await chooseUnit("in");
    expect(await screen.findByText(/Size: 254 × 508 × 762 mm/)).toBeInTheDocument();
  });

  it("uses a COLLADA file's own unit once, and names a texture that is missing", async () => {
    const onAdd = vi.fn();
    render(<CustomPartForm type="end_effector" onAdd={onAdd} onCancel={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/mesh file/i), {
      target: { files: [file("part.dae", dae('<unit meter="0.001"/>'))] },
    });
    expect(await screen.findByText(/Size: 10 × 20 × 30 mm/)).toBeInTheDocument();
    expect(screen.getByLabelText(/unit of the file/i)).toBeDisabled();
    expect(screen.getByLabelText(/unit of the file/i)).toHaveDisplayValue(/1 unit = 0.001 m/);
    expect(screen.getByRole("list", { name: /about this mesh/i })).toHaveTextContent(
      "The texture skin.png that this file names is missing",
    );
    fireEvent.click(screen.getByRole("button", { name: /add gripper/i }));
    expect(onAdd.mock.calls[0][0]).toMatchObject({ mesh: "part.dae", scale: 1 });
  });

  it("asks the unit of a COLLADA file without <unit> and writes it as the URDF scale", async () => {
    const onAdd = vi.fn();
    render(<CustomPartForm type="end_effector" onAdd={onAdd} onCancel={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/mesh file/i), { target: { files: [file("part.dae", dae(""))] } });
    await chooseUnit("cm");
    // 10 × 20 × 30 cm, in whichever order the snap turns it.
    const size = await screen.findByText(/^Size: /);
    expect(size.textContent!.match(/\d+/g)!.map(Number).sort((a, b) => a - b)).toEqual([100, 200, 300]);
    fireEvent.click(screen.getByRole("button", { name: /add gripper/i }));
    expect(onAdd.mock.calls[0][0]).toMatchObject({ scale: 0.01 });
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
