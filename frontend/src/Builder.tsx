import { Plus, RotateCcw, RotateCw, Search, Trash2, X } from "lucide-react";
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
} from "react";
import {
  reason,
  type CategoryInfo,
  type PartType,
  type RobotConfig,
} from "./api";
import { partsOfType } from "./catalogStore";
import { customConfig, type CustomPart } from "./custom";
import { matches, sortParts } from "./hosted";
import { sortsFor, type FilterForm } from "./robotFilter";
import {
  addPart,
  customParts,
  deletePart,
  storageProblem,
} from "./customStore";
import { CustomPartForm, ModelView } from "./lazy";
import { payloadAdvice } from "./payload";
import type { SavedPose } from "./pose";
import { RobotCard } from "./RobotCard";
import {
  FLOOR_UP,
  isMoved,
  NO_OFFSET,
  REACH_MM,
  type AssemblyParts,
  type Offset,
  type Offsets,
  type Turns,
} from "./parts";
import { ViewerFrame } from "./ViewerFrame";

const PARTS: { value: PartType; label: string; empty: string; own: string }[] =
  [
    { value: "arm", label: "Arm", empty: "Required", own: "arm" },
    {
      value: "end_effector",
      label: "End-effector",
      empty: "Optional",
      own: "gripper or tool",
    },
    { value: "base", label: "Base", empty: "Optional", own: "base" },
  ];

/** Only letters and digits count in a search, so "m10ia" finds "M-10iA". */

export type { AssemblyParts };

export type { Turns } from "./parts";

interface BuilderProps {
  parts: AssemblyParts;
  onChange: (parts: AssemblyParts) => void;
  savedPose?: MutableRefObject<SavedPose | null>;
  // Kept by the builder itself if left out.
  turns?: Turns;
  onTurnsChange?: (turns: Turns) => void;
  offsets?: Offsets;
  onOffsetsChange?: (offsets: Offsets) => void;
  brands?: CategoryInfo[]; // for the names of the brands
}

const OFFSET_FIELDS = [
  { name: "x", unit: "mm" },
  { name: "y", unit: "mm" },
  { name: "z", unit: "mm" },
  { name: "Roll", unit: "degrees" },
  { name: "Pitch", unit: "degrees" },
] as const;

/** x, y and z in mm, roll and pitch in degrees, off the flange below (#218). */
function OffsetFields({
  name,
  offset,
  onChange,
}: {
  name: string;
  offset: Offset;
  onChange: (offset: Offset) => void;
}) {
  return (
    <div className="offset-fields">
      {OFFSET_FIELDS.map(({ name: field, unit }, i) => (
        <label key={field}>
          <span>
            {field} {unit === "mm" ? "(mm)" : "(°)"}
          </span>
          <input
            type="number"
            step="any"
            aria-label={`${field} of ${name} in ${unit}`}
            value={offset[i]}
            onChange={(e) => {
              const next = [...offset] as [
                number,
                number,
                number,
                number,
                number,
              ];
              const typed = Number(e.target.value) || 0;
              // As far as the server takes it: x, y and z up to REACH_MM.
              next[i] = i < 3 ? Math.max(-REACH_MM, Math.min(REACH_MM, typed)) : typed;
              onChange(next);
            }}
          />
        </label>
      ))}
    </div>
  );
}

/** Turns each part about the flange below it: the arm on its base, the gripper on the arm. */
function Mounting({
  parts,
  turns,
  onTurn,
  offsets,
  onOffset,
}: {
  parts: AssemblyParts;
  turns: Record<string, number>;
  onTurn: (id: string, degrees: number) => void;
  offsets: Offsets;
  onOffset: (id: string, offset: Offset) => void;
}) {
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const stack = FLOOR_UP.filter((t) => parts[t]);
  const rows = stack
    .slice(1)
    .map((type, i) => ({ part: parts[type]!, below: parts[stack[i]]! }));
  if (!rows.length) return null;
  return (
    <div className="mounting">
      <h3>Mounting</h3>
      <p className="mounting-hint">
        The arrows show the frames: red, green and blue are x, y and z. Turn a
        part about the z axis of the flange below it until they line up. Offset
        moves it off the flange, such as an arm off the middle of a table or on
        a wall.
      </p>
      {rows.map(({ part, below }) => {
        const value = turns[part.id] ?? 0;
        // Open while the part is moved, unless closed.
        const shown = open[part.id] ?? isMoved(offsets[part.id]);
        return (
          <div className="mounting-row" key={part.id}>
            <span>
              {part.display_name} on {below.display_name}
            </span>
            <div className="mounting-controls">
              <button
                type="button"
                className="button small icon"
                aria-label={`Turn ${part.display_name} by −90°`}
                onClick={() => onTurn(part.id, value - 90)}
              >
                <RotateCcw aria-hidden />
              </button>
              <label>
                <input
                  type="number"
                  step="any"
                  aria-label={`Turn of ${part.display_name} about the flange, in degrees`}
                  value={value}
                  onChange={(e) => onTurn(part.id, Number(e.target.value) || 0)}
                />
                <span>°</span>
              </label>
              <button
                type="button"
                className="button small icon"
                aria-label={`Turn ${part.display_name} by +90°`}
                onClick={() => onTurn(part.id, value + 90)}
              >
                <RotateCw aria-hidden />
              </button>
            </div>
            <button
              type="button"
              className="offset-toggle"
              aria-expanded={shown}
              aria-label={`Offset of ${part.display_name}`}
              onClick={() => setOpen((o) => ({ ...o, [part.id]: !shown }))}
            >
              Offset{isMoved(offsets[part.id]) ? ": moved" : ""}
            </button>
            {shown && (
              <OffsetFields
                name={part.display_name}
                offset={offsets[part.id] ?? NO_OFFSET}
                onChange={(offset) => onOffset(part.id, offset)}
              />
            )}
          </div>
        );
      })}
    </div>
  );
}

/** Combine an arm, an end-effector and a base, and see the result while choosing. */
/** As the stylesheet, where the model goes below the list of parts. */
const NARROW = "(max-width: 900px)";

export function Builder({
  parts: picked,
  onChange,
  savedPose,
  turns: givenTurns,
  onTurnsChange,
  offsets: givenOffsets,
  onOffsetsChange,
  brands = [],
}: BuilderProps) {
  const [lists, setLists] = useState<Partial<Record<PartType, RobotConfig[]>>>(
    {},
  );
  const [part, setPart] = useState<PartType>(
    picked.arm ? "end_effector" : "arm",
  );
  const [search, setSearch] = useState("");
  const [brand, setBrand] = useState(""); // of this kind of part
  const [sort, setSort] = useState<FilterForm["sort"]>("");
  const [error, setError] = useState<string | null>(null);
  const [own, setOwn] = useState<CustomPart[]>([]);
  const [adding, setAdding] = useState(false);
  const [ownTurns, setOwnTurns] = useState<Turns>({});
  const turns = givenTurns ?? ownTurns;
  const turn = (id: string, degrees: number) => {
    const next = {
      ...turns,
      [id]: ((((degrees + 180) % 360) + 360) % 360) - 180,
    };
    if (onTurnsChange) onTurnsChange(next);
    else setOwnTurns(next);
  };
  const [ownOffsets, setOwnOffsets] = useState<Offsets>({});
  const offsets = givenOffsets ?? ownOffsets;
  const move = (id: string, offset: Offset) => {
    const next = { ...offsets, [id]: offset };
    if (!isMoved(offset)) delete next[id];
    if (onOffsetsChange) onOffsetsChange(next);
    else setOwnOffsets(next);
  };

  const [stored, setStored] = useState<string | null>(null); // a problem of the browser storage
  useEffect(() => {
    void customParts().then((parts) => {
      setOwn([...parts.values()]);
      setStored(storageProblem());
    });
  }, []);

  const [attempt, setAttempt] = useState(0); // "Try again" asks for the lists again
  useEffect(() => {
    for (const { value } of PARTS) {
      partsOfType(value)
        .then((robots) => setLists((old) => ({ ...old, [value]: robots })))
        .catch((e) => setError(reason(e)));
    }
  }, [attempt]);

  const cards = useMemo(() => {
    const mine = own.filter((p) => p.type === part).map(customConfig);
    // The search of the Catalog and of the server, tested with filterCases.json (#184).
    const found = [...mine, ...(lists[part] ?? [])].filter((robot) =>
      matches(robot, { search_text: search, category: brand || undefined }),
    );
    // As the Catalog sorts, also with the server (#222).
    return sortParts(
      found,
      sortsFor(part).some((s) => s.value === sort) ? sort : "",
    );
  }, [lists, part, search, brand, sort, own]);

  // The brands that this kind of part has, by name.
  const brandChoices = useMemo(() => {
    const ids = [
      ...new Set((lists[part] ?? []).map((robot) => robot.category)),
    ];
    const name = (id: string) =>
      brands.find((b) => b.id === id)?.display_name ?? id;
    return ids
      .map((id) => ({ id, name: name(id) }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [lists, part, brands]);

  // Below the list on a narrow screen, where a pick would show nothing (#192).
  const view = useRef<HTMLDivElement>(null);
  const showModel = () => {
    if (window.matchMedia?.(NARROW).matches) {
      view.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  };

  const toggle = (id: string) => {
    const robot = cards.find((r) => r.id === id);
    if (!robot) return;
    const off = picked[part]?.id === id;
    onChange({ ...picked, [part]: off ? undefined : robot });
    if (!off) showModel();
  };

  const add = async (made: CustomPart) => {
    const kept = await addPart(made);
    setStored(
      kept.saved
        ? null
        : `${made.name} is there for this page only, the browser did not keep it: ${kept.reason}. ` +
            "It is gone when the page is reloaded.",
    );
    setOwn((old) => [...old, made]);
    setAdding(false);
    onChange({ ...picked, [made.type]: customConfig(made) });
  };

  const remove = async (id: string) => {
    try {
      await deletePart(id);
    } catch (e) {
      const name = own.find((p) => p.id === id)?.name ?? id;
      setStored(
        `${name} could not be removed from this browser, so it would come back: ${reason(e)}`,
      );
      return;
    }
    setStored(null);
    setOwn((old) => old.filter((p) => p.id !== id));
    const type = (Object.keys(picked) as PartType[]).find(
      (t) => picked[t]?.id === id,
    );
    if (type) onChange({ ...picked, [type]: undefined });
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
                setBrand("");
                setAdding(false);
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
        <div className="builder-order">
          <label>
            <span>Brand</span>
            <select value={brand} onChange={(e) => setBrand(e.target.value)}>
              <option value="">All</option>
              {brandChoices.map(({ id, name }) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          {sortsFor(part).length > 1 && (
            <label>
              <span>Sort by</span>
              <select
                value={sort}
                onChange={(e) => setSort(e.target.value as FilterForm["sort"])}
              >
                {sortsFor(part).map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        {error && (
          <div className="notice" role="alert">
            <p>The parts could not be loaded. {error}</p>
            <button
              type="button"
              className="button"
              onClick={() => {
                setError(null);
                setAttempt((n) => n + 1);
              }}
            >
              Try again
            </button>
          </div>
        )}
        {stored && (
          <p className="notice" role="alert">
            {stored}
          </p>
        )}
        {adding ? (
          <CustomPartForm
            key={part}
            type={part}
            onAdd={(made) => void add(made)}
            onCancel={() => setAdding(false)}
          />
        ) : (
          <div className="builder-cards">
            <button
              type="button"
              className="button custom-add"
              onClick={() => setAdding(true)}
            >
              <Plus aria-hidden /> Add your own{" "}
              {PARTS.find((p) => p.value === part)!.own}
            </button>
            {cards.map((robot) =>
              robot.custom ? (
                <div className="custom-card" key={robot.id}>
                  <RobotCard
                    robot={robot}
                    selected={robot.id === picked[part]?.id}
                    onSelect={toggle}
                  />
                  <button
                    type="button"
                    className="icon-button"
                    aria-label={`Remove ${robot.display_name}`}
                    title="Remove from this browser"
                    onClick={() => void remove(robot.id)}
                  >
                    <Trash2 aria-hidden />
                  </button>
                </div>
              ) : (
                <RobotCard
                  key={robot.id}
                  robot={robot}
                  selected={robot.id === picked[part]?.id}
                  onSelect={toggle}
                />
              ),
            )}
            {lists[part] && cards.length === 0 && (
              <p className="empty-state">No parts match this search.</p>
            )}
          </div>
        )}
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

      <div className="builder-view" ref={view}>
        {picked.arm ? (
          <ModelView
            ids={{
              arm: picked.arm.id,
              end_effector: picked.end_effector?.id,
              base: picked.base?.id,
            }}
            savedPose={savedPose}
            parts={picked}
            turns={turns}
            offsets={offsets}
          >
            <Mounting
              parts={picked}
              turns={turns}
              onTurn={turn}
              offsets={offsets}
              onOffset={move}
            />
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
