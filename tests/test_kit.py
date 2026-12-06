"""起始包自带的测试：检查负责人提供的数据、数字世界和评测脚本本身没问题。一开始就应该全部通过。"""
from box import contracts as C
from box.check_data import check
from box.eval_plan import evaluate
from box.stubs import InMemoryBus, OraclePlanner
from box.world import World, default_bid, initial_robot_state, pick_winner, reference_allocation, simulate_plan

SCENE, SKILLS = C.load_scene(), C.load_skills()


def test_dataset_is_consistent():
    assert check(C.load_instructions(), SCENE, SKILLS) == []


def test_skills_v0_match_schema():
    for s in SKILLS:
        assert C.schema_errors(s, "skill") == [], s["name"]


def test_semantics_examples():
    sim = simulate_plan(SCENE, "box_b", [{"skill": "navigate_to", "args": {"location": "storage"}},
                                         {"skill": "pick", "args": {"object": "red_box"}}], SKILLS)
    assert not sim["ok"] and sim["results"][-1]["error_code"] == C.E_TOO_HEAVY
    sim = simulate_plan(SCENE, "box_a", [{"skill": "place", "args": {}}], SKILLS)
    assert sim["results"][-1]["error_code"] == C.E_HANDS_EMPTY


def test_pick_winner_rule():
    assert pick_winner({"box_a": 30.0, "box_b": None}) == "box_a"
    assert pick_winner({"box_a": 30.0, "box_b": 30.0}) == "box_a"     # 一样低按编号
    assert pick_winner({"box_a": 30.0, "box_b": 12.5}) == "box_b"
    assert pick_winner({"box_a": None, "box_b": None}) is None


def test_default_bid_and_reference_allocation():
    assert default_bid({"object": "red_box", "to": "lab_a"}, initial_robot_state(SCENE, "box_a"), SCENE) == 36.25
    assert default_bid({"object": "red_box", "to": "lab_a"}, initial_robot_state(SCENE, "box_b"), SCENE) is None
    alloc = reference_allocation(SCENE, C.load_subtasks(), ["box_a", "box_b"])
    assert alloc == {"t1": "box_a", "t2": "box_b", "t3": "box_b", "t4": "box_a", "t5": "box_a", "t6": "box_b"}


def test_eval_harness_scores_oracle_and_trivial_planner():
    items = C.load_instructions()
    res = evaluate(OraclePlanner(), items, SCENE, SKILLS, verbose=False)
    assert res["success_rate"] == 1.0 and res["format_ok_rate"] == 1.0
    lazy = evaluate(lambda *a: {"feasible": False, "steps": [], "reason": "不做"}, items, SCENE, SKILLS, verbose=False)
    assert lazy["infeasible_detect_rate"] == 1.0 and lazy["feasible_success_rate"] == 0.0
    bad = evaluate(lambda *a: {"steps": []}, items, SCENE, SKILLS, verbose=False)
    assert bad["format_ok_rate"] == 0.0


def test_in_memory_bus_delivers_in_order():
    import time
    bus = InMemoryBus()
    a, b = bus.endpoint("a"), bus.endpoint("b")
    got = []
    b.on_message(got.append)
    for i in range(20):
        a.send(C.make_message("HEARTBEAT", "a", "b", None, {"state": "idle", "i": i}))
    time.sleep(0.2)
    assert [m["payload"]["i"] for m in got] == list(range(20))
