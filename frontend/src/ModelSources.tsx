import { useEffect, useState } from "react";
import { fetchSource, type PackageSource } from "./api";
import { CUSTOM_PACKAGE } from "./custom";
import { meshesOf } from "./urdfFiles";

const MOVING = new Set(["revolute", "continuous", "prismatic"]);

/** Whether a link that a joint moves has no mass: a simulator cannot move it then. */
export function lacksInertia(urdf: string): boolean {
  const robot = new DOMParser().parseFromString(urdf, "application/xml");
  const moved = new Set(
    [...robot.querySelectorAll("robot > joint")]
      .filter((joint) => MOVING.has(joint.getAttribute("type") ?? ""))
      .map((joint) => joint.querySelector("child")?.getAttribute("link")),
  );
  return [...robot.querySelectorAll("robot > link")].some(
    (link) =>
      moved.has(link.getAttribute("name")) &&
      !(Number(link.querySelector("inertial > mass")?.getAttribute("value")) > 0),
  );
}

/** The repository at that commit, where one can look at it. */
function sourceUrl({ repository, commit }: PackageSource): string {
  const plain = repository.replace(/\.git$/, "");
  return commit && plain.startsWith("https://github.com/") ? `${plain}/tree/${commit}` : plain;
}

/** Where the files of the model come from, their licenses, and whether it has masses. */
export function ModelSources({
  urdf,
  fetchImpl = fetch,
}: {
  urdf: string;
  fetchImpl?: typeof fetch;
}) {
  const packages = [...new Set(meshesOf(urdf).map((mesh) => mesh.split("/")[0]))]
    .filter((name) => name !== CUSTOM_PACKAGE)
    .sort();
  const key = packages.join(" ");
  const [sources, setSources] = useState<PackageSource[]>([]);
  useEffect(() => {
    let current = true;
    setSources([]);
    void Promise.all(
      key
        .split(" ")
        .filter(Boolean)
        .map((name) => fetchSource(name, fetchImpl).catch(() => null)),
    ).then((found) => current && setSources(found.filter((s) => s !== null)));
    return () => {
      current = false;
    };
  }, [key, fetchImpl]);
  const noMass = lacksInertia(urdf);
  if (!sources.length && !noMass) return null;
  return (
    <div className="model-sources">
      {sources.map((source) => (
        <p key={source.package}>
          Source:{" "}
          {source.repository ? (
            <a href={sourceUrl(source)} target="_blank" rel="noreferrer">
              {source.package}
              {source.commit && ` @ ${source.commit.slice(0, 7)}`}
            </a>
          ) : (
            source.package
          )}
          {source.license && ` · ${source.license}`}
        </p>
      ))}
      {noMass && (
        <p
          className="badge"
          title="Moving links without mass: a simulator such as Gazebo needs inertial data"
        >
          No inertial data
        </p>
      )}
    </div>
  );
}
