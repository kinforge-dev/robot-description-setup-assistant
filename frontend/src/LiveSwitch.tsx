import { useId, useState } from "react";
import { DEFAULT_SOURCE, type LiveSource } from "./liveJoints";

interface LiveSwitchProps {
  on: boolean;
  source: LiveSource;
  topics: string[]; // to choose from
  onToggle: (on: boolean) => void;
  onSource: (source: LiveSource) => void;
}

/** Switches the live joints on, and says which ones. */
export function LiveSwitch({ on, source, topics, onToggle, onSource }: LiveSwitchProps) {
  // Taken over when it is complete, because every change is a new connection.
  const [topic, setTopic] = useState(source.topic);
  const list = useId();
  const follow = () => {
    const name = topic.trim() || DEFAULT_SOURCE.topic;
    const full = name.startsWith("/") ? name : `/${name}`;
    setTopic(full);
    if (full !== source.topic) onSource({ ...source, topic: full });
  };
  return (
    <div className="live-source">
      <label className="switch">
        <input type="checkbox" checked={on} onChange={(e) => onToggle(e.target.checked)} />
        Live (ROS)
      </label>
      {on && (
        <>
          <label>
            Topic
            <input
              list={list}
              value={topic}
              spellCheck={false}
              onChange={(e) => setTopic(e.target.value)}
              onBlur={follow}
              onKeyDown={(e) => e.key === "Enter" && follow()}
            />
          </label>
          <datalist id={list}>
            {topics.map((name) => (
              <option key={name} value={name} />
            ))}
          </datalist>
          <label>
            Joint prefix
            <input
              placeholder="None"
              title="What ROS puts before the joint names, such as cell_a_"
              value={source.prefix}
              spellCheck={false}
              onChange={(e) => onSource({ ...source, prefix: e.target.value.trim() })}
            />
          </label>
        </>
      )}
    </div>
  );
}
