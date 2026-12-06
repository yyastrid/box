"""组三：执行前校验和盒子主程序（用替身决策模块和进程内消息总线）。"""
import time
from pathlib import Path

import adapters
from box import contracts as C
from box.stubs import InMemoryBus, OraclePlanner
from box.world import World, default_bid

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = [ROOT / "skills"]
SCENE, SKILLS = C.load_scene(), C.load_skills()
T1 = C.load_subtasks()[0]          # 把仓库的红色箱子送到A实验室


def _wait(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_validator_accepts_reference_plans():
    for it in C.load_instructions():
        plan = {"feasible": it["feasible"], "steps": it["reference_plan"], "reason": "参考"}
        assert adapters.g3_validate_plan(plan, SKILLS, SCENE, it["robot"]) == [], it["id"]


def test_validator_rejects_bad_plans():
    nav = lambda l: {"skill": "navigate_to", "args": {"location": l}}
    bad = [
        {"feasible": True, "steps": [{"skill": "fly", "args": {}}], "reason": ""},          # 没有这个 skill
        {"feasible": True, "steps": [nav("canteen")], "reason": ""},                         # 地点不存在
        {"feasible": True, "steps": [{"skill": "pick", "args": {"object": "cup"}}], "reason": ""},  # 不在身边
        {"feasible": True, "steps": [nav("storage"), {"skill": "pick", "args": {"object": "toolkit"}}], "reason": ""},
        {"feasible": True, "steps": [{"skill": "wait", "args": {"secs": 3}}], "reason": ""},  # 参数名错
        {"feasible": True, "steps": []},                                                      # 格式不对
    ]
    for p in bad[:3] + bad[4:]:
        assert adapters.g3_validate_plan(p, SKILLS, SCENE, "box_a"), p
    assert adapters.g3_validate_plan(bad[3], SKILLS, SCENE, "box_b")                         # B 拿不动工具箱


def _setup(robot_id, planner, peers=None, bid_timeout_s=0.3):
    """peers 缺省时只有自己一个盒子：自己能做就一定中标。"""
    bus = InMemoryBus()
    central = bus.endpoint("central")
    inbox = []
    central.on_message(inbox.append)
    world = World(SCENE)
    box = adapters.g3_make_box(robot_id, world, planner, bus.endpoint(robot_id), default_bid, SKILLS_DIR,
                               peers=peers or [robot_id], heartbeat_s=0.2, bid_timeout_s=bid_timeout_s)
    box.start()
    return bus, central, inbox, world, box


def _of(inbox, type_):
    return [m for m in inbox if m["type"] == type_]


def _task(central, t, scene=SCENE):
    central.send(C.make_message("TASK", "central", "*", t["task_id"], {"subtask": t, "scene": scene}))


def test_box_bids_claims_executes_and_reports():
    bus, central, inbox, world, box = _setup("box_a", OraclePlanner())
    try:
        _task(central, T1)
        assert _wait(lambda: _of(inbox, "BID"))
        bid = _of(inbox, "BID")[0]
        assert bid["to"] == "*" and bid["task_id"] == "t1" and bid["payload"]["cost_s"] == 36.25, "报价要群发"
        assert _wait(lambda: _of(inbox, "CLAIM")), "只有自己时，能做就应认领"
        assert _of(inbox, "CLAIM")[0]["to"] == "*"
        assert _wait(lambda: _of(inbox, "RESULT"))
        res = _of(inbox, "RESULT")[0]
        assert res["to"] == "central" and res["payload"]["ok"] is True
        assert abs(res["payload"]["duration_s"] - 36.25) < 1e-3
        assert world.objects["red_box"]["at"] == "lab_a"
        st = res["payload"]["state"]
        assert st["robot"] == {"id": "box_a", "at": "lab_a", "holding": None}
        assert st["objects"].get("red_box") == "lab_a", "RESULT 要回报这次碰过的物体在哪"
        assert _wait(lambda: len(_of(inbox, "HEARTBEAT")) >= 2, 2.0)
    finally:
        box.stop()
        bus.close()


def test_box_that_cannot_lift_bids_none_and_does_not_claim():
    bus, central, inbox, world, box = _setup("box_b", OraclePlanner())
    try:
        _task(central, T1)
        assert _wait(lambda: _of(inbox, "BID"))
        assert _of(inbox, "BID")[0]["payload"]["cost_s"] is None
        time.sleep(0.8)
        assert not _of(inbox, "CLAIM")
    finally:
        box.stop()
        bus.close()


def test_box_wins_against_peer_that_cannot_do_it():
    bus, central, inbox, world, box = _setup("box_a", OraclePlanner(), peers=["box_a", "box_b"], bid_timeout_s=2.0)
    peer = bus.endpoint("box_b")
    try:
        _task(central, T1)
        assert _wait(lambda: _of(inbox, "BID"))
        peer.send(C.make_message("BID", "box_b", "*", "t1", {"cost_s": None}))
        assert _wait(lambda: _of(inbox, "CLAIM"), 1.5), "收齐报价后应立刻决定，不必等满超时"
        assert _of(inbox, "CLAIM")[0]["from"] == "box_a"
        assert _wait(lambda: _of(inbox, "RESULT"))
    finally:
        box.stop()
        bus.close()


def test_box_yields_to_cheaper_peer():
    bus, central, inbox, world, box = _setup("box_a", OraclePlanner(), peers=["box_a", "box_b"], bid_timeout_s=2.0)
    peer = bus.endpoint("box_b")
    try:
        t2 = C.load_subtasks()[1]                    # 水杯 B实验室 -> 中央台
        _task(central, t2)
        assert _wait(lambda: _of(inbox, "BID"))
        peer.send(C.make_message("BID", "box_b", "*", "t2", {"cost_s": 1.0}))
        time.sleep(1.0)
        assert not _of(inbox, "CLAIM") and not _of(inbox, "RESULT"), "对方报价更低，不能认领，也不能执行"
        assert world.objects["cup"]["at"] == "lab_b"
    finally:
        box.stop()
        bus.close()


def test_box_decides_alone_when_peer_is_silent():
    bus, central, inbox, world, box = _setup("box_a", OraclePlanner(), peers=["box_a", "box_b"], bid_timeout_s=0.3)
    try:
        _task(central, T1)
        assert _wait(lambda: _of(inbox, "CLAIM"), 2.0), "对方一直不报价，等满 bid_timeout_s 后按已收到的报价决定"
    finally:
        box.stop()
        bus.close()


def test_box_rejects_invalid_plan_and_survives_planner_crash():
    def planner(instruction, robot_id, skills, scene):
        if "红色箱子" in instruction:
            return {"feasible": True, "steps": [{"skill": "fly", "args": {}}], "reason": "胡说"}
        raise RuntimeError("模型挂了")

    bus, central, inbox, world, box = _setup("box_a", planner)
    try:
        t3 = C.load_subtasks()[2]
        for t in (T1, t3):
            _task(central, t)
        assert _wait(lambda: len(_of(inbox, "RESULT")) == 2)
        codes = {m["task_id"]: m["payload"]["error_code"] for m in _of(inbox, "RESULT")}
        assert codes == {"t1": C.E_INVALID_PLAN, "t3": C.E_PLANNER}
        assert world.objects["red_box"]["at"] == "storage", "校验不通过时一步都不能执行"
    finally:
        box.stop()
        bus.close()


def test_box_plans_on_latest_snapshot():
    """中央的快照说文件夹已经在 B 实验室（别的盒子搬过去的），盒子要按快照报价和规划，而不是按自己旧的世界。"""
    from box.world import apply_spec, initial_robot_state
    bus, central, inbox, world, box = _setup("box_a", OraclePlanner())
    try:
        snap = apply_spec(SCENE, "box_b", {"object": "folder", "to": "lab_b"})
        t6 = C.load_subtasks()[5]
        _task(central, t6, snap)
        assert _wait(lambda: _of(inbox, "BID"))
        want = default_bid(t6["spec"], initial_robot_state(SCENE, "box_a"), snap)
        assert _of(inbox, "BID")[0]["payload"]["cost_s"] == want, "报价要用 TASK 里附带的快照"
        assert _wait(lambda: _of(inbox, "RESULT"))
        res = _of(inbox, "RESULT")[0]["payload"]
        assert res["ok"] is True and world.objects["folder"]["at"] == "meeting"
    finally:
        box.stop()
        bus.close()


def test_stale_snapshot_does_not_undo_own_work():
    """盒子A刚把红箱子送到A实验室，中央还没收到它的 RESULT 就发了下一个任务，快照里红箱子还在仓库。
    盒子A不能被旧快照骗：自己的世界里红箱子仍在A实验室。"""
    bus, central, inbox, world, box = _setup("box_a", OraclePlanner())
    try:
        t4 = C.load_subtasks()[3]          # 蓝色箱子从A实验室送到会议室
        _task(central, T1)
        assert _wait(lambda: _of(inbox, "RESULT"))
        _task(central, t4)                 # 旧快照
        assert _wait(lambda: len(_of(inbox, "RESULT")) == 2)
        assert all(m["payload"]["ok"] for m in _of(inbox, "RESULT"))
        assert world.objects["red_box"]["at"] == "lab_a" and world.objects["blue_box"]["at"] == "meeting"
    finally:
        box.stop()
        bus.close()
