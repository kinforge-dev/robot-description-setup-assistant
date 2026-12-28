"""The relay of /joint_states, with a clock that the test moves."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from rdsa.live import JointStateRelay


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
