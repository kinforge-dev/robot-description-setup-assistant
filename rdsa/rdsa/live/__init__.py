"""Relay the joint states of ROS to the web layer via rclpy. It only listens.

rclpy is imported lazily inside start() so that importing this module (and
running static-mode code) never requires a ROS environment.
"""
from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

TOPIC = "/joint_states"
MOST_TOPICS = 8  # followed at the same time, each with a node of its own
GRAPH_SECONDS = 0.5  # how often a relay asks ROS which topics and publishers there are


class JointStateRelay:
    """Keeps the last position of every joint of one topic, and when it came.

    Also the robot description next to it, such as /cell_a/robot_description for
    /cell_a/joint_states. It is the only evidence of which robot the joints belong to: many
    robots call them joint_1 to joint_6.
    """

    def __init__(
        self, topic: str = TOPIC, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.topic = topic
        self.description_topic = f"{topic.rpartition('/')[0]}/robot_description"
        self._clock = clock
        # Per joint, because an arm and its gripper often publish in turn.
        self._samples: dict[str, tuple[float, float]] = {}  # position, time it came
        self._description: str | None = None
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        # rclpy is imported only when a relay starts, so these have no type of rclpy here.
        self._node: Any = None
        self._executor: Any = None
        self._thread: threading.Thread | None = None
        self._started = False
        # Asked in the thread of the relay, so that a slow ROS graph never holds up the server.
        self._topics: list[str] = []
        self._described = False  # whether somebody publishes the description

    def start(self) -> None:
        # Double-checked locking: concurrent first WebSocket connections must not
        # each create a duplicate rclpy node/executor.
        if self._started:
            return
        with self._start_lock:
            if self._started:
                return
            try:
                self._subscribe()
            except BaseException:
                self.stop()  # the next start begins anew
                raise
            self._started = True

    def _subscribe(self) -> None:
        import rclpy
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.qos import DurabilityPolicy, QoSProfile
        from sensor_msgs.msg import JointState
        from std_msgs.msg import String

        if not rclpy.ok():
            rclpy.init()
        # One name per topic: two nodes of one name confuse ros2 node info and ros2 param.
        suffix = "".join(c if c.isalnum() else "_" for c in self.topic.strip("/")) or "root"
        self._node = node = rclpy.create_node(f"rdsa_joint_relay_{suffix}"[:200])
        node.create_subscription(JointState, self.topic, self.receive, 10)
        # robot_state_publisher sends it only once, also to those who come later.
        once = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        node.create_subscription(String, self.description_topic, self.receive_description, once)
        self._read_graph()
        node.create_timer(GRAPH_SECONDS, self._read_graph)
        self._executor = executor = SingleThreadedExecutor()
        executor.add_node(node)
        self._thread = threading.Thread(target=executor.spin, daemon=True)
        self._thread.start()

    def receive(self, message) -> None:
        """Take a sensor_msgs/JointState. It may lack positions."""
        now = self._clock()
        with self._lock:
            for name, position in zip(message.name, message.position, strict=False):
                if math.isfinite(position):  # JSON has no NaN
                    self._samples[name] = (float(position), now)

    def receive_description(self, message) -> None:
        """Take a std_msgs/String with a URDF."""
        with self._lock:
            self._description = message.data
            self._described = True  # it came, so somebody publishes it

    def _read_graph(self) -> None:
        node = self._node
        if node is None:
            return
        topics = sorted(name for name, types in node.get_topic_names_and_types()
                        if "sensor_msgs/msg/JointState" in types)
        described = bool(node.count_publishers(self.description_topic))
        with self._lock:
            self._topics = topics
            self._described = described
            if not described:
                self._description = None

    def description(self) -> str | None:
        """The URDF next to the joints. None as soon as nobody publishes it any more."""
        with self._lock:
            return self._description if self._described else None

    def topics(self) -> list[str]:
        """All topics with joint states that ROS knows now."""
        with self._lock:
            return list(self._topics)

    def latest(self) -> dict[str, dict[str, float]]:
        """The position of each joint, and the seconds since ROS delivered it."""
        now = self._clock()
        with self._lock:
            samples = dict(self._samples)
        return {
            "joints": {name: position for name, (position, _) in samples.items()},
            "ages": {name: round(max(now - came, 0), 1) for name, (_, came) in samples.items()},
        }

    def stop(self) -> None:
        if self._executor is not None:
            self._executor.shutdown()
        if self._node is not None:
            self._node.destroy_node()
        self._executor = self._node = None
        self._started = False
        with self._lock:
            self._topics, self._described = [], False


class Relays:
    """One relay per topic, for as long as somebody looks at it.

    So two viewers can follow two robots, and nobody sees what came before they looked.
    """

    def __init__(self, make: Callable[[str], JointStateRelay] = JointStateRelay) -> None:
        self._make = make
        self._open: dict[str, tuple[JointStateRelay, int]] = {}  # and the number of viewers
        self._lock = threading.Lock()

    @contextmanager
    def follow(self, topic: str) -> Iterator[JointStateRelay]:
        with self._lock:
            if topic not in self._open and len(self._open) >= MOST_TOPICS:
                raise RuntimeError(f"already following {MOST_TOPICS} topics; close a view first")
            relay, viewers = self._open.get(topic) or (self._make(topic), 0)
            relay.start()
            self._open[topic] = relay, viewers + 1
        try:
            yield relay
        finally:
            with self._lock:
                relay, viewers = self._open.pop(topic)
                if viewers > 1:
                    self._open[topic] = relay, viewers - 1
                else:
                    relay.stop()
