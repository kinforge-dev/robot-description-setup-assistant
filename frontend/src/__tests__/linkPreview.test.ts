import { describe, expect, it } from "vitest";
import page from "../../index.html?raw";

const meta = (attribute: string, key: string) =>
  new DOMParser()
    .parseFromString(page, "text/html")
    .querySelector(`meta[${attribute}="${key}"]`)
    ?.getAttribute("content");

describe("a link to the website (#220)", () => {
  it("has a description and a preview", () => {
    expect(meta("name", "description")).toMatch(/URDF/);
    expect(meta("property", "og:title")).toBe("Robot Description Setup Assistant");
    expect(meta("name", "twitter:card")).toBe("summary_large_image");
    const image = meta("property", "og:image")!;
    expect(image).toMatch(/^https:\/\/kinforge-dev\.github\.io\/robot-description-setup-assistant\//);
    const name = image.split("/").pop();
    // The website serves the files of public/.
    expect(Object.keys(import.meta.glob("../../public/*.png"))).toContain(`../../public/${name}`);
  });
});
