import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchCategories,
  filterRobotsPage,
  type CategoryInfo,
  type PartType,
  type RobotConfig,
  type RobotFilter,
} from "./api";
import { Builder, type AssemblyParts } from "./Builder";
import { FilterPanel } from "./FilterPanel";
import { Intro } from "./Intro";
import { Logo } from "./Logo";
import type { SavedPose } from "./pose";
import { buildRobotFilter, EMPTY_FORM, formFor, type FilterForm } from "./robotFilter";
import { RobotGrid } from "./RobotGrid";
import { RobotView } from "./RobotView";
import { StartScreen } from "./StartScreen";
import { ThemeToggle, type Theme } from "./ThemeToggle";

const PAGE_SIZE = 48;

const TYPE_TABS: { value: PartType | ""; label: string }[] = [
  { value: "", label: "All" },
  { value: "arm", label: "Arms" },
  { value: "end_effector", label: "End-effectors" },
  { value: "base", label: "Bases" },
];

type View = "start" | "catalog" | "builder";

function initialTheme(): Theme {
  try {
    return localStorage.getItem("rdsa-theme") === "dark" ? "dark" : "light";
  } catch {
    return "light";
  }
}

function introPending(): boolean {
  // Plays on every load. The flag only lets tests opt out.
  try {
    return sessionStorage.getItem("rdsa-skip-intro") !== "1";
  } catch {
    return true;
  }
}

export function App() {
  const [{ robots, total, foundWith }, setList] = useState<{
    robots: RobotConfig[];
    total: number;
    foundWith: RobotFilter | null;
  }>({ robots: [], total: 0, foundWith: null });
  // Of the whole catalog, for the intro and the start screen.
  const [catalogSize, setCatalogSize] = useState(0);
  const [filter, setFilter] = useState<FilterForm>(EMPTY_FORM);
  const [typeFilter, setTypeFilter] = useState<PartType | "">("");
  const listReq = useRef(0);
  const [categories, setCategories] = useState<CategoryInfo[]>([]);
  const brandsReq = useRef(0);
  // Apart from each other: without the brands, the list still works.
  const [brandsError, setBrandsError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<RobotConfig | null>(null);
  // Here, and not in the builder, so that a look at the catalog does not lose them.
  const [assembly, setAssembly] = useState<AssemblyParts>({});
  const assemblyPose = useRef<SavedPose | null>(null);
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const [showIntro, setShowIntro] = useState(introPending);
  const [view, setView] = useState<View>("start");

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
  const endIntro = useCallback(() => setShowIntro(false), []);

  const changeAssembly = (parts: AssemblyParts) => {
    if (parts.arm?.id !== assembly.arm?.id) assemblyPose.current = null;
    setAssembly(parts);
  };
  const putInAssembly = (arm: RobotConfig) => {
    changeAssembly({ ...assembly, arm });
    setSelected(null);
    setView("builder");
  };

  if (showIntro) {
    return <Intro onDone={endIntro} robotCount={catalogSize} failed={!!error} />;
  }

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
