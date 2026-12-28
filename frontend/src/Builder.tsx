import { Search, X } from "lucide-react";
import { useEffect, useMemo, useState, type MutableRefObject } from "react";
import { filterRobots, type PartType, type RobotConfig } from "./api";
import { ModelView } from "./ModelView";
import { payloadAdvice } from "./payload";
import type { SavedPose } from "./pose";
import { RobotCard } from "./RobotCard";
import { ViewerFrame } from "./ViewerFrame";

const PARTS: { value: PartType; label: string; empty: string }[] = [
  { value: "arm", label: "Arm", empty: "Required" },
  { value: "end_effector", label: "End-effector", empty: "Optional" },
  { value: "base", label: "Base", empty: "Optional" },
];

/** Only letters and digits count in a search, so "m10ia" finds "M-10iA". */
const plain = (text: string) => text.toLowerCase().replace(/[^a-z0-9]/g, "");

export type AssemblyParts = Partial<Record<PartType, RobotConfig>>;

interface BuilderProps {
  parts: AssemblyParts;
  onChange: (parts: AssemblyParts) => void;
  savedPose?: MutableRefObject<SavedPose | null>;
}

/** Combine an arm, an end-effector and a base, and see the result while choosing. */
export function Builder({ parts: picked, onChange, savedPose }: BuilderProps) {
  const [lists, setLists] = useState<Partial<Record<PartType, RobotConfig[]>>>({});
  const [part, setPart] = useState<PartType>(picked.arm ? "end_effector" : "arm");
  const [search, setSearch] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    for (const { value } of PARTS) {
      filterRobots({ type: value })
        .then((robots) => setLists((old) => ({ ...old, [value]: robots })))
        .catch((e) => setError(String(e)));
    }
  }, []);

  const cards = useMemo(() => {
    const words = search.split(/\s+/).map(plain);
    return (lists[part] ?? []).filter((robot) => {
      const name = plain(`${robot.display_name} ${robot.category}`);
      return words.every((word) => name.includes(word));
    });
  }, [lists, part, search]);

  const toggle = (id: string) => {
    const robot = lists[part]?.find((r) => r.id === id);
    if (!robot) return;
    onChange({ ...picked, [part]: picked[part]?.id === id ? undefined : robot });
  };

  const advice = payloadAdvice(picked.arm, picked.end_effector);
  const empty = !PARTS.some(({ value }) => picked[value]);

  return (
    <div className="builder">
      <section className="builder-picker" aria-label="Parts">
        <div className="builder-tabs" role="tablist" aria-label="Assembly part">
          {PARTS.map(({ value, label, empty: none }) => (
            <button
              key={value}
              type="button"
              role="tab"
              aria-selected={part === value}
              className={picked[value] ? "picked" : undefined}
              onClick={() => {
                setPart(value);
                setSearch("");
              }}
            >
              <span>{label}</span>{" "}
              <strong>{picked[value]?.display_name ?? none}</strong>
            </button>
          ))}
        </div>
        <label className="search">
          <Search aria-hidden />
          <input
            type="search"
            placeholder="Search parts..."
            aria-label="Search parts"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
        {error && (
          <p className="notice" role="alert">
            The parts could not be loaded. {error}
          </p>
        )}
        <div className="builder-cards">
          {cards.map((robot) => (
            <RobotCard
              key={robot.id}
              robot={robot}
              selected={robot.id === picked[part]?.id}
              onSelect={toggle}
            />
          ))}
          {lists[part] && cards.length === 0 && (
            <p className="empty-state">No parts match this search.</p>
          )}
        </div>
        <button
          type="button"
          className="button"
          disabled={empty}
          onClick={() => {
            onChange({});
            setPart("arm");
          }}
        >
          <X aria-hidden /> Clear assembly
        </button>
      </section>

      <div className="builder-view">
        {picked.arm ? (
          <ModelView
            ids={{
              arm: picked.arm.id,
              end_effector: picked.end_effector?.id,
              base: picked.base?.id,
            }}
            savedPose={savedPose}
          >
            {advice && (
              <p
                className={`payload-advice${advice.kind === "exceeded" ? " notice" : ""}`}
              >
                {advice.text}
              </p>
            )}
            <p>The package holds the whole assembly, as one URDF.</p>
          </ModelView>
        ) : (
          <ViewerFrame
            stage={
              <p className="viewer-message">Select an arm to start building.</p>
            }
          />
        )}
      </div>
    </div>
  );
}
