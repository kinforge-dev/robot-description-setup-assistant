"""Relay ROS /joint_states to the web layer via rclpy.

rclpy is imported lazily inside start() so that importing this module (and
running static-mode code) never requires a ROS environment.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Callable


class JointStateRelay:
    """Keeps the last position of every joint, and when it came."""

    def __init__(
        self, topic: str = "/joint_states", clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.topic = topic
        self._clock = clock
        # Per joint, because an arm and its gripper often publish in turn.
        self._samples: dict[str, tuple[float, float]] = {}  # position, time it came
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._node = None
        self._executor = None
        self._thread: threading.Thread | None = None
        self._started = False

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
        from sensor_msgs.msg import JointState

        if not rclpy.ok():
            rclpy.init()
        self._node = rclpy.create_node("rdsa_joint_relay")
        self._node.create_subscription(JointState, self.topic, self.receive, 10)
        self._executor = SingleThreadedExecutor()
        self._executor.add_node(self._node)
        self._thread = threading.Thread(target=self._executor.spin, daemon=True)
        self._thread.start()

    def receive(self, message) -> None:
        """Take a sensor_msgs/JointState. It may lack positions."""
        now = self._clock()
        with self._lock:
            for name, position in zip(message.name, message.position):
                if math.isfinite(position):  # JSON has no NaN
                    self._samples[name] = (float(position), now)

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
