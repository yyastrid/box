"""R5 的盒子级独立功能检查（移植自 Shuxiao Ma 并适配 BoxAgent）。"""
from __future__ import annotations

import queue

import pytest

from box import contracts as C
from box.stubs import InMemoryBus, spec_plan
from box.world import World, default_bid
from g3.box_agent import BoxAgent
from g3.main import main
from g3.verifier import E_GOAL_MISMATCH, verify_delivery, verify_goal


def test_goal_verification_observes_events():
    world = World(C.load_scene())
    goal = [{"waited_min_s": 3}, {"told_user": True}]
    assert not verify_goal(world, "box_a", goal)["ok"]
    world.idle("box_a", 3)
    world.say("box_a", "done")
    assert verify_goal(world, "box_a", goal)["ok"]
    assert not verify_delivery(world, {"object": "missing", "to": "lab_a"})["ok"]


def test_stub_cli_dispatches_and_logs_the_default_task(tmp_path):
    out = tmp_path / "messages.json"
    assert main(["--robot", "box_b", "--verify-result", "--out", str(out)]) == 0
    messages = [message for message in C.read_json(out) if message["task_id"] == "t2"]
    assert [message["type"] for message in messages] == ["TASK", "BID", "CLAIM", "RESULT"]
    assert messages[-1]["payload"]["state"]["objects"] == {"cup": "central"}


@pytest.mark.parametrize(
    "verify,destination,ok",
    [
        (False, "meeting", True),
        (True, "meeting", False),
        (True, "lab_a", True),
    ],
)
def test_box_final_goal(verify: bool, destination: str, ok: bool):
    scene = C.load_scene()
    task = C.load_subtasks()[0]

    def planner(instruction, robot_id, skills, snapshot):
        steps = spec_plan({"object": "red_box", "to": destination}, snapshot)
        return {"feasible": True, "steps": steps, "reason": "R5 controlled plan"}

    bus = InMemoryBus()
    central = bus.endpoint("central")
    results: "queue.Queue[dict]" = queue.Queue()
    central.on_message(lambda m: results.put(m) if m["type"] == "RESULT" else None)
    box = BoxAgent(
        robot_id="box_a",
        world=World(scene),
        planner=planner,
        transport=bus.endpoint("box_a"),
        bidder=default_bid,
        skills_dirs=[C.ROOT / "skills"],
        peers=["box_a"],
        heartbeat_s=0.2,
        bid_timeout_s=0.3,
        verify_result=verify,
    )
    try:
        box.start()
        central.send(
            C.make_message(
                "TASK",
                "central",
                "*",
                task["task_id"],
                {"subtask": task, "scene": scene},
            )
        )
        result = results.get(timeout=15)["payload"]
        assert result["ok"] is ok
        assert result["error_code"] == (None if ok else E_GOAL_MISMATCH)
        assert result["state"]["objects"]["red_box"] == destination
    finally:
        box.stop()
        bus.close()
