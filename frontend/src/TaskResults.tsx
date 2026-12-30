import type { RobotConfig } from "./api";
import { useState } from "react";
import type { Screen, ScreenedArm } from "./pickPlace";
import { readStudy, type PoseStudy } from "./poseStudy";
import { StudyView } from "./StudyView";

interface TaskResultsProps {
  screen: Screen;
  robots: Map<string, RobotConfig>;
  onSelect: (robot: RobotConfig) => void;
}

const LABEL = { candidate: "Candidate", incomplete: "Incomplete", excluded: "Excluded" };

/** The first check that decides the status: a failure, else what is not known. */
function reason(arm: ScreenedArm): string {
  const failed = arm.checks.find((c) => c.status === "fail");
  if (failed) return failed.summary;
  const open = arm.checks.filter((c) => c.required && c.status !== "pass");
  return open.length
    ? open.map((c) => c.summary).join("; ")
    : "no screen failed; wrist load and poses still to study";
}

function Row({ arm, robot, onSelect }: { arm: ScreenedArm; robot?: RobotConfig; onSelect: TaskResultsProps["onSelect"] }) {
  return (
    <li>
      <button type="button" className="task-row" disabled={!robot} onClick={() => robot && onSelect(robot)}>
        <span className={`task-status ${arm.status}`}>{LABEL[arm.status]}</span>
        <span className="task-name">{arm.name}</span>
        <span className="task-specs">
          {arm.ratedPayloadKg ?? "?"} kg · {arm.reachMm ?? "?"} mm
        </span>
        <span className="task-reason">{reason(arm)}</span>
      </button>
    </li>
  );
}

/** The arms of the catalog against the task: advisory, each with its reason (#326). */
export function TaskResults({ screen, robots, onSelect }: TaskResultsProps) {
  const count = (status: ScreenedArm["status"]) =>
    screen.candidates.filter((c) => c.status === status).length;
  const [study, setStudy] = useState<PoseStudy | null>(null);
  const [studyNote, setStudyNote] = useState("");
  const missing = screen.missingTerms.length ? ` before ${screen.missingTerms.join(" and ")}` : "";
  return (
    <section className="task-results" aria-label="Task screen">
      <div className="task-summary">
        <p>
          The arm carries at least <strong>{screen.carriedLowerBoundKg} kg</strong>
          {missing}. {count("candidate")} candidates, {count("incomplete")} incomplete,{" "}
          {screen.excluded.length} excluded.
        </p>
        {screen.question && (
          <p className="task-question">
            <strong>Next question:</strong> {screen.question.question}
            {screen.question.unit && ` (${screen.question.unit})`}
          </p>
        )}
        <label className="study-file">
          <span>Pose study of a candidate (from study_pick_place)</span>
          <input
            type="file"
            accept=".json,application/json"
            aria-label="Pose study file"
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (!file) return;
              void file.text().then((text) => {
                try {
                  setStudy(readStudy(text));
                  setStudyNote("");
                } catch (error) {
                  setStudyNote(`${file.name} was not read: ${error instanceof Error ? error.message : error}`);
                }
              });
            }}
          />
        </label>
        {studyNote && (
          <p className="notice" role="alert">
            {studyNote}
          </p>
        )}
        <p className="pose-note">
          A screen, not a selection: rated payload and nominal reach only. Wrist load, the
          poses, collisions and the manufacturer's review remain.
        </p>
      </div>
      {study && <StudyView study={study} />}
      <ul className="task-list">
        {screen.candidates.map((arm) => (
          <Row key={arm.id} arm={arm} robot={robots.get(arm.id)} onSelect={onSelect} />
        ))}
      </ul>
      {screen.excluded.length > 0 && (
        <details className="task-excluded">
          <summary>Excluded ({screen.excluded.length})</summary>
          <ul className="task-list">
            {screen.excluded.map((arm) => (
              <Row key={arm.id} arm={arm} robot={robots.get(arm.id)} onSelect={onSelect} />
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
