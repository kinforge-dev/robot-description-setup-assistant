import robots from "../resources/start-robots.webp";
import { Logo } from "./Logo";
import { BASE, HOSTED, RELEASE_URL, REPOSITORY, VERSION } from "./site";
import { ThemeToggle, type Theme } from "./ThemeToggle";

interface StartScreenProps {
  onBegin: () => void;
  onBuild: () => void;
  theme: Theme;
  onThemeToggle: () => void;
  robotCount?: number;
}

export function StartScreen({
  onBegin,
  onBuild,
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
        <div className="button-row">
          <button type="button" className="button primary" onClick={onBegin}>
            Browse robots
          </button>
          <button type="button" className="button" onClick={onBuild}>
            Build an assembly
          </button>
        </div>
        {HOSTED && (
          <p className="start-source">
            <a href={REPOSITORY}>Source code and limits on GitHub</a>.{" "}
            <a href={`${BASE}licenses.html`}>Licenses of the robot models</a>. Not affiliated
            with any robot manufacturer.
          </p>
        )}
        <p className="start-version">
          <a href={RELEASE_URL}>Version {VERSION}</a>
        </p>
      </div>
      <img className="start-robots" src={robots} alt="" />
    </div>
  );
}
