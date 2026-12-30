import { fireEvent, render, screen } from "@testing-library/react";
import * as THREE from "three";
import { describe, expect, it, vi } from "vitest";
import { Compare } from "../Compare";
import afterText from "../compareExample/after.urdf?raw";
import beforeText from "../compareExample/before.urdf?raw";

vi.mock("../site", async (orig) => ({ ...(await orig<typeof import("../site")>()), HOSTED: true }));
vi.mock("../stage", () => ({
  createStage: () => ({ scene: new THREE.Scene(), redraw() {}, fit() {}, showGrid() {}, dispose() {} }),
}));

describe("the comparison view on the website", () => {
  it("never calls a service, and asks for the comparison file instead", async () => {
    window.matchMedia = (() => ({ matches: false, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
    const fetchMock = vi.spyOn(window, "fetch");
    render(<Compare onClose={() => {}} />);
    expect(screen.getByText(/The website has no service/)).toBeInTheDocument();
    const [b, a] = document.querySelectorAll<HTMLInputElement>('input[accept=".urdf,.xml,text/xml"]');
    fireEvent.change(b, { target: { files: [new File([beforeText], "a.urdf")] } });
    fireEvent.change(a, { target: { files: [new File([afterText], "b.urdf")] } });
    expect(await screen.findByText(/open a comparison file that python3 -m rdsa.changes wrote/)).toBeInTheDocument();
    expect(screen.getByText("Open a comparison file to list the changes.")).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
