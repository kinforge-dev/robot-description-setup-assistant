import { useEffect, useState } from "react";

const STEP_MS = 130;

interface IntroProps {
  onDone: () => void;
  robotCount?: number; // 0 until the catalog has loaded
  failed?: boolean;
}

/** The name, and how far the catalog really is. Nothing else is checked at the start. */
function buildLines({ robotCount, failed }: IntroProps): string[] {
  const catalog = robotCount
    ? `→ ${robotCount} robots, grippers and bases`
    : failed
      ? "→ the catalog could not be loaded"
      : "→ loading the catalog…";
  return ["$ rdsa --init", "", "robot description setup assistant", "", catalog];
}

/** Plays for a fixed time, however long the catalog takes. */
export function Intro(props: IntroProps) {
  const { onDone } = props;
  const LINES = buildLines(props);
  const lineCount = LINES.length;
  const [shown, setShown] = useState(0);
  const [leaving, setLeaving] = useState(false);

  useEffect(() => {
    const reduce =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduce) {
      onDone();
      return;
    }
    if (shown < lineCount) {
      const t = setTimeout(() => setShown((n) => n + 1), STEP_MS);
      return () => clearTimeout(t);
    }
    const t1 = setTimeout(() => setLeaving(true), 520);
    const t2 = setTimeout(onDone, 940);
    return () => {
      clearTimeout(t1);
      clearTimeout(t2);
    };
  }, [shown, lineCount, onDone]);

  return (
    <div className={`intro${leaving ? " intro-leaving" : ""}`} role="presentation">
      <pre className="intro-code">
        {LINES.slice(0, shown).map((line, i) => (
          <span className="intro-line" key={i}>
            {line || " "}
          </span>
        ))}
        {shown < LINES.length && <span className="intro-cursor">▋</span>}
      </pre>
    </div>
  );
}
