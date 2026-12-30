import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DEFAULT_SOURCE } from "../liveJoints";
import { LiveSwitch } from "../LiveSwitch";

function show(on = true) {
  const onToggle = vi.fn();
  const onSource = vi.fn();
  render(
    <LiveSwitch
      on={on}
      source={DEFAULT_SOURCE}
      topics={["/joint_states", "/cell_a/joint_states"]}
      onToggle={onToggle}
      onSource={onSource}
    />,
  );
  return { onToggle, onSource };
}

describe("LiveSwitch (#205)", () => {
  it("switches Live on, and shows the topic only then", () => {
    const { onToggle } = show(false);
    expect(screen.queryByLabelText("Topic")).toBeNull();
    fireEvent.click(screen.getByLabelText("Live (ROS)"));
    expect(onToggle).toHaveBeenCalledWith(true);
  });

  it("follows a topic once it is typed, with the slash in front", () => {
    const { onSource } = show();
    const topic = screen.getByLabelText("Topic");
    fireEvent.change(topic, { target: { value: "cell_a/joint_states" } });
    expect(onSource).not.toHaveBeenCalled(); // not for each letter
    fireEvent.keyDown(topic, { key: "Enter" });
    expect(onSource).toHaveBeenCalledWith({ ...DEFAULT_SOURCE, topic: "/cell_a/joint_states" });
    expect(topic).toHaveValue("/cell_a/joint_states");
  });

  it("goes back to the default topic when it is emptied", () => {
    const { onSource } = show();
    const topic = screen.getByLabelText("Topic");
    fireEvent.change(topic, { target: { value: "  " } });
    fireEvent.blur(topic);
    expect(topic).toHaveValue(DEFAULT_SOURCE.topic);
    expect(onSource).not.toHaveBeenCalled(); // it is the one in use
  });

  it("offers the topics that ROS has, and takes a joint prefix", () => {
    const { onSource } = show();
    const options = Array.from(document.querySelectorAll("datalist option"), (o) =>
      o.getAttribute("value"),
    );
    expect(options).toEqual(["/joint_states", "/cell_a/joint_states"]);
    fireEvent.change(screen.getByLabelText("Joint prefix"), { target: { value: " cell_a_ " } });
    expect(onSource).toHaveBeenCalledWith({ ...DEFAULT_SOURCE, prefix: "cell_a_" });
  });
});
