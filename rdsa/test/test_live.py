"""The relay of /joint_states, with a clock that the test moves."""
import json
import threading
import time
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from rdsa.live import MOST_TOPICS, JointStateRelay, Relays


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def relay(clock):
    return JointStateRelay(clock=clock)


def message(**joints):
    return SimpleNamespace(name=list(joints), position=list(joints.values()))


def test_it_is_empty_at_first(relay):
    assert relay.latest() == {"joints": {}, "ages": {}}


def test_a_sample_gets_old_and_new_again(relay, clock):
    relay.receive(message(a=0.5))
    assert relay.latest() == {"joints": {"a": 0.5}, "ages": {"a": 0}}
    clock.now += 7
    assert relay.latest()["ages"] == {"a": 7}
    assert relay.latest()["ages"] == {"a": 7}  # asking again is not a new sample
    relay.receive(message(a=0.5))  # a robot that stands still is as live as one that moves
    assert relay.latest() == {"joints": {"a": 0.5}, "ages": {"a": 0}}


def test_each_joint_has_its_own_age(relay, clock):
    """An arm and its gripper often publish in turn. One of them can stop alone."""
    relay.receive(message(arm=1.0))
    clock.now += 3
    relay.receive(message(finger=0.1))
    latest = relay.latest()
    assert latest["joints"] == {"arm": 1.0, "finger": 0.1}
    assert latest["ages"] == {"arm": 3, "finger": 0}


def test_values_that_are_no_position_are_left_out(relay):
    relay.receive(SimpleNamespace(name=["a", "b", "c"], position=[float("nan"), 0.5]))
    assert relay.latest()["joints"] == {"b": 0.5}
    json.dumps(relay.latest(), allow_nan=False)


def test_a_failed_start_can_be_tried_again(relay, monkeypatch):
    rclpy = pytest.importorskip("rclpy")
    create = rclpy.create_node
    monkeypatch.setattr(rclpy, "create_node", lambda name: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        relay.start()
    monkeypatch.setattr(rclpy, "create_node", create)
    relay.start()
    relay.stop()


def test_it_gets_what_ros_publishes(monkeypatch):
    rclpy = pytest.importorskip("rclpy")
    from sensor_msgs.msg import JointState

    relay = JointStateRelay(f"/rdsa_test_{threading.get_ident()}")
    relay.start()
    node = rclpy.create_node("rdsa_test_publisher")
    publisher = node.create_publisher(JointState, relay.topic, 10)
    end = time.monotonic() + 10
    while not relay.latest()["joints"] and time.monotonic() < end:
        publisher.publish(JointState(name=["a"], position=[0.25]))
        time.sleep(0.05)
    node.destroy_node()
    relay.stop()
    assert relay.latest()["joints"] == {"a": 0.25}


def test_a_relay_starts_for_the_first_viewer_and_stops_after_the_last():
    log = []

    class Relay:
        def __init__(self, topic):
            self.topic = topic

        def start(self):
            log.append(f"start {self.topic}")
            if self.topic == "/bad":
                raise RuntimeError("no such topic")

        def stop(self):
            log.append(f"stop {self.topic}")

    relays = Relays(Relay)
    with relays.follow("/a") as one, relays.follow("/a") as two:
        assert one is two
        with relays.follow("/b") as other:
            assert other is not one
        assert log[-1] == "stop /b" and "stop /a" not in log
    assert log[-1] == "stop /a"
    with relays.follow("/a") as again:
        assert again is not one  # it knows nothing of the time before
    for _ in range(2):
        with pytest.raises(RuntimeError), relays.follow("/bad"):
            pass


def test_the_description_is_the_one_next_to_the_joints():
    assert JointStateRelay().description_topic == "/robot_description"
    assert JointStateRelay("/cell_a/joint_states").description_topic == "/cell_a/robot_description"


def test_two_robots_in_ros_stay_apart():
    rclpy = pytest.importorskip("rclpy")
    from rclpy.qos import DurabilityPolicy, QoSProfile
    from sensor_msgs.msg import JointState
    from std_msgs.msg import String

    space = f"/rdsa_test_{threading.get_ident()}"
    cells = {f"{space}/a": 0.25, f"{space}/b": 0.75}
    once = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    relays = Relays()
    with (relays.follow(f"{space}/a/joint_states") as a,
          relays.follow(f"{space}/b/joint_states") as b):
        node = rclpy.create_node("rdsa_test_cells")
        joints = {node.create_publisher(JointState, f"{cell}/joint_states", 10): value
                  for cell, value in cells.items()}
        robot = node.create_publisher(String, f"{space}/a/robot_description", once)
        robot.publish(String(data="<robot/>"))

        def wait_for(condition):
            end = time.monotonic() + 10
            while not condition() and time.monotonic() < end:
                for publisher, value in joints.items():
                    publisher.publish(JointState(name=["joint_1"], position=[value]))
                time.sleep(0.05)
            assert condition()

        wait_for(lambda: a.latest()["joints"] and b.latest()["joints"] and a.description()
                 and {f"{cell}/joint_states" for cell in cells} <= set(a.topics()))
        assert a.latest()["joints"] == {"joint_1": 0.25}
        assert b.latest()["joints"] == {"joint_1": 0.75}
        assert a.description() == "<robot/>" and b.description() is None
        assert {f"{cell}/joint_states" for cell in cells} <= set(a.topics())
        # A robot that is gone says nothing about the joints that come now.
        node.destroy_publisher(robot)
        wait_for(lambda: a.description() is None)
        node.destroy_node()


def test_only_so_many_topics_are_followed_at_once():
    class Relay:
        def __init__(self, topic):
            self.topic = topic

        def start(self):
            pass

        def stop(self):
            pass

    relays = Relays(Relay)
    with ExitStack() as stack:
        for n in range(MOST_TOPICS):
            stack.enter_context(relays.follow(f"/t{n}/joint_states"))
        with relays.follow("/t0/joint_states"):  # one more viewer of a topic is fine
            pass
        with pytest.raises(RuntimeError, match="already following"):
            with relays.follow("/another/joint_states"):
                pass
    with relays.follow("/another/joint_states"):
        pass


def test_the_server_never_waits_for_the_ros_graph(monkeypatch):
    """Topics and publishers are asked in the thread of the relay, not when the page asks."""
    pytest.importorskip("rclpy")
    relay = JointStateRelay(f"/rdsa_graph_{threading.get_ident()}/joint_states")
    relay.start()
    try:
        def slow(*_):
            raise AssertionError("asked on the caller's thread")
        monkeypatch.setattr(relay._node, "get_topic_names_and_types", slow)
        monkeypatch.setattr(relay._node, "count_publishers", slow)
        assert isinstance(relay.topics(), list)
        assert relay.description() is None
    finally:
        monkeypatch.undo()
        relay.stop()
