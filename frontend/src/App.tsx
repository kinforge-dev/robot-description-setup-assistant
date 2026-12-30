import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchCategories,
  filterRobotsPage,
  type CategoryInfo,
  type PartType,
  type RobotConfig,
  type RobotFilter,
} from "./api";
import { Builder, type AssemblyParts, type Turns } from "./Builder";
import { customParts, storageProblem } from "./customStore";
import { FilterPanel } from "./FilterPanel";
import { Logo } from "./Logo";
import type { SavedPose } from "./pose";
import { buildRobotFilter, formFor, type FilterForm } from "./robotFilter";
import { RobotGrid } from "./RobotGrid";
import { RobotView } from "./RobotView";
import { loadSession, saveSession, type View } from "./session";
import { StartScreen } from "./StartScreen";
import { ThemeToggle, type Theme } from "./ThemeToggle";

const PAGE_SIZE = 48;

const TYPE_TABS: { value: PartType | ""; label: string }[] = [
  { value: "", label: "All" },
  { value: "arm", label: "Arms" },
  { value: "end_effector", label: "End-effectors" },
  { value: "base", label: "Bases" },
];

function initialTheme(): Theme {
  try {
    return localStorage.getItem("rdsa-theme") === "dark" ? "dark" : "light";
  } catch {
    return "light";
  }
}

export function App() {
  // Where the user was before a reload of the page, in this tab.
  const [restored] = useState(loadSession);
  const [{ robots, total, foundWith }, setList] = useState<{
    robots: RobotConfig[];
    total: number;
    foundWith: RobotFilter | null;
  }>({ robots: [], total: 0, foundWith: null });
  // Of the whole catalog, for the start screen.
  const [catalogSize, setCatalogSize] = useState(0);
  const [filter, setFilter] = useState<FilterForm>(restored.filter);
  const [typeFilter, setTypeFilter] = useState<PartType | "">(restored.typeFilter);
  const listReq = useRef(0);
  const [categories, setCategories] = useState<CategoryInfo[]>([]);
  const brandsReq = useRef(0);
  // Apart from each other: without the brands, the list still works.
  const [brandsError, setBrandsError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<RobotConfig | null>(null);
  // Here, and not in the builder, so that a look at the catalog does not lose them.
  const [assembly, setAssembly] = useState<AssemblyParts>(restored.assembly);
  const [turns, setTurns] = useState<Turns>(restored.turns);
  const assemblyPose = useRef<SavedPose | null>(restored.pose);
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const [view, setView] = useState<View>(restored.view);

  // A custom part that this browser no longer has, removed in another tab, cannot be shown.
  useEffect(() => {
    if (!Object.values(restored.assembly).some((part) => part?.custom)) return;
    void customParts().then((own) => {
      // Storage that cannot be read now is no proof that the part is gone: keep it for later.
      if (storageProblem()) return;
      setAssembly((parts) => {
        const kept = Object.fromEntries(
          Object.entries(parts).filter(([, part]) => !part?.custom || own.has(part.id)),
        ) as AssemblyParts;
        return Object.keys(kept).length === Object.keys(parts).length ? parts : kept;
      });
    });
  }, [restored]);

  // Kept as it changes. The pose is only in a ref, so it is also kept as the page goes.
  useEffect(() => {
    const save = () =>
      saveSession({ view, filter, typeFilter, assembly, turns, pose: assemblyPose.current });
    save();
    window.addEventListener("pagehide", save);
    return () => window.removeEventListener("pagehide", save);
  }, [view, filter, typeFilter, assembly, turns]);

  const loadBrands = useCallback(() => {
    const token = ++brandsReq.current;
    fetchCategories()
      .then((brands) => {
        if (token !== brandsReq.current) return;
        setBrandsError(null);
        setCategories(brands);
      })
      .catch((e) => {
        if (token === brandsReq.current) setBrandsError(String(e));
      });
  }, []);
  useEffect(loadBrands, [loadBrands]);

  // The filters of the panel that fit the type tab. As text, so that nothing is loaded
  // again when the filter is the same, such as after the brands have come.
  const wanted = JSON.stringify({
    ...buildRobotFilter(formFor(filter, typeFilter, categories)),
    ...(typeFilter && { type: typeFilter }),
  });
  const effectiveFilter = useMemo<RobotFilter>(() => JSON.parse(wanted), [wanted]);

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
        })
        .catch((e) => {
          if (token === listReq.current) setError(String(e));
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
            Assembly Builder
          </button>
        </nav>
        <ThemeToggle theme={theme} onToggle={themeToggle} />
      </header>

      {view === "builder" ? (
        <Builder
          parts={assembly}
          onChange={changeAssembly}
          savedPose={assemblyPose}
          turns={turns}
          onTurnsChange={setTurns}
        />
      ) : (
        <div className="catalog">
          <FilterPanel
            categories={categories}
            brandsFailed={!!brandsError}
            type={typeFilter}
            form={filter}
            onChange={setFilter}
          />
          <main>
            <div className="segmented" role="tablist" aria-label="Component type">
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
            ) : (
              <RobotGrid
                robots={robots}
                selectedId={selected?.id ?? null}
                onSelect={(id) =>
                  setSelected(robots.find((r) => r.id === id) ?? null)
                }
                total={total}
                onLoadMore={loadMore}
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
