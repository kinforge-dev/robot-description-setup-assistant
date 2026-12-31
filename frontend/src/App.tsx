import { testedProfiles } from "./compat";
import { Link } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchCategories,
  filterRobots,
  filterRobotsPage,
  type CategoryInfo,
  type PartType,
  type RobotConfig,
  type RobotFilter,
  reason,
} from "./api";
import { Builder, type AssemblyParts, type Turns } from "./Builder";
import type { Offsets } from "./parts";
import { partsOfType } from "./catalogStore";
import { customConfig } from "./custom";
import { customParts, storageProblem } from "./customStore";
import { DoctorView } from "./DoctorView";
import { FilterPanel } from "./FilterPanel";
import { Designer, TrackView, Workcell } from "./lazy";
import { screenTask } from "./pickPlace";
import { TaskResults } from "./TaskResults";
import { EMPTY_TASK, taskOf, type TaskForm } from "./taskForm";
import { Logo } from "./Logo";
import type { SavedPose } from "./pose";
import { buildRobotFilter, formFor, type FilterForm } from "./robotFilter";
import { RobotGrid } from "./RobotGrid";
import { RobotView } from "./RobotView";
import { loadSession, saveSession, type Session, type View } from "./session";
import { linkOf, readLink, type LinkState } from "./shareLink";
import { loadDraft } from "./designerSession";
import { StartScreen } from "./StartScreen";
import { ThemeToggle, type Theme } from "./ThemeToggle";

const PAGE_SIZE = 48;
// The catalog is searched once typing pauses this long, not for every letter.
const SEARCH_DELAY_MS = 250;

/** The filter apart from its search text, to see whether only that changed. */
function withoutSearch(filter: string): string {
  return JSON.stringify({ ...JSON.parse(filter), search_text: undefined });
}

const TYPE_TABS: { value: PartType | ""; label: string }[] = [
  { value: "", label: "All" },
  { value: "arm", label: "Arms" },
  { value: "end_effector", label: "End-effectors" },
  { value: "base", label: "Bases" },
];

/** A part that a link names, until the catalog says what it is. */
const named = (id: string, type: PartType) =>
  ({ id, display_name: id, type }) as RobotConfig;

/**
 * Where the page starts: at the address of a link if it has one (#214), else where this tab
 * was before a reload. The pose of the arm stays if the link names the same arm.
 */
function startOf(): { session: Session; robot: string | null } {
  const session = loadSession();
  const link = readLink(window.location.hash);
  if (!link) return { session, robot: null };
  if (
    link.view === "start" ||
    link.view === "doctor" ||
    link.view === "track" ||
    link.view === "workcell"
  )
    return { session: { ...session, view: link.view }, robot: null };
  if (link.view === "designer")
    return { session: { ...session, view: link.view, compare: !!link.compare }, robot: null };
  if (link.view === "catalog") {
    const { filter, typeFilter } = link;
    return {
      session: { ...session, view: "catalog", filter, typeFilter },
      robot: link.robot ?? null,
    };
  }
  const assembly: AssemblyParts = {};
  for (const [type, id] of Object.entries(link.assembly) as [
    PartType,
    string,
  ][]) {
    const saved = session.assembly[type];
    assembly[type] = saved?.id === id ? saved : named(id, type);
  }
  const sameArm = session.assembly.arm?.id === assembly.arm?.id;
  return {
    session: {
      ...session,
      view: "builder",
      assembly,
      turns: link.turns,
      offsets: link.offsets ?? {},
      pose: sameArm ? session.pose : null,
    },
    robot: null,
  };
}

/** A part of the catalog by its id, of any kind. */
async function findPart(
  id: string,
  shown: RobotConfig[],
): Promise<RobotConfig | null> {
  const here = shown.find((robot) => robot.id === id);
  if (here) return here;
  for (const type of ["arm", "end_effector", "base"] as PartType[]) {
    const found = (await partsOfType(type).catch(() => [])).find(
      (robot) => robot.id === id,
    );
    if (found) return found;
  }
  return null;
}

function initialTheme(): Theme {
  try {
    return localStorage.getItem("rdsa-theme") === "dark" ? "dark" : "light";
  } catch {
    return "light";
  }
}

export function App() {
  // Where the user was before a reload of the page, in this tab, or where a link points.
  const [{ session: restored, robot: linkedRobot }] = useState(startOf);
  const [{ robots, total, foundWith }, setList] = useState<{
    robots: RobotConfig[];
    total: number;
    foundWith: RobotFilter | null;
  }>({ robots: [], total: 0, foundWith: null });
  // Of the whole catalog, for the start screen.
  const [catalogSize, setCatalogSize] = useState(0);
  const [filter, setFilter] = useState<FilterForm>(restored.filter);
  // A pick-and-place task screens every arm of the catalog (#326).
  const [taskForm, setTaskForm] = useState<TaskForm>(EMPTY_TASK);
  const task = useMemo(() => taskOf(taskForm), [taskForm]);
  const [allArms, setAllArms] = useState<RobotConfig[] | null>(null);
  const [armsError, setArmsError] = useState<string | null>(null);
  useEffect(() => {
    if (!task || allArms) return;
    let current = true;
    filterRobots({ type: "arm" })
      .then((arms) => current && setAllArms(arms))
      .catch((e) => current && setArmsError(reason(e)));
    return () => {
      current = false;
    };
  }, [task, allArms]);
  const screen = useMemo(
    () => (task && allArms ? screenTask(task, allArms) : null),
    [task, allArms],
  );
  const armsById = useMemo(
    () => new Map((allArms ?? []).map((r) => [r.id, r])),
    [allArms],
  );
  const [typeFilter, setTypeFilter] = useState<PartType | "">(
    restored.typeFilter,
  );
  const listReq = useRef(0);
  const [categories, setCategories] = useState<CategoryInfo[]>([]);
  const brandsReq = useRef(0);
  // Apart from each other: without the brands, the list still works.
  const [brandsError, setBrandsError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<RobotConfig | null>(null);
  // The id of a robot that a link names, until the catalog has given it.
  const [wantedRobot, setWantedRobot] = useState<string | null>(linkedRobot);
  // Here, and not in the builder, so that a look at the catalog does not lose them.
  const [assembly, setAssembly] = useState<AssemblyParts>({});
  // Whether the saved assembly has been read again; until then, it is what is kept.
  const [settled, setSettled] = useState(
    () => !Object.keys(restored.assembly).length,
  );
  const [turns, setTurns] = useState<Turns>(restored.turns);
  const [offsets, setOffsets] = useState<Offsets>(restored.offsets ?? {});
  const assemblyPose = useRef<SavedPose | null>(restored.pose);
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const [view, setView] = useState<View>(restored.view);
  // The Designer's comparison of two revisions (#313).
  const [compare, setCompare] = useState(!!restored.compare);

  // The saved parts as the catalog and this browser have them now, not as they were saved: a
  // flange or a turn may have changed since (#190). A part that is gone is left out. Until
  // then the Builder is empty, so that nothing is joined with old data.
  useEffect(() => {
    const saved = restored.assembly;
    const types = Object.keys(saved) as PartType[];
    if (!types.length) return;
    let current = true;
    void (async () => {
      const own = types.some((t) => saved[t]?.custom)
        ? await customParts()
        : null;
      const fresh: AssemblyParts = {};
      for (const type of types) {
        const part = saved[type]!;
        if (part.custom) {
          // Storage that cannot be read now is no proof that the part is gone.
          if (storageProblem()) fresh[type] = part;
          const mine = own?.get(part.id);
          if (mine && mine.type === type) fresh[type] = customConfig(mine);
          continue;
        }
        const now = await partsOfType(type).catch(() => null);
        if (now === null)
          fresh[type] = part; // the catalog cannot be read: as saved
        else {
          const found = now.find((robot) => robot.id === part.id);
          if (found) fresh[type] = found;
        }
      }
      // Unless the user has begun another assembly meanwhile.
      if (!current) return;
      setAssembly((parts) => (Object.keys(parts).length ? parts : fresh));
      setSettled(true);
    })();
    return () => {
      current = false;
    };
  }, [restored]);

  // Kept as it changes. The pose is only in a ref, so it is also kept as the page goes.
  useEffect(() => {
    const save = () =>
      saveSession({
        view,
        filter,
        typeFilter,
        assembly: settled ? assembly : restored.assembly,
        turns,
        offsets,
        pose: assemblyPose.current,
        ...(compare && { compare }),
      });
    save();
    window.addEventListener("pagehide", save);
    return () => window.removeEventListener("pagehide", save);
  }, [view, filter, typeFilter, assembly, turns, offsets, settled, restored, compare]);

  // The robot of a link, once the catalog has it. A robot that is not there is left out.
  useEffect(() => {
    if (!wantedRobot) return;
    let current = true;
    void findPart(wantedRobot, []).then((found) => {
      if (!current) return;
      setSelected(found);
      setWantedRobot(null);
    });
    return () => {
      current = false;
    };
  }, [wantedRobot]);

  // The address shows what the page shows (#214). A new page, robot or assembly is a step that
  // Back undoes; a changed filter or turn only changes the address.
  const link = linkOf(
    view === "builder"
      ? {
          view,
          assembly: Object.fromEntries(
            (Object.entries(assembly) as [PartType, RobotConfig | undefined][])
              .filter(([, p]) => p && !p.custom)
              .map(([type, p]) => [type, p!.id]),
          ),
          turns,
          offsets,
        }
      : view === "catalog"
        ? { view, typeFilter, filter, ...(selected && { robot: selected.id }) }
        : view === "designer"
          ? { view, ...(compare && { compare }) }
          : { view },
  );
  const linkReady = settled && !wantedRobot;
  useEffect(() => {
    if (!linkReady || window.location.hash === link) return;
    const step = (hash: string) =>
      hash.startsWith("#/build")
        ? hash.replace(/&?(turn|at)\.[^&]*/g, "")
        : hash.split("?")[0];
    const now = window.location.hash;
    if (now && step(now) !== step(link))
      window.history.pushState(null, "", link);
    else window.history.replaceState(null, "", link);
  }, [link, linkReady]);

  // Back and Forward: show what the address says.
  const shown = useRef({ robots, assembly });
  shown.current = { robots, assembly };
  useEffect(() => {
    const follow = () => {
      const to: LinkState | null = readLink(window.location.hash);
      if (!to) return;
      setView(to.view);
      if (to.view === "designer") setCompare(!!to.compare);
      if (to.view !== "catalog") setSelected(null);
      if (to.view === "catalog") {
        setFilter(to.filter);
        setTypeFilter(to.typeFilter);
        if (!to.robot) setSelected(null);
        else if (to.robot !== selectedId.current) setWantedRobot(to.robot);
      }
      if (to.view === "builder") {
        setTurns(to.turns);
        setOffsets(to.offsets ?? {});
        const now = shown.current.assembly;
        const types = new Set([
          ...Object.keys(now),
          ...Object.keys(to.assembly),
        ]) as Set<PartType>;
        if ([...types].some((t) => now[t]?.id !== to.assembly[t])) {
          void Promise.all(
            Object.entries(to.assembly).map(
              async ([type, id]) => [type, await findPart(id, [])] as const,
            ),
          ).then((found) => {
            setAssembly(
              Object.fromEntries(found.filter(([, p]) => p)) as AssemblyParts,
            );
          });
        }
      }
    };
    window.addEventListener("popstate", follow);
    return () => window.removeEventListener("popstate", follow);
  }, []);
  const selectedId = useRef<string | null>(null);
  selectedId.current = selected?.id ?? null;

  const [copied, setCopied] = useState("");
  const copyLink = () => {
    navigator.clipboard
      .writeText(window.location.href)
      .then(() => setCopied("Link copied"))
      .catch(() => setCopied("The browser did not copy the link"));
  };
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(""), 2500);
    return () => clearTimeout(timer);
  }, [copied]);

  const loadBrands = useCallback(() => {
    const token = ++brandsReq.current;
    fetchCategories()
      .then((brands) => {
        if (token !== brandsReq.current) return;
        setBrandsError(null);
        setCategories(brands);
      })
      .catch((e) => {
        if (token === brandsReq.current) setBrandsError(reason(e));
      });
  }, []);
  useEffect(loadBrands, [loadBrands]);

  // The filters of the panel that fit the type tab. As text, so that nothing is loaded
  // again when the filter is the same, such as after the brands have come.
  const wanted = JSON.stringify({
    ...buildRobotFilter(formFor(filter, typeFilter, categories)),
    ...(typeFilter && { type: typeFilter }),
  });
  // What the list is loaded for: a changed search text only after a pause, the rest at once.
  const [asked, setAsked] = useState(wanted);
  if (wanted !== asked && withoutSearch(wanted) !== withoutSearch(asked))
    setAsked(wanted);
  useEffect(() => {
    if (wanted === asked) return;
    const timer = setTimeout(() => setAsked(wanted), SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [wanted, asked]);
  const effectiveFilter = useMemo<RobotFilter>(
    () => JSON.parse(asked),
    [asked],
  );

  // The profiles that some part has a result for: only those can be filtered by (#324).
  const [profiles, setProfiles] = useState<string[]>([]);
  const loadPage = useCallback(
    (offset: number) => {
      const token = ++listReq.current;
      filterRobotsPage(effectiveFilter, offset, PAGE_SIZE)
        .then(({ items, total: count }) => {
          if (token !== listReq.current) return;
          setError(null);
          setList((old) => ({
            robots: offset ? [...old.robots, ...items] : items,
            total: count,
            foundWith: effectiveFilter,
          }));
          setCatalogSize((size) => Math.max(size, count));
          setProfiles((known) => {
            const found = testedProfiles(items, known);
            return found.length === known.length ? known : found;
          });
        })
        .catch((e) => {
          if (token === listReq.current) setError(reason(e));
        });
    },
    [effectiveFilter],
  );

  // The first page, again whenever the filter changes.
  useEffect(() => loadPage(0), [loadPage]);

  // Not while the list is still the one of the last filter.
  const loadMore = useCallback(() => {
    if (foundWith === effectiveFilter) loadPage(robots.length);
  }, [loadPage, robots.length, foundWith, effectiveFilter]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem("rdsa-theme", theme);
    } catch {
      /* ignore */
    }
  }, [theme]);

  const themeToggle = () => setTheme((t) => (t === "dark" ? "light" : "dark"));
  const closeRobot = useCallback(() => setSelected(null), []);

  const changeAssembly = (parts: AssemblyParts) => {
    if (parts.arm?.id !== assembly.arm?.id) assemblyPose.current = null;
    setAssembly(parts);
  };
  const putInAssembly = (arm: RobotConfig) => {
    changeAssembly({ ...assembly, arm });
    setSelected(null);
    setView("builder");
  };

  if (view === "start") {
    return (
      <StartScreen
        onBegin={() => setView("catalog")}
        onBuild={() => setView("builder")}
        onDesign={() => setView("designer")}
        draft={designerDraft()}
        theme={theme}
        onThemeToggle={themeToggle}
        robotCount={catalogSize}
      />
    );
  }

  return (
    <div className="app">
      <header className="app-header">
        <h1>
          <button
            type="button"
            className="home-button"
            onClick={() => setView("start")}
            aria-label="Home"
          >
            <Logo theme={theme} />
          </button>
        </h1>
        <nav className="segmented" aria-label="Pages">
          <button
            type="button"
            aria-current={view === "catalog" ? "page" : undefined}
            onClick={() => setView("catalog")}
          >
            Catalog
          </button>
          <button
            type="button"
            aria-current={view === "builder" ? "page" : undefined}
            onClick={() => setView("builder")}
          >
            <span className="nav-long">Assembly</span> Builder
          </button>
          <button
            type="button"
            aria-current={view === "designer" ? "page" : undefined}
            onClick={() => setView("designer")}
          >
            <span className="nav-long">Robot</span> Designer
          </button>
          <button
            type="button"
            aria-current={view === "doctor" ? "page" : undefined}
            onClick={() => setView("doctor")}
          >
            Robot Doctor
          </button>
          <button
            type="button"
            aria-current={view === "workcell" ? "page" : undefined}
            onClick={() => setView("workcell")}
          >
            Workcell
          </button>
          <button
            type="button"
            aria-current={view === "track" ? "page" : undefined}
            onClick={() => setView("track")}
          >
            <span className="nav-long">Recorded</span> Path
          </button>
        </nav>
        <div className="header-tools">
          <button
            type="button"
            className="button small"
            onClick={copyLink}
            title="Copy the address of this page"
          >
            <Link aria-hidden /> Copy link
          </button>
          <span className="copied" role="status">
            {copied}
          </span>
          <ThemeToggle theme={theme} onToggle={themeToggle} />
        </div>
      </header>

      {view === "designer" ? (
        <Designer compare={compare} onCompare={setCompare} />
      ) : view === "doctor" ? (
        <DoctorView />
      ) : view === "workcell" ? (
        <Workcell />
      ) : view === "track" ? (
        <TrackView />
      ) : view === "builder" ? (
        <Builder
          parts={assembly}
          onChange={changeAssembly}
          savedPose={assemblyPose}
          turns={turns}
          onTurnsChange={setTurns}
          offsets={offsets}
          onOffsetsChange={setOffsets}
          brands={categories}
        />
      ) : (
        <div className="catalog">
          <FilterPanel
            categories={categories}
            brandsFailed={!!brandsError}
            type={typeFilter}
            form={filter}
            onChange={setFilter}
            task={taskForm}
            onTaskChange={setTaskForm}
            profiles={profiles}
          />
          <main>
            <div
              className="segmented"
              role="tablist"
              aria-label="Component type"
            >
              {TYPE_TABS.map((t) => (
                <button
                  key={t.value}
                  type="button"
                  role="tab"
                  aria-selected={typeFilter === t.value}
                  onClick={() => setTypeFilter(t.value)}
                >
                  {t.label}
                </button>
              ))}
            </div>
            {brandsError && !error && (
              <div className="notice" role="alert">
                <p>
                  The brands could not be loaded, so you cannot filter by brand.{" "}
                  {brandsError}
                </p>
                <button type="button" className="button" onClick={loadBrands}>
                  Load the brands again
                </button>
              </div>
            )}
            {error ? (
              <div className="notice" role="alert">
                <p>The catalog could not be loaded. {error}</p>
                <button
                  type="button"
                  className="button"
                  onClick={() => {
                    if (brandsError) loadBrands();
                    loadPage(0);
                  }}
                >
                  Try again
                </button>
              </div>
            ) : task && (typeFilter === "" || typeFilter === "arm") ? (
              screen ? (
                <TaskResults screen={screen} robots={armsById} onSelect={setSelected} />
              ) : (
                <p className="pose-note" role="status">
                  {armsError ? `The arms could not be loaded. ${armsError}` : "Screening the arms…"}
                </p>
              )
            ) : (
              <RobotGrid
                robots={robots}
                selectedId={selected?.id ?? null}
                onSelect={(id) =>
                  setSelected(robots.find((r) => r.id === id) ?? null)
                }
                total={total}
                onLoadMore={loadMore}
                searching={foundWith !== effectiveFilter}
              />
            )}
          </main>
        </div>
      )}

      {selected && (
        <RobotView
          key={selected.id}
          robot={selected}
          onClose={closeRobot}
          onUseInAssembly={putInAssembly}
        />
      )}
    </div>
  );
}

/** The Robot Designer draft still in this tab, for the start screen's Resume (#332). */
function designerDraft(): { name: string; unsaved: boolean } | null {
  const draft = loadDraft();
  if (!draft) return null;
  return { name: draft.definition.name || draft.definition.id, unsaved: draft.baseline !== JSON.stringify(draft.definition) };
}
