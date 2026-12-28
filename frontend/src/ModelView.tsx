import { Download } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { fetchUrdf, packageUrl, type PartIds, type UrdfResponse } from "./api";
import { connectJointStates } from "./jointSocket";
import { Viewer3D } from "./Viewer3D";
import { LoadingModel, ViewerFrame } from "./ViewerFrame";

interface ModelViewProps {
  ids: PartIds;
  children?: ReactNode; // shown at the top of the panel
}

/** A robot or an assembly in 3D, with its joints and the package to download. */
export function ModelView({ ids, children }: ModelViewProps) {
  const { arm, end_effector, base } = ids;
  // The last model stays until the next one is here.
  const [model, setModel] = useState<(UrdfResponse & { arm?: string }) | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [live, setLive] = useState(false);
  const [liveJoints, setLiveJoints] = useState<Record<string, number> | null>(null);

  useEffect(() => {
    let current = true;
    fetchUrdf({ arm, end_effector, base })
      .then((answer) => {
        if (!current) return;
        if (answer.urdf_xml) setModel({ ...answer, arm });
        setError(answer.urdf_xml ? null : (answer.error ?? "no model"));
      })
      .catch((e) => current && setError(String(e)));
    return () => {
      current = false;
    };
  }, [arm, end_effector, base]);

  useEffect(() => {
    if (!live) return;
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const close = connectJointStates(
      `${proto}://${window.location.host}/ws/joint_states`,
      setLiveJoints,
    );
    return () => {
      close();
      setLiveJoints(null);
    };
  }, [live]);

  const panel = (
    <section className="detail-panel" aria-label="Details">
      {children}
      <a className="button primary" href={packageUrl(ids)}>
        <Download aria-hidden /> Download ROS 2 package
      </a>
      <label className="switch">
        <input
          type="checkbox"
          checked={live}
          onChange={(e) => setLive(e.target.checked)}
        />
        Live (ROS)
      </label>
    </section>
  );

  if (error || !model) {
    return (
      <ViewerFrame
        stage={
          error ? (
            <div className="viewer-message" role="alert">
              <p>Could not load the 3D model.</p>
              <p>{error}</p>
            </div>
          ) : (
            <LoadingModel />
          )
        }
        panel={panel}
      />
    );
  }
  return (
    <Viewer3D
      urdfXml={model.urdf_xml}
      meshBase={model.mesh_base}
      poseKey={model.arm}
      liveJoints={live ? liveJoints : null}
    >
      {panel}
    </Viewer3D>
  );
}
