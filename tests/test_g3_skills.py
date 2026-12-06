"""组三：skill 包、加载器、执行器。执行结果必须和规范语义（box.world.execute_step）完全一致。"""
import time
from pathlib import Path

import pytest

import adapters
from box import contracts as C
from box.world import World, execute_step

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "skills"
SCENE, SKILLS_V0 = C.load_scene(), C.load_skills()


def test_every_v0_skill_has_a_valid_package():
    listed = {s["name"]: s for s in adapters.g3_list_skills([SKILLS_DIR])}
    for s in SKILLS_V0:
        assert s["name"] in listed, f"skills/ 里缺少 {s['name']}"
        assert C.schema_errors(listed[s["name"]], "skill") == []
        assert listed[s["name"]]["inputSchema"] == s["inputSchema"], "不能改动 v0 已有 skill 的参数"


def test_new_skill_is_picked_up_without_code_change():
    names = {s["name"] for s in adapters.g3_list_skills([SKILLS_DIR, FIXTURES])}
    assert {"beep", "sleepy"} <= names
    w = World(SCENE)
    r = adapters.g3_call_skill([SKILLS_DIR, FIXTURES], w, "box_a", "beep", {})
    assert r["ok"] and r["duration_s"] == 1.0


def _cases():
    """（机器人, 前置步骤, 被测步骤）：前置步骤用来把世界摆到想测的状态。"""
    nav = lambda l: {"skill": "navigate_to", "args": {"location": l}}
    pick = lambda o: {"skill": "pick", "args": {"object": o}}
    cases = []
    for it in C.load_instructions():
        for i, step in enumerate(it["reference_plan"]):
            cases.append((it["robot"], it["reference_plan"][:i], step))
    cases += [
        ("box_a", [], nav("canteen")),                                   # 地点不存在
        ("box_a", [], {"skill": "navigate_to", "args": {}}),             # 缺参数
        ("box_a", [], {"skill": "navigate_to", "args": {"location": "lab_a", "speed": 2}}),  # 多余参数
        ("box_a", [], pick("coffee_machine")),                           # 物体不存在
        ("box_a", [], pick("cup")),                                      # 不在身边
        ("box_b", [nav("storage")], pick("red_box")),                    # 太重
        ("box_a", [pick("folder")], pick("folder")),                     # 手上已有（检查顺序：先 HANDS_FULL）
        ("box_a", [], {"skill": "place", "args": {}}),                   # 手上没东西
        ("box_a", [], {"skill": "speak", "args": {"text": ""}}),         # 空话
        ("box_a", [], {"skill": "wait", "args": {"seconds": -1}}),       # 负数
        ("box_a", [], {"skill": "fly", "args": {}}),                     # 没有这个 skill
    ]
    return cases


@pytest.mark.parametrize("robot,prefix,step", _cases())
def test_matches_reference_semantics(robot, prefix, step):
    w_ref, w_g3 = World(SCENE), World(SCENE)
    for p in prefix:
        assert execute_step(w_ref, robot, p, SKILLS_V0)["ok"]
        assert adapters.g3_call_skill([SKILLS_DIR], w_g3, robot, p["skill"], p["args"])["ok"]
    want = execute_step(w_ref, robot, step, SKILLS_V0)
    got = adapters.g3_call_skill([SKILLS_DIR], w_g3, robot, step["skill"], step["args"])
    assert (got["ok"], got["error_code"]) == (want["ok"], want["error_code"])
    assert abs(got["duration_s"] - want["duration_s"]) < 1e-3
    assert w_g3.state() == w_ref.state() and w_g3.log == w_ref.log


def test_timeout_and_injection():
    w = World(SCENE)
    t0 = time.time()
    r = adapters.g3_call_skill([SKILLS_DIR, FIXTURES], w, "box_a", "sleepy", {}, timeout_s=0.5)
    assert r["ok"] is False and r["error_code"] == C.E_TIMEOUT and time.time() - t0 < 2.5
    before = w.state()
    r = adapters.g3_call_skill([SKILLS_DIR], w, "box_a", "navigate_to", {"location": "lab_a"}, inject=C.E_INJECTED)
    assert r["ok"] is False and r["error_code"] == C.E_INJECTED and w.state() == before
