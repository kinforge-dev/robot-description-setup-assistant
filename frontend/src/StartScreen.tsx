import { useRef } from "react";
import robotsDark from "../resources/start-robots-dark.mp4";
import robotsLight from "../resources/start-robots-light.mp4";
import robots from "../resources/start-robots.webp";
import { Logo } from "./Logo";
import { BASE, HOSTED, REPOSITORY, VERSION } from "./site";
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
        <ol className="start-steps" aria-label="How it goes">
          <li>Pick an arm, a gripper and a base</li>
          <li>Look at the assembly in 3D</li>
          <li>
            Download its package, build it, and <code>ros2 launch</code> it in RViz
          </li>
        </ol>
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
