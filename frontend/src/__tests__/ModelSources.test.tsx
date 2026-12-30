import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { lacksInertia, ModelSources } from "../ModelSources";

const urdf = (inertial: string) => `<robot name="r">
  <link name="world"/>
  <link name="base"><visual><geometry><mesh filename="package://fanuc_description/meshes/a.stl"/></geometry></visual></link>
  <joint name="j1" type="revolute"><parent link="base"/><child link="arm"/></joint>
  <link name="arm">${inertial}<visual><geometry><mesh filename="package://rdsa_custom/x/b.stl"/></geometry></visual></link>
</robot>`;
const MASS = '<inertial><mass value="2"/></inertial>';

describe("where the model comes from (#221)", () => {
  it("names each package with its commit and license, and links its source", async () => {
    const fetchImpl = vi.fn(async () =>
      Response.json({
        package: "fanuc_description",
        license: "Apache-2.0",
        repository: "https://github.com/FANUC-CORPORATION/fanuc_description.git",
        commit: "abc1234def",
      }),
    ) as unknown as typeof fetch;
    render(<ModelSources urdf={urdf(MASS)} fetchImpl={fetchImpl} />);
    const link = await screen.findByRole("link", { name: /fanuc_description @ abc1234/ });
    expect(link).toHaveAttribute(
      "href",
      "https://github.com/FANUC-CORPORATION/fanuc_description/tree/abc1234def",
    );
    expect(screen.getByText(/Apache-2\.0/)).toBeInTheDocument();
    expect(fetchImpl).toHaveBeenCalledTimes(1); // not for the user's own part
    expect(screen.queryByText(/no inertial data/i)).toBeNull();
  });

  it("says when moving links have no mass", () => {
    expect(lacksInertia(urdf(""))).toBe(true);
    expect(lacksInertia(urdf(MASS))).toBe(false);
    const fetchImpl = vi.fn(async () => new Response("", { status: 404 })) as unknown as typeof fetch;
    render(<ModelSources urdf={urdf("")} fetchImpl={fetchImpl} />);
    expect(screen.getByText(/no inertial data/i)).toBeInTheDocument();
  });
});
