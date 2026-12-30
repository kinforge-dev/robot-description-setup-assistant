import { Copy, Download, FileCode, FolderDown } from "lucide-react";
import {
  useEffect,
  useRef,
  useState,
  type MouseEvent,
  type MutableRefObject,
  type ReactNode,
} from "react";
import {
  changedHere,
  downloadPackage,
  downloadTurnedPackage,
  fetchUrdf,
  ModelChanged,
  packageUrl,
  type PartIds,
  type PartOffsets,
  type PartTurns,
  type UrdfResponse,
  reason,
  saveFile,
} from "./api";
import { ModelSources } from "./ModelSources";
import { urdfWithMeshes } from "./urdfFiles";
import { zipFiles } from "./zip";
import { composeModel, downloadCustomPackage, joinsHere } from "./customAssembly";
import {
  catalogFrames,
  ID_ORDER,
  isMoved,
  type AssemblyParts,
  type Offsets,
  type Turns,
} from "./parts";
import { connectJointStates } from "./jointSocket";
import { CONNECTING, DEFAULT_SOURCE, type LiveSource, type LiveState } from "./liveJoints";
import { LiveSwitch } from "./LiveSwitch";
import type { SavedPose } from "./pose";
import { HOSTED } from "./site";
import { useSame } from "./useSame";
import { Viewer3D } from "./Viewer3D";
import { LoadingModel, ViewerFrame } from "./ViewerFrame";

interface ModelViewProps {
  ids: PartIds;
  savedPose?: MutableRefObject<SavedPose | null>;
  children?: ReactNode; // shown at the top of the panel
  /** With a part of the user's own among them, the browser joins the parts and writes the package. */
  parts?: AssemblyParts;
  turns?: Turns; // degrees by part id, about the flange below
  offsets?: Offsets; // by part id, off the flange below (#218)
}

/** The turns of these parts by kind, as the app wants them. Degrees by part id come in. */
function turnsOf(ids: PartIds, turns: Turns = {}): PartTurns {
  const out: PartTurns = {};
  for (const type of ID_ORDER) {
    const id = ids[type];
    if (id && turns[id]) out[type] = turns[id];
  }
  return out;
}

/** The offsets of these parts by kind, as the app wants them. By part id they come in. */
function offsetsOf(ids: PartIds, offsets: Offsets = {}): PartOffsets {
  const out: PartOffsets = {};
  for (const type of ID_ORDER) {
    const id = ids[type];
    if (id && isMoved(offsets[id])) out[type] = offsets[id];
  }
  return out;
}

/** The URDF as the 3D view shows it, for tools without ROS: as a file, copied, or with meshes. */
function UrdfButtons({ urdf, meshBase }: { urdf: string; meshBase: string }) {
  const [note, setNote] = useState("");
  const name = /<robot\b[^>]*\bname="([^"]+)"/.exec(urdf)?.[1] ?? "robot";
  const withMeshes = async () => {
    setNote("Getting the meshes…");
    try {
      saveFile(zipFiles(await urdfWithMeshes(urdf, meshBase, name)), `${name}_urdf.zip`);
      setNote("");
    } catch (e) {
      setNote(`No zip file: ${reason(e)}`);
    }
  };
  return (
    <div className="urdf-buttons" role="group" aria-label="URDF">
      <span>URDF:</span>
      <button
        type="button"
        className="button small"
        title="The expanded URDF; its meshes are at package:// addresses"
        onClick={() => saveFile(new Blob([urdf], { type: "application/xml" }), `${name}.urdf`)}
      >
        <FileCode aria-hidden /> Download URDF
      </button>
      <button
        type="button"
        className="button small"
        onClick={() =>
          navigator.clipboard.writeText(urdf).then(
            () => setNote("The URDF is copied."),
            () => setNote("The browser did not allow copying."),
          )
        }
      >
        <Copy aria-hidden /> Copy URDF
      </button>
      {!HOSTED && (
        <button
          type="button"
          className="button small"
          title="A zip file: the URDF and its meshes, at paths relative to it, for Isaac Sim, MuJoCo or PyBullet"
          onClick={() => void withMeshes()}
        >
          <FolderDown aria-hidden /> URDF with meshes
        </button>
      )}
      {note && (
        <span className="pose-note" role="status">
          {note}
        </span>
      )}
    </div>
  );
}

/** A robot or an assembly in 3D, with its joints and the package to download. */
export function ModelView({ ids, savedPose, children, parts, turns, offsets }: ModelViewProps) {
  const { arm, end_effector, base } = ids;
  const [round, setRound] = useState(0); // goes up to load the same model again
  const key = `${round} ${packageUrl(ids)} ${JSON.stringify([turns ?? {}, offsets ?? {}])}`;
  // The last model stays until the next one is here, so both know what they belong to.
  const [model, setModel] = useState<(UrdfResponse & { arm?: string; key: string }) | null>(
    null,
  );
  const [failure, setFailure] = useState<{ key: string; message: string } | null>(null);
  const [refusal, setRefusal] = useState<{
    key: string;
    changed: boolean;
    message: string;
  } | null>(null);
  const [live, setLive] = useState(false);
  const [source, setSource] = useState<LiveSource>(DEFAULT_SOURCE);
  const [liveState, setLiveState] = useState<LiveState>(CONNECTING);
  const own = parts && joinsHere(parts) ? parts : null;
  // The pose of the joints, which the package gets. Kept by the caller, or here.
  const ownPose = useRef<SavedPose | null>(null);
  const poseRef = savedPose ?? ownPose;
  // The effect below loads the model again when these change, own parts by their content too.
  const sameOwn = useSame(own);
  const sameTurns = useSame(turns ?? {});
  const sameOffsets = useSame(offsets ?? {});

  useEffect(() => {
    let current = true;
    const ids = { arm, end_effector, base };
    const key = `${round} ${packageUrl(ids)} ${JSON.stringify([sameTurns, sameOffsets])}`;
    const fail = (message: string) => {
      setModel(null);
      setFailure({ key, message });
    };
    const turned = turnsOf(ids, sameTurns);
    const moved = offsetsOf(ids, sameOffsets);
    (sameOwn
      ? composeModel(sameOwn, sameTurns, fetch, null, sameOffsets)
      : Object.keys(turned).length || Object.keys(moved).length
        ? fetchUrdf(ids, fetch, turned, moved)
        : fetchUrdf(ids)
    )
      .then((answer) => {
        if (!current) return;
        if (answer.urdf_xml) {
          setModel({ ...answer, arm, key });
          setFailure(null); // of a model shown before, such as this one when it was broken
        }
        else fail(answer.error || "no model");
      })
      .catch((e) => current && fail(reason(e)));
    return () => {
      current = false;
    };
  }, [arm, end_effector, base, round, sameTurns, sameOffsets, sameOwn]);

  useEffect(() => {
    if (!live) return;
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const close = connectJointStates(
      `${proto}://${window.location.host}/ws/joint_states?topic=${encodeURIComponent(source.topic)}`,
      setLiveState,
    );
    return () => {
      close();
      setLiveState(CONNECTING);
    };
  }, [live, source.topic]);

  const error = failure?.key === key ? failure.message : null;
  const ready = model?.key === key;
  const url = packageUrl(
    ids,
    ready ? model.revision : undefined,
    turnsOf(ids, turns),
    offsetsOf(ids, offsets),
  );
  const refused = refusal?.key === key ? refusal : null;
  const download = async (event: MouseEvent) => {
    const turned = turnsOf(ids, turns);
    const moved = offsetsOf(ids, offsets);
    // As the user left the joints of this arm. Untouched, they start at home anyway.
    const shown = poseRef.current;
    const pose = shown && shown.key === model?.arm ? shown.pose : undefined;
    // A plain file, which the browser can get by itself
    if (HOSTED && !own && !changedHere(ids, turned, moved) && !pose) return;
    event.preventDefault();
    setRefusal(null);
    try {
      if (own && model) await downloadCustomPackage(own, model.urdf_xml, pose, { turns: turned, offsets: moved });
      else if (changedHere(ids, turned, moved)) {
        await downloadTurnedPackage(ids, turned, fetch, pose, moved);
      }
      else await downloadPackage(url, fetch, pose);
    } catch (e) {
      const message = reason(e);
      setRefusal({ key, changed: e instanceof ModelChanged, message });
    }
  };
  const label = (
    <>
      <Download aria-hidden /> Download ROS 2 package
    </>
  );
  const panel = (
    <section className="detail-panel" aria-label="Details">
      {children}
      {ready ? (
        <a className="button primary" href={url} download onClick={download}>
          {label}
        </a>
      ) : (
        <button
          type="button"
          className="button primary"
          disabled
          title={error ? undefined : "Wait until the model is loaded"}
          aria-describedby={error ? "download-note" : undefined}
        >
          {label}
        </button>
      )}
      {error && (
        <p id="download-note">No package, because the model could not be loaded.</p>
      )}
      {ready && <UrdfButtons urdf={model.urdf_xml} meshBase={model.mesh_base} />}
      {ready && <ModelSources urdf={model.urdf_xml} />}
      {refused && (
        <div className="notice" role="alert">
          <p>
            {refused.changed
              ? "Nothing was downloaded, because the files of this model have changed since it was loaded."
              : `Nothing was downloaded: ${refused.message}`}
          </p>
          <button type="button" className="button" onClick={() => setRound(round + 1)}>
            {refused.changed ? "Show the new model" : "Load the model again"}
          </button>
        </div>
      )}
      {!HOSTED && (
        <LiveSwitch
          on={live}
          source={source}
          topics={liveState.topics ?? []}
          onToggle={setLive}
          onSource={setSource}
        />
      )}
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
      savedPose={poseRef}
      live={live ? liveState : null}
      source={source}
      frames={model.frames ?? (parts ? catalogFrames(parts) : undefined)}
    >
      {panel}
    </Viewer3D>
  );
}
