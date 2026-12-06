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
    assert messages[-1]["payload"]["verification"] == {"source": "spec", "ok": True, "missing": []}


def _box_result(task, planner, world, *, verify=True, bidder=default_bid):
    bus = InMemoryBus()
    central = bus.endpoint("central")
    results: "queue.Queue[dict]" = queue.Queue()
    central.on_message(lambda m: results.put(m) if m["type"] == "RESULT" else None)
    box = BoxAgent(
        robot_id="box_a",
        world=world,
        planner=planner,
        transport=bus.endpoint("box_a"),
        bidder=bidder,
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
                {"subtask": task, "scene": world.state()},
            )
        )
        return results.get(timeout=5)["payload"]
    finally:
        box.stop()
        bus.close()


@pytest.mark.parametrize("verify,goal_dest,spec_dest,destination,source,ok", [
    (False, None, "lab_a", "meeting", None, True),
    (True, None, "lab_a", "meeting", "spec", False),
    (True, None, "lab_a", "lab_a", "spec", True),
    (True, "meeting", "lab_a", "meeting", "goal", True),
    (True, "meeting", "lab_a", "lab_a", "goal", False),
    (True, "meeting", None, "meeting", "goal", True),
    (True, None, "meeting", "meeting", "spec", True),
    (True, None, None, "meeting", "instruction", False),
    (True, None, None, "lab_a", "instruction", True),
])
def test_box_final_goal(verify, goal_dest, spec_dest, destination, source, ok):
    task = {"task_id": "t1", "text": "把仓库的红色箱子送到A实验室"}
    if goal_dest:
        task["goal"] = [{"object_at": ["red_box", goal_dest]}]
    if spec_dest:
        task["spec"] = {"object": "red_box", "to": spec_dest}

    def planner(instruction, robot_id, skills, snapshot):
        assert instruction == task["text"]
        steps = spec_plan({"object": "red_box", "to": destination}, snapshot)
        return {"feasible": True, "steps": steps, "reason": "R5 controlled plan"}

    result = _box_result(task, planner, World(C.load_scene()), verify=verify)
    assert result["ok"] is ok
    assert result["error_code"] == (None if ok else E_GOAL_MISMATCH)
    assert result["state"]["objects"]["red_box"] == destination
    assert result.get("verification", {}).get("source") == source


@pytest.mark.parametrize("labelled", [True, False])
def test_prior_task_cannot_supply_the_current_speech_or_wait(labelled):
    world = World(C.load_scene())
    world.say("box_a", "上一单已完成")
    world.idle("box_a", 30)
    task = {"task_id": "followup", "text": "去仓库等15秒，然后通知我"}
    if labelled:
        task["goal"] = [{"waited_min_s": 15}, {"told_user": True}]

    def planner(instruction, robot, skills, scene):
        return {"feasible": True, "steps": [{"skill": "navigate_to", "args": {"location": "storage"}}], "reason": ""}

    result = _box_result(task, planner, world, bidder=lambda *args: 1.0)
    assert result["error_code"] == E_GOAL_MISMATCH
    assert result["verification"]["source"] == ("goal" if labelled else "instruction")
    assert len(result["verification"]["missing"]) == 2


@pytest.mark.parametrize("with_spec", [False, True])
def test_one_delivery_with_extra_goals_can_bid_and_must_fulfil_the_whole_annotation(with_spec):
    scene = C.load_scene()
    next(r for r in scene["robots"] if r["id"] == "box_a")["payload_kg"] = 1.0
    task = {
        "task_id": "deliver",
        "text": "把要送的东西交给我然后汇报",
        "goal": [{"object_at": ["cup", "central"]}, {"told_user": True}],
    }
    if with_spec:
        task["spec"] = {"object": "toolkit", "to": "meeting"}

    def planner(instruction, robot, skills, snapshot):
        steps = spec_plan({"object": "cup", "to": "central"}, snapshot)
        return {"feasible": True, "steps": steps, "reason": "送达但漏报"}

    result = _box_result(task, planner, World(scene))
    assert result["state"]["objects"]["cup"] == "central"
    assert result["error_code"] == E_GOAL_MISMATCH
    assert result["verification"] == {"source": "goal", "ok": False, "missing": ["未满足后置条件 told_user=True"]}


@pytest.mark.parametrize("extra_steps,ok", [
    ([], False),
    ([{"skill": "wait", "args": {"seconds": 10}}, {"skill": "speak", "args": {"text": "已送达"}}], True),
])
def test_spec_task_still_enforces_side_goals_from_chinese_text(extra_steps, ok):
    """即使子任务只附带了 {object, to} 的 spec，原话里的等待和通知要求也不能被漏检。"""
    scene = C.load_scene()
    task = {
        "task_id": "t_spec_side",
        "text": "把仓库的红色箱子送到A实验室，原地等10秒，完成后通知我",
        "spec": {"object": "red_box", "to": "lab_a"},
    }

    def planner(instruction, robot, skills, snapshot):
        steps = spec_plan(task["spec"], snapshot) + extra_steps
        return {"feasible": True, "steps": steps, "reason": "测试 spec 附加条件"}

    result = _box_result(task, planner, World(scene))
    assert result["state"]["objects"]["red_box"] == "lab_a"
    assert result["ok"] is ok
    assert result["error_code"] == (None if ok else E_GOAL_MISMATCH)
    assert result["verification"]["source"] == "spec"
    if not ok:
        assert len(result["verification"]["missing"]) == 2
