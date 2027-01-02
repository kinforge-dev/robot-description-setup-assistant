import { CircleHelp, Info } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import robotsDark from "../resources/start-robots-dark.mp4";
import robotsLight from "../resources/start-robots-light.mp4";
import robots from "../resources/start-robots.webp";
import { Logo } from "./Logo";
import { Capabilities, StartPaths } from "./StartGuide";
import { BASE, HOSTED, REPOSITORY, VERSION } from "./site";
import { ThemeToggle, type Theme } from "./ThemeToggle";

interface StartScreenProps {
  onBegin: () => void;
  onBuild: () => void;
  /** Open the Robot Designer (#332). */
  onDesign?: () => void;
  /** A Robot Designer draft still in this tab. */
  draft?: { name: string; unsaved: boolean } | null;
  theme: Theme;
  onThemeToggle: () => void;
  robotCount?: number;
}

export function StartScreen({
  onBegin,
  onBuild,
  onDesign,
  draft,
  theme,
  onThemeToggle,
  robotCount,
}: StartScreenProps) {
  return (
    <div className="start-screen">
      <div className="start-actions">
        <ThemeToggle theme={theme} onToggle={onThemeToggle} />
      </div>
      <div className="start-text">
        <h1>
          <Logo theme={theme} className="start-logo" />
        </h1>
        <p>
          Look at {robotCount ? `${robotCount} robots, grippers and bases` : "robots"}{" "}
          in 3D, move their joints, and download each one as a ROS 2 package.
        </p>
        <StartPaths onBrowse={onBegin} onBuild={onBuild} onDesign={onDesign ?? onBuild} draft={draft} />
        <StartInfo
          items={[
            { id: "works", label: "What works here", icon: <CircleHelp aria-hidden />, content: <Capabilities /> },
            { id: "about", label: "About this " + (HOSTED ? "website" : "app"), icon: <Info aria-hidden />, content: <About /> },
          ]}
        />
      </div>
      <StartRobots theme={theme} />
      <a
        className="start-version"
        href={`${REPOSITORY}/releases/tag/v${VERSION}`}
        title="What is new in this version"
      >
        Version {VERSION}
      </a>
    </div>
  );
}

/** What comes after the download, where the source and the licenses are. */
function About() {
  return (
    <>
      <p className="start-source">
        Then: <a href={`${REPOSITORY}/blob/master/docs/next-steps.md`}>MoveIt, simulation and other
        tools</a>.{" "}
        {HOSTED
          ? "This website has everything but Live, which follows a running robot over ROS: for that, run the app on your computer."
          : "This app runs on your computer, with ROS: Live follows a running robot."}
      </p>
      {HOSTED && (
        <p className="start-source">
          <a href={REPOSITORY}>Source code and limits on GitHub</a>.{" "}
          <a href={`${BASE}licenses.html`}>Licenses of the robot models</a>. The UR20 and UR30
          are only in the app on your computer: their license does not allow this website. Not
          affiliated with any robot manufacturer.
        </p>
      )}
    </>
  );
}

interface InfoItem {
  id: string;
  label: string;
  icon: ReactNode;
  content: ReactNode;
}

/**
 * Round icons that each open one block of information below them, by click or tap, so the
 * start screen shows only the ways in. One block is open at a time; Escape closes it.
 */
function StartInfo({ items }: { items: InfoItem[] }) {
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setOpen(null);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  const shown = items.find((item) => item.id === open);
  return (
    <div className="start-info">
      <div className="start-info-icons">
        {items.map((item) => (
          <button
            key={item.id}
            type="button"
            className="button icon start-info-icon"
            aria-label={item.label}
            title={item.label}
            aria-expanded={open === item.id}
            aria-controls={`start-info-${item.id}`}
            onClick={() => setOpen(open === item.id ? null : item.id)}
          >
            {item.icon}
          </button>
        ))}
      </div>
      {shown && (
        <div className="start-info-panel" id={`start-info-${shown.id}`}>
          {shown.content}
        </div>
      )}
    </div>
  );
}

/**
 * The letters R, D, S and A are drawn, then the robots bend into them, once.
 * start-animation/ makes the videos. Without motion only the last frame shows.
 */
function StartRobots({ theme }: { theme: Theme }) {
  // Once it has played, a change of the theme shows the end of the other video.
  const ended = useRef(false);
  if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
    return <img className="start-robots" src={robots} alt="" />;
  }
  return (
    <video
      className="start-robots start-robots-video"
      src={theme === "dark" ? robotsDark : robotsLight}
      width={900}
      height={650}
      autoPlay
      muted
      playsInline
      aria-hidden="true"
      onEnded={() => (ended.current = true)}
      onLoadedMetadata={(event) => {
        if (!ended.current) return;
        const video = event.currentTarget;
        video.pause();
        video.currentTime = video.duration;
      }}
    />
  );
}
