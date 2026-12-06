"""方案 C 的 R1 回归，以及改变场景后指代、条件和返工应怎样变化。"""
import pytest

from box import contracts as C
from box.stubs import spec_plan
from box.world import World
from g3.verifier import (
    extract_postconditions,
    plan_with_post_verify,
    select_verification_target,
    simulate_on_copy,
    verify_instruction_outcome,
)


R1 = {r["id"]: r for r in C.load_instructions() if r["id"].startswith("g3_r1_")}


@pytest.mark.parametrize("case", [r for r in R1.values() if r["feasible"]], ids=lambda r: r["id"])
def test_verifier_recovers_each_required_goal_and_accepts_reference(case):
    scene = C.load_scene()
    rid = case["robot"]
    goals = extract_postconditions(case["instruction"], scene, robot_id=rid)
    assert len(goals) == len(case["goal"])
    assert all(g in goals for g in case["goal"])
    ok, world, error = simulate_on_copy(scene, rid, case["reference_plan"], C.load_skills())
    assert ok, error
    assert verify_instruction_outcome(case["instruction"], world, rid, scene) == []


def test_conditions_follow_object_location_and_the_assigned_robots_payload():
    scene = C.load_scene()
    objects = {o["id"]: o for o in scene["objects"]}
    objects["red_box"]["at"] = "meeting"
    assert extract_postconditions(R1["g3_r1_01"]["instruction"], scene) == [{"robot_at": "meeting"}]
    objects["cup"]["at"] = "storage"
    scene["people"][0]["at"] = "lab_a"
    assert extract_postconditions(R1["g3_r1_02"]["instruction"], scene) == [
        {"object_at": ["folder", "lab_a"]}
    ]
    instruction = R1["g3_r1_03"]["instruction"]
    assert extract_postconditions(instruction, scene, robot_id="box_a") == [{"object_at": ["laptop", "lab_a"]}]
    light_robot = next(r for r in scene["robots"] if r["id"] == "box_b")
    light_robot["payload_kg"] = objects["laptop"]["weight_kg"]
    assert extract_postconditions(instruction, scene, robot_id="box_b") == [{"object_at": ["laptop", "lab_a"]}]


def test_weight_selection_respects_the_room_and_ambiguity_blocks_the_whole_check():
    scene = C.load_scene()
    objects = {o["id"]: o for o in scene["objects"]}
    objects["red_box"]["weight_kg"] = 4.8
    objects["laptop"]["weight_kg"] = 8
    phrase = "去仓库，把那里最重的那件东西搬给我"
    assert extract_postconditions(phrase, scene) == [{"object_at": ["red_box", "central"]}]
    assert extract_postconditions("把全楼最重的那个送到开会的地方", scene) == [
        {"object_at": ["laptop", "meeting"]}
    ]
    objects["toolkit"]["weight_kg"] = 4.8
    world = World(scene)
    world.say("box_a", "完成")
    errors = verify_instruction_outcome(phrase + "并通知我", world, "box_a", scene)
    assert len(errors) == 1 and "red_box" in errors[0] and "toolkit" in errors[0]


def test_original_room_and_original_occupant_come_from_the_input_scene():
    scene = C.load_scene()
    objects = {o["id"]: o for o in scene["objects"]}
    objects["cup"]["at"] = "lab_a"
    objects["blue_box"]["at"] = "lab_b"
    assert extract_postconditions(R1["g3_r1_07"]["instruction"], scene) == [
        {"object_at": ["cup", "central"]}, {"object_at": ["folder", "lab_a"]}
    ]
    assert extract_postconditions(R1["g3_r1_08"]["instruction"], scene) == [
        {"object_at": ["folder", "lab_a"]}, {"object_at": ["cup", "central"]}
    ]


@pytest.mark.parametrize("case_id,first_item,dest,missing", [
    ("g3_r1_07", "cup", "central", "folder"),
    ("g3_r1_08", "folder", "lab_a", "blue_box"),
])
def test_first_delivery_alone_fails_a_two_item_request(case_id, first_item, dest, missing):
    scene = C.load_scene()
    case = R1[case_id]
    steps = spec_plan({"object": first_item, "to": dest}, scene)
    ok, world, error = simulate_on_copy(scene, case["robot"], steps, C.load_skills())
    assert ok, error
    errors = verify_instruction_outcome(case["instruction"], world, case["robot"], scene)
    assert len(errors) == 1 and missing in errors[0]


def test_return_to_start_uses_the_assigned_robots_start_even_after_it_moved():
    scene = C.load_scene()
    robot = next(r for r in scene["robots"] if r["id"] == "box_b")
    robot.update(start="lab_a", at="storage")
    assert extract_postconditions(R1["g3_r1_09"]["instruction"], scene, robot_id=robot["id"]) == [
        {"object_at": ["folder", "meeting"]}, {"robot_at": "lab_a"}, {"told_user": True}
    ]


def test_unresolved_delivery_cannot_be_hidden_by_a_valid_first_delivery():
    scene = C.load_scene()
    for instruction in (
        "把水杯送到中央台，再把咖啡机送到会议室",
        "把水杯和文件夹送到中央台，再把它送到会议室",
        "把文件夹送到那边",
        "把水杯送到中央台，再去食堂",
    ):
        assert extract_postconditions(instruction, scene) == []
        assert verify_instruction_outcome(instruction, World(scene), "box_b", scene)


def test_spaced_room_name_and_report_after_placing():
    scene = C.load_scene()
    skills = C.load_skills()
    instruction = "把电脑从会议室拿到 A 实验室，弄完回来跟我说"
    speak = {"skill": "speak", "args": {"text": "完成"}}
    back = {"skill": "navigate_to", "args": {"location": "central"}}
    for dest, early, expected in [("lab_b", False, "laptop"), ("lab_a", True, "told_user")]:
        steps = spec_plan({"object": "laptop", "to": dest}, scene) + [back]
        steps = [speak] + steps if early else steps + [speak]
        ok, world, error = simulate_on_copy(scene, "box_a", steps, skills)
        assert ok, error
        assert expected in verify_instruction_outcome(instruction, world, "box_a", scene)[0]


def test_user_delivery_checks_the_item_even_when_the_robot_moves_on():
    scene, skills = C.load_scene(), C.load_skills()
    instruction = R1["g3_r1_10"]["instruction"]
    back_to_storage = {"skill": "navigate_to", "args": {"location": "storage"}}
    for obj, expected_ok in [("red_box", False), ("toolkit", True)]:
        steps = spec_plan({"object": obj, "to": "central"}, scene) + [back_to_storage]
        ok, world, error = simulate_on_copy(scene, "box_a", steps, skills)
        assert ok, error
        errors = verify_instruction_outcome(instruction, world, "box_a", scene)
        assert (errors == []) == expected_ok


def test_planner_cannot_change_the_scene_used_to_resolve_the_request():
    scene = C.load_scene()
    instruction = R1["g3_r1_10"]["instruction"]

    def planner(prompt, robot, skills, snapshot):
        next(o for o in snapshot["objects"] if o["id"] == "red_box")["weight_kg"] = 5
        steps = spec_plan({"object": "red_box", "to": "central"}, snapshot)
        return {"feasible": True, "steps": steps, "reason": "测试"}

    result = plan_with_post_verify(planner, instruction, "box_a", C.load_skills(), scene, max_retries=0)
    assert not result["feasible"] and "toolkit" in result["reason"]
    assert scene == C.load_scene()


@pytest.mark.parametrize("correct_on_retry", [True, False])
def test_retry_checks_the_original_request_and_never_returns_rejected_steps(correct_on_retry):
    scene = C.load_scene()
    case = R1["g3_r1_10"]
    prompts = []

    def planner(prompt, robot, skills, snapshot):
        prompts.append(prompt)
        steps = case["reference_plan"] if len(prompts) == 2 and correct_on_retry else case["reference_plan"][:1]
        return {"feasible": True, "steps": steps, "reason": "测试"}

    result = plan_with_post_verify(planner, case["instruction"], "box_a", C.load_skills(), scene)
    assert len(prompts) == 2 and "toolkit" in prompts[1] and "central" in prompts[1]
    assert C.schema_errors(result, "plan") == []
    assert result["feasible"] == correct_on_retry
    assert result["steps"] == (case["reference_plan"] if correct_on_retry else [])
    if not correct_on_retry:
        assert "toolkit" in result["reason"]


def test_unique_device_is_understood_even_when_the_robot_cannot_lift_it():
    scene = C.load_scene()
    case = R1["g3_r1_12"]
    assert not case["feasible"]
    assert extract_postconditions(case["instruction"], scene, robot_id=case["robot"]) == [
        {"object_at": ["laptop", "central"]}
    ]

    def planner(prompt, robot, skills, snapshot):
        steps = spec_plan({"object": "laptop", "to": "central"}, snapshot)
        return {"feasible": True, "steps": steps, "reason": "尝试搬运"}

    result = plan_with_post_verify(planner, case["instruction"], case["robot"], C.load_skills(), scene, max_retries=0)
    assert not result["feasible"] and result["steps"] == [] and "E_TOO_HEAVY" in result["reason"]


def test_retry_uses_supplied_goal_even_if_chinese_would_accept_the_first_attempt():
    case = R1["g3_r1_10"]
    task = dict(case, goal=[{"object_at": ["red_box", "central"]}])
    prompts = []

    def planner(prompt, robot, skills, scene):
        prompts.append(prompt)
        obj = "toolkit" if len(prompts) == 1 else "red_box"
        return {"feasible": True, "steps": spec_plan({"object": obj, "to": "central"}, scene), "reason": ""}

    scene = C.load_scene()
    result = plan_with_post_verify(planner, task, "box_a", C.load_skills(), scene)
    assert result["feasible"] and result["steps"] == spec_plan({"object": "red_box", "to": "central"}, scene)
    assert len(prompts) == 2 and prompts[0] == case["instruction"] and "red_box" in prompts[1]


def test_annotation_of_feasibility_applies_to_its_robot():
    scene = C.load_scene()
    skills = C.load_skills()
    case = R1["g3_r1_12"]

    def unexpected(*args):
        pytest.fail("已明确标为不可行的任务不应交给规划器")

    result = plan_with_post_verify(unexpected, case, "box_b", skills, scene)
    assert not result["feasible"] and result["steps"] == [] and "too_heavy" in result["reason"]
    assert select_verification_target(case, "box_a", scene).error
    calls = []

    def refuse_once(prompt, robot, skills, scene):
        calls.append(prompt)
        if len(calls) == 1:
            return {"feasible": False, "steps": [], "reason": "没理解"}
        return {"feasible": True, "steps": R1["g3_r1_10"]["reference_plan"], "reason": ""}

    result = plan_with_post_verify(refuse_once, R1["g3_r1_10"], "box_a", skills, scene)
    assert result["feasible"] and len(calls) == 2


@pytest.mark.parametrize("fields,source", [
    ({"goal": [], "spec": {"object": "cup", "to": "central"}}, "spec"),
    ({"goal": [], "spec": {}}, "instruction"),
    ({"expected_goal": [{"object_at": ["cup", "central"]}]}, "instruction"),
])
def test_missing_annotation_and_model_expectations_do_not_override_task_text(fields, source):
    target = select_verification_target({"text": "去仓库", **fields}, "box_a", C.load_scene())
    assert target.source == source and not target.error


@pytest.mark.parametrize("fields,source", [
    ({"goal": [{"object_at": ["missing", "central"]}], "spec": {"object": "cup", "to": "central"}}, "goal"),
    ({"goal": [{"waited_min_s": -1}]}, "goal"),
    ({"spec": {"object": "cup"}}, "spec"),
])
def test_invalid_explicit_annotation_cannot_silently_pass_via_another_method(fields, source):
    scene = C.load_scene()
    target = select_verification_target({"text": "去中央台", **fields}, "box_a", scene)
    result = target.check(World(scene), "box_a")
    assert result["source"] == source and not result["ok"] and result["missing"]
