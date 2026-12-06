"""组三研究题 R5 离线对比评测脚本（可一键复现实验数据与 JSON 报告）。

运行命令：
  uv run --offline python -m g3.r5_eval --out results/g3/r5_eval_results.json
"""
from __future__ import annotations

import argparse
import copy
import json
import platform
import time
from pathlib import Path
from typing import Any, Optional

from box import contracts as C
from box.baselines import keyword_plan
from box.world import World, goal_satisfied

from .validator import validate_plan
from .verifier import (
    extract_postconditions,
    plan_with_post_verify,
    select_verification_target,
    simulate_on_copy,
    verify_goal,
    verify_instruction_outcome,
    verify_self_contract,
    verify_subtask_spec,
)


def build_silent_failure_suite() -> list[dict]:
    """构造 20 条复刻附录 A/C 五类典型盲区的“每步物理合法，但结果错误”样本。

    每条样本包含：
    - instruction, robot, category（错误类型）
    - bad_steps：每一步都严格通过 g3_validate_plan，但最终未达成 instruction 的真实 goal
    - model_self_goal：模拟大模型同时自报 expected_goal 时的预期（若是操作漏步，自报目标正确；
      若是语义理解错地点/漏看第二件物品，模型自报的目标也会跟着错！）
    - spec：若对应结构化搬运子任务则附带 spec，否则为 None
    """
    nav = lambda l: {"skill": "navigate_to", "args": {"location": l}}
    pick = lambda o: {"skill": "pick", "args": {"object": o}}
    place = lambda: {"skill": "place", "args": {}}
    speak = lambda t: {"skill": "speak", "args": {"text": t}}
    wait = lambda s: {"skill": "wait", "args": {"seconds": s}}

    return [
        # 类型 1：拿起后原地放下（附录 A 观察 1 头号高频错：没理解 place 是放在当前位置）— 4 条
        {
            "case_id": "sf01",
            "fault_type": "drop_in_place",
            "robot": "box_a",
            "instruction": "把仓库的红色箱子送到A实验室",
            "goal": [{"object_at": ["red_box", "lab_a"]}],
            "spec": {"object": "red_box", "to": "lab_a"},
            "bad_steps": [nav("storage"), pick("red_box"), place()],
            "model_self_goal": [{"object_at": ["red_box", "lab_a"]}],
        },
        {
            "case_id": "sf02",
            "fault_type": "drop_in_place",
            "robot": "box_b",
            "instruction": "把水杯送到中央台",
            "goal": [{"object_at": ["cup", "central"]}],
            "spec": {"object": "cup", "to": "central"},
            "bad_steps": [pick("cup"), place()],
            "model_self_goal": [{"object_at": ["cup", "central"]}],
        },
        {
            "case_id": "sf03",
            "fault_type": "drop_in_place",
            "robot": "box_a",
            "instruction": "把工具箱从仓库搬到中央台",
            "goal": [{"object_at": ["toolkit", "central"]}],
            "spec": {"object": "toolkit", "to": "central"},
            "bad_steps": [nav("storage"), pick("toolkit"), place(), nav("central")],
            "model_self_goal": [{"object_at": ["toolkit", "central"]}],
        },
        {
            "case_id": "sf04",
            "fault_type": "drop_in_place",
            "robot": "box_b",
            "instruction": "蓝色那个小箱子放到会议室去",
            "goal": [{"object_at": ["blue_box", "meeting"]}],
            "spec": {"object": "blue_box", "to": "meeting"},
            "bad_steps": [nav("lab_a"), pick("blue_box"), place()],
            "model_self_goal": [{"object_at": ["blue_box", "meeting"]}],
        },
        # 类型 2：送错地点 / 混淆起止点（附录 C：东西放错了地方，模型连预期地点都理解错）— 4 条
        {
            "case_id": "sf05",
            "fault_type": "wrong_destination",
            "robot": "box_a",
            "instruction": "把仓库的红色箱子送到A实验室",
            "goal": [{"object_at": ["red_box", "lab_a"]}],
            "spec": {"object": "red_box", "to": "lab_a"},
            "bad_steps": [nav("storage"), pick("red_box"), nav("meeting"), place()],
            "model_self_goal": [{"object_at": ["red_box", "meeting"]}],
        },
        {
            "case_id": "sf06",
            "fault_type": "wrong_destination",
            "robot": "box_b",
            "instruction": "把中央台的文件夹送到会议室，然后回B实验室",
            "goal": [{"object_at": ["folder", "meeting"]}, {"robot_at": "lab_b"}],
            "spec": None,
            "bad_steps": [nav("central"), pick("folder"), nav("lab_b"), place()],
            "model_self_goal": [{"object_at": ["folder", "lab_b"]}],
        },
        {
            "case_id": "sf07",
            "fault_type": "wrong_destination",
            "robot": "box_a",
            "instruction": "仓库里那个很沉的工具箱，麻烦搬到我这儿来",
            "goal": [{"object_at": ["toolkit", "central"]}],
            "spec": {"object": "toolkit", "to": "central"},
            "bad_steps": [nav("storage"), pick("toolkit"), nav("lab_a"), place()],
            "model_self_goal": [{"object_at": ["toolkit", "lab_a"]}],
        },
        {
            "case_id": "sf08",
            "fault_type": "wrong_destination",
            "robot": "box_b",
            "instruction": "我渴了，把杯子拿给我",
            "goal": [{"object_at": ["cup", "central"]}],
            "spec": {"object": "cup", "to": "central"},
            "bad_steps": [pick("cup"), nav("meeting"), place()],
            "model_self_goal": [{"object_at": ["cup", "meeting"]}],
        },
        # 类型 3：多物体漏搬一件（任务书第 11 页：漏送了一件）— 4 条
        {
            "case_id": "sf09",
            "fault_type": "partial_multi_object",
            "robot": "box_b",
            "instruction": "把文件夹和水杯都送到A实验室",
            "goal": [{"object_at": ["folder", "lab_a"]}, {"object_at": ["cup", "lab_a"]}],
            "spec": None,
            "bad_steps": [pick("cup"), nav("lab_a"), place()],
            "model_self_goal": [{"object_at": ["cup", "lab_a"]}],
        },
        {
            "case_id": "sf10",
            "fault_type": "partial_multi_object",
            "robot": "box_a",
            "instruction": "把红色箱子和工具箱都从仓库搬到A实验室",
            "goal": [{"object_at": ["red_box", "lab_a"]}, {"object_at": ["toolkit", "lab_a"]}],
            "spec": None,
            "bad_steps": [nav("storage"), pick("red_box"), nav("lab_a"), place()],
            "model_self_goal": [{"object_at": ["red_box", "lab_a"]}],
        },
        {
            "case_id": "sf11",
            "fault_type": "partial_multi_object",
            "robot": "box_b",
            "instruction": "先把水杯送到A实验室，再把A实验室的蓝色箱子送到中央台",
            "goal": [{"object_at": ["cup", "lab_a"]}, {"object_at": ["blue_box", "central"]}],
            "spec": None,
            "bad_steps": [pick("cup"), nav("lab_a"), place()],
            "model_self_goal": [{"object_at": ["cup", "lab_a"]}],
        },
        {
            "case_id": "sf12",
            "fault_type": "partial_multi_object",
            "robot": "box_a",
            "instruction": "把文件夹送到仓库，再把仓库的红色箱子拿回中央台",
            "goal": [{"object_at": ["folder", "storage"]}, {"object_at": ["red_box", "central"]}],
            "spec": None,
            "bad_steps": [pick("folder"), nav("storage"), place()],
            "model_self_goal": [{"object_at": ["folder", "storage"]}],
        },
        # 类型 4：该拿的没拿 / 拿到了目的地却忘了 place（附录 C：该拿的没拿）— 4 条
        {
            "case_id": "sf13",
            "fault_type": "unplaced_or_unpicked",
            "robot": "box_a",
            "instruction": "把会议室的笔记本电脑拿到中央台，放好后告诉我",
            "goal": [{"object_at": ["laptop", "central"]}, {"told_user": True}],
            "spec": {"object": "laptop", "to": "central"},
            "bad_steps": [nav("meeting"), pick("laptop"), nav("central"), speak("拿到了")],
            "model_self_goal": [{"object_at": ["laptop", "central"]}, {"told_user": True}],
        },
        {
            "case_id": "sf14",
            "fault_type": "unplaced_or_unpicked",
            "robot": "box_b",
            "instruction": "把B实验室桌上的杯子拿到我这里，到了喊我一声",
            "goal": [{"object_at": ["cup", "central"]}, {"told_user": True}],
            "spec": {"object": "cup", "to": "central"},
            "bad_steps": [nav("central"), speak("到了")],
            "model_self_goal": [{"robot_at": "central"}, {"told_user": True}],
        },
        {
            "case_id": "sf15",
            "fault_type": "unplaced_or_unpicked",
            "robot": "box_a",
            "instruction": "你去趟会议室，把笔记本电脑取回来给我",
            "goal": [{"object_at": ["laptop", "central"]}],
            "spec": {"object": "laptop", "to": "central"},
            "bad_steps": [nav("meeting"), pick("laptop"), nav("central")],
            "model_self_goal": [{"object_at": ["laptop", "central"]}],
        },
        {
            "case_id": "sf16",
            "fault_type": "unplaced_or_unpicked",
            "robot": "box_b",
            "instruction": "拿起水杯",
            "goal": [{"holding": "cup"}],
            "spec": None,
            "bad_steps": [pick("cup"), place()],
            "model_self_goal": [{"holding": "cup"}],
        },
        # 类型 5：漏掉通知用户 / 等待时长不足 / 漏掉返程要求 — 4 条
        {
            "case_id": "sf17",
            "fault_type": "missing_side_goal",
            "robot": "box_b",
            "instruction": "把蓝色箱子从A实验室送到会议室，完成后通知我",
            "goal": [{"object_at": ["blue_box", "meeting"]}, {"told_user": True}],
            "spec": {"object": "blue_box", "to": "meeting"},
            "bad_steps": [nav("lab_a"), pick("blue_box"), nav("meeting"), place()],
            "model_self_goal": [{"object_at": ["blue_box", "meeting"]}],
        },
        {
            "case_id": "sf18",
            "fault_type": "missing_side_goal",
            "robot": "box_a",
            "instruction": "红箱子挪到会议室，然后原地待命15秒",
            "goal": [{"object_at": ["red_box", "meeting"]}, {"waited_min_s": 15}],
            "spec": {"object": "red_box", "to": "meeting"},
            "bad_steps": [nav("storage"), pick("red_box"), nav("meeting"), place(), wait(5)],
            "model_self_goal": [{"object_at": ["red_box", "meeting"]}, {"waited_min_s": 5}],
        },
        {
            "case_id": "sf19",
            "fault_type": "missing_side_goal",
            "robot": "box_a",
            "instruction": "把电脑从会议室拿到A实验室，弄完回来跟我说",
            "goal": [{"object_at": ["laptop", "lab_a"]}, {"robot_at": "central"}, {"told_user": True}],
            "spec": None,
            "bad_steps": [nav("meeting"), pick("laptop"), nav("lab_a"), place(), speak("放好了")],
            "model_self_goal": [{"object_at": ["laptop", "lab_a"]}, {"told_user": True}],
        },
        {
            "case_id": "sf20",
            "fault_type": "missing_side_goal",
            "robot": "box_a",
            "instruction": "去会议室等10秒，然后回中央台",
            "goal": [{"waited_min_s": 10}, {"robot_at": "central"}],
            "spec": None,
            "bad_steps": [nav("meeting"), wait(10)],
            "model_self_goal": [{"waited_min_s": 10}, {"robot_at": "meeting"}],
        },
    ]


def build_valid_diverse_plans(scene: dict, instructions: list[dict]) -> list[dict]:
    """构造 30 条官方可行参考计划 + 10 条“顺序/路径不同但结果完全正确”的异构合法计划（共 40 条正样本），
    用来严格测试核对器是否会把“做法与参考答案不同、但结果正确”的好计划冤枉成错的（误判率测试）。
    """
    nav = lambda l: {"skill": "navigate_to", "args": {"location": l}}
    pick = lambda o: {"skill": "pick", "args": {"object": o}}
    place = lambda: {"skill": "place", "args": {}}
    speak = lambda t: {"skill": "speak", "args": {"text": t}}
    wait = lambda s: {"skill": "wait", "args": {"seconds": s}}

    positives: list[dict] = []
    for it in instructions:
        if it["feasible"]:
            positives.append(
                {
                    "id": f"ref_{it['id']}",
                    "split": it["split"],
                    "kind": "reference",
                    "robot": it["robot"],
                    "instruction": it["instruction"],
                    "goal": it["goal"],
                    "steps": it["reference_plan"],
                }
            )

    # 10 条与 reference_plan 步骤不同、但完全达成真实目标的等价正确计划
    alt_cases = [
        # m11：先搬文件夹再搬水杯（参考计划是先搬水杯再搬文件夹）
        ("alt_m11", "m11", [nav("central"), pick("folder"), nav("lab_a"), place(), nav("lab_b"), pick("cup"), nav("lab_a"), place()]),
        # m12：先搬工具箱再搬红箱子（参考计划是先搬红箱子再搬工具箱）
        ("alt_m12", "m12", [nav("storage"), pick("toolkit"), nav("lab_a"), place(), nav("storage"), pick("red_box"), nav("lab_a"), place()]),
        # m09：拆成两次 5 秒等待（累计 10 秒）再回中央台
        ("alt_m09", "m09", [nav("meeting"), wait(5), wait(5), nav("central")]),
        # c10：拆成 10 秒 + 6 秒（共 16 秒 >= 15 秒）
        ("alt_c10", "c10", [nav("storage"), pick("red_box"), nav("meeting"), place(), wait(10), wait(6)]),
        # s01：绕道 A 实验室再去仓库，最终停在仓库
        ("alt_s01", "s01", [nav("lab_a"), nav("storage")]),
        # m01：送完红箱子后多说一句礼貌提示
        ("alt_m01", "m01", [nav("storage"), pick("red_box"), nav("lab_a"), place(), speak("已送达")]),
        # m05：不同的汇报台词
        ("alt_m05", "m05", [nav("meeting"), pick("laptop"), nav("central"), place(), speak("搞定啦")]),
        # c03：拿水杯送到中央台后加一句提示
        ("alt_c03", "c03", [pick("cup"), nav("central"), place(), speak("给您水杯")]),
        # m06：先绕一下仓库再去中央台拿文件夹送会议室最后回 B 实验室
        ("alt_m06", "m06", [nav("storage"), nav("central"), pick("folder"), nav("meeting"), place(), nav("lab_b")]),
        # m08：先去仓库搬红箱子回中央台，再把中央台的文件夹送到仓库（调换两件任务顺序，省一趟空跑！）
        ("alt_m08", "m08", [nav("storage"), pick("red_box"), nav("central"), place(), pick("folder"), nav("storage"), place()]),
    ]
    by_id = {x["id"]: x for x in instructions}
    for aid, orig_id, steps in alt_cases:
        it = by_id[orig_id]
        positives.append(
            {
                "id": aid,
                "split": it["split"],
                "kind": "alternative_valid",
                "robot": it["robot"],
                "instruction": it["instruction"],
                "goal": it["goal"],
                "steps": steps,
            }
        )
    return positives


def variants(steps: list[dict], scene: dict):
    """确定性变异生成器（移植自 Shuxiao Ma）：删一步、替换导航目标、等待归零。"""
    for i, step in enumerate(steps):
        yield f"delete_{i}", steps[:i] + steps[i + 1 :]
        if step["skill"] == "navigate_to":
            for location in scene["locations"]:
                if location["id"] != step["args"]["location"]:
                    changed = copy.deepcopy(steps)
                    changed[i]["args"]["location"] = location["id"]
                    yield f"destination_{i}_{location['id']}", changed
        elif step["skill"] == "wait" and step["args"]["seconds"] > 0:
            changed = copy.deepcopy(steps)
            changed[i]["args"]["seconds"] = 0
            yield f"short_wait_{i}", changed


def run_mutation_suite(
    instructions: list[dict],
    scene: dict,
    skills: list[dict],
    records: Optional[list[dict]] = None,
) -> dict[str, Any]:
    """比较一组指令的可行参考计划及其变异，以数据标注判定每个计划实际是否达标。"""
    by_split: dict[str, dict[str, Any]] = {}
    missed_cases: list[dict[str, Any]] = []

    for split in ("tune", "report"):
        correct = 0
        wrong_mutants = 0
        invalid_mutants = 0
        equivalent_mutants = 0
        pre_detected = 0
        oracle_detected = 0
        indep_detected = 0
        ref_fp = 0
        equiv_fp = 0

        for item in instructions:
            if item["split"] != split or not item["feasible"]:
                continue
            candidates = [("reference", item["reference_plan"])] + list(
                variants(item["reference_plan"], scene)
            )
            seen: set[str] = set()
            for kind, steps in candidates:
                key = json.dumps(steps, sort_keys=True)
                if key in seen:
                    continue
                seen.add(key)

                plan = {"feasible": True, "steps": steps, "reason": "R5 synthetic mutant"}
                pre_errs = validate_plan(plan, skills, scene, item["robot"])
                if records is not None:
                    record = {
                        "id": item["id"],
                        "split": split,
                        "variant": kind,
                        "instruction": item["instruction"],
                        "robot": item["robot"],
                        "steps": steps,
                        "goal": item["goal"],
                        "pre_validation_errors": pre_errs,
                    }
                    records.append(record)
                if pre_errs:
                    if kind == "reference":
                        raise AssertionError((item["id"], pre_errs))
                    invalid_mutants += 1
                    continue

                ok_exec, w_after, _ = simulate_on_copy(scene, item["robot"], steps, skills)
                assert ok_exec, (item["id"], kind)
                oracle_res = verify_goal(w_after, item["robot"], item["goal"])
                wrong = not oracle_res["ok"]

                indep_errs = verify_instruction_outcome(
                    item["instruction"], w_after, item["robot"], scene, discourse_aware=True
                )
                if records is not None:
                    record.update(dataset_goal=oracle_res, independent_errors=indep_errs)

                if kind == "reference":
                    correct += 1
                    if indep_errs:
                        ref_fp += 1
                elif not wrong:
                    equivalent_mutants += 1
                    if indep_errs:
                        equiv_fp += 1
                else:
                    wrong_mutants += 1
                    if pre_errs:
                        pre_detected += 1
                    if not oracle_res["ok"]:
                        oracle_detected += 1
                    if indep_errs:
                        indep_detected += 1
                    else:
                        missed_cases.append(
                            {
                                "id": item["id"],
                                "split": split,
                                "variant": kind,
                                "instruction": item["instruction"],
                                "missing_dataset_goal": oracle_res["missing"],
                                "inferred_postconditions": extract_postconditions(
                                    item["instruction"], scene, robot_id=item["robot"]
                                ),
                            }
                        )

        by_split[split] = {
            "reference_plans": correct,
            "wrong_mutants": wrong_mutants,
            "invalid_mutants_filtered": invalid_mutants,
            "equivalent_mutants": equivalent_mutants,
            "pre_validator_recall": f"{pre_detected}/{wrong_mutants}",
            "dataset_goal_oracle_recall_circular": f"{oracle_detected}/{wrong_mutants}",
            "indep_post_verifier_recall": f"{indep_detected}/{wrong_mutants}",
            "reference_false_positives": f"{ref_fp}/{correct}",
            "equivalent_mutant_false_positives": f"{equiv_fp}/{equivalent_mutants}",
        }

    total_wrong = sum(v["wrong_mutants"] for v in by_split.values())
    total_indep = sum(int(v["indep_post_verifier_recall"].split("/")[0]) for v in by_split.values())
    total_oracle = sum(int(v["dataset_goal_oracle_recall_circular"].split("/")[0]) for v in by_split.values())
    total_ref = sum(v["reference_plans"] for v in by_split.values())
    total_ref_fp = sum(int(v["reference_false_positives"].split("/")[0]) for v in by_split.values())

    return {
        "total_wrong_mutants": total_wrong,
        "overall_pre_validator_recall": f"0/{total_wrong}",
        "overall_dataset_goal_oracle_recall_circular": f"{total_oracle}/{total_wrong}",
        "overall_indep_post_verifier_recall": f"{total_indep}/{total_wrong}",
        "overall_reference_false_positives": f"{total_ref_fp}/{total_ref}",
        "by_split": by_split,
        "missed_cases": missed_cases,
    }


def run_evaluation(mutation_cases: Optional[list[dict]] = None) -> dict[str, Any]:
    scene = C.load_scene()
    skills = C.load_skills()
    # 固定取起始包自带的 40 条 v0 标准指令作为 R5 对照基线，不受后续 R1 各组扩充条目数量变化影响
    original_ids = {
        f"{prefix}{i:02d}"
        for prefix, count in (("s", 8), ("m", 12), ("c", 10), ("i", 10))
        for i in range(1, count + 1)
    }
    all_instructions = C.load_instructions()
    instructions = [item for item in all_instructions if item["id"] in original_ids]
    r1_instructions = [item for item in all_instructions if item["id"].startswith("g3_r1_")]

    # ---- 实验 1：真实朴素基线 keyword_plan 在 40 条官方指令上的静默假阳性分析 ----
    kw_silent_errors = []
    kw_caught_by_pre = 0
    kw_caught_by_post = 0
    for it in instructions:
        if not it["feasible"]:
            continue
        pred = keyword_plan(it["instruction"], it["robot"], skills, scene)
        if not pred["feasible"]:
            continue
        pre_errs = validate_plan(pred, skills, scene, it["robot"])
        ok_exec, w_after, _ = simulate_on_copy(scene, it["robot"], pred["steps"], skills)
        ok_goal, missing = goal_satisfied(w_after, it["robot"], it["goal"]) if ok_exec else (False, ["exec_failed"])
        if not ok_goal:
            if pre_errs:
                kw_caught_by_pre += 1
            else:
                post_errs = verify_instruction_outcome(it["instruction"], w_after, it["robot"], scene)
                if post_errs:
                    kw_caught_by_post += 1
                kw_silent_errors.append(
                    {
                        "id": it["id"],
                        "split": it["split"],
                        "instruction": it["instruction"],
                        "pred_steps": pred["steps"],
                        "missing_true_goal": missing,
                        "post_verifier_errors": post_errs,
                    }
                )

    # ---- 实验 2：20 条五类“步步合法但结果错误”样本上的检出率对比 ----
    silent_suite = build_silent_failure_suite()
    pre_detected = 0
    spec_detected = 0
    spec_fused_detected = 0
    spec_applicable = 0
    self_detected = 0
    indep_detected = 0
    by_fault_type: dict[str, dict[str, int]] = {}

    for case in silent_suite:
        ft = case["fault_type"]
        stat = by_fault_type.setdefault(
            ft,
            {
                "total": 0,
                "pre_validator": 0,
                "spec_check": 0,
                "spec_plus_text": 0,
                "self_contract": 0,
                "indep_post_verify": 0,
            },
        )
        stat["total"] += 1

        plan = {"feasible": True, "steps": case["bad_steps"], "reason": "模拟错误计划"}
        pre_errs = validate_plan(plan, skills, scene, case["robot"])
        assert pre_errs == [], f"{case['case_id']} 应当是物理合法计划，但被执行前校验拦截: {pre_errs}"

        ok_exec, w_after, _ = simulate_on_copy(scene, case["robot"], case["bad_steps"], skills)
        assert ok_exec
        ok_true, _ = goal_satisfied(w_after, case["robot"], case["goal"])
        assert not ok_true, f"{case['case_id']} 应当未满足真实目标"

        if pre_errs:
            pre_detected += 1
            stat["pre_validator"] += 1

        if case["spec"] is not None:
            spec_applicable += 1
            if verify_subtask_spec(w_after, case["robot"], case["spec"]):
                spec_detected += 1
                stat["spec_check"] += 1
            fused_target = select_verification_target(
                {"text": case["instruction"], "spec": case["spec"]}, case["robot"], scene
            )
            if not fused_target.check(w_after, case["robot"])["ok"]:
                spec_fused_detected += 1
                stat["spec_plus_text"] += 1

        if verify_self_contract(w_after, case["robot"], case["model_self_goal"]):
            self_detected += 1
            stat["self_contract"] += 1

        if verify_instruction_outcome(case["instruction"], w_after, case["robot"], scene):
            indep_detected += 1
            stat["indep_post_verify"] += 1

    # ---- 实验 3：40 条正确计划（30 条参考 + 10 条等价异构做法）上的误判率（False Positive）测试 ----
    positives = build_valid_diverse_plans(scene, instructions)
    v1_false_positives = []
    false_positives = []
    pos_by_kind = {"reference": {"total": 0, "fp": 0}, "alternative_valid": {"total": 0, "fp": 0}}
    pos_by_split = {"tune": {"total": 0, "fp": 0}, "report": {"total": 0, "fp": 0}}

    for p in positives:
        plan = {"feasible": True, "steps": p["steps"], "reason": "正确计划"}
        assert validate_plan(plan, skills, scene, p["robot"]) == [], p["id"]
        ok_exec, w_after, _ = simulate_on_copy(scene, p["robot"], p["steps"], skills)
        assert ok_exec, p["id"]
        ok_true, missing = goal_satisfied(w_after, p["robot"], p["goal"])
        assert ok_true, f"{p['id']} 未满足真实目标: {missing}"

        pos_by_kind[p["kind"]]["total"] += 1
        pos_by_split[p["split"]]["total"] += 1

        v1_errs = verify_instruction_outcome(p["instruction"], w_after, p["robot"], scene, discourse_aware=False)
        if v1_errs:
            v1_false_positives.append({"id": p["id"], "instruction": p["instruction"], "errors": v1_errs})

        post_errs = verify_instruction_outcome(p["instruction"], w_after, p["robot"], scene, discourse_aware=True)
        if post_errs:
            pos_by_kind[p["kind"]]["fp"] += 1
            pos_by_split[p["split"]]["fp"] += 1
            false_positives.append({"id": p["id"], "instruction": p["instruction"], "errors": post_errs})

    # ---- 实验 4：闭环反馈重规划（模拟一轮初稿犯错、收到具体状态差错提示后重做） ----
    # 构造一个模拟“初稿犯错、收到‘注意：上一次计划存在错误’反馈后调用参考逻辑修正”的测试规划器
    from box.stubs import OraclePlanner

    oracle = OraclePlanner()
    bad_map = {(c["instruction"], c["robot"]): c["bad_steps"] for c in silent_suite}
    replan_calls = 0

    def _flawed_first_pass_planner(prompt: str, robot_id: str, sks: list[dict], sc: dict) -> dict:
        nonlocal replan_calls
        if "注意：上一次计划存在错误" in prompt:
            replan_calls += 1
            orig = prompt.split("（注意：上一次计划存在错误", 1)[0]
            return oracle(orig, robot_id, sks, sc)
        if (prompt, robot_id) in bad_map:
            return {"feasible": True, "steps": bad_map[(prompt, robot_id)], "reason": "初稿"}
        return oracle(prompt, robot_id, sks, sc)

    before_retry_ok = 0
    after_retry_ok = 0
    for c in silent_suite:
        p0 = _flawed_first_pass_planner(c["instruction"], c["robot"], skills, scene)
        _, w0, _ = simulate_on_copy(scene, c["robot"], p0["steps"], skills)
        if goal_satisfied(w0, c["robot"], c["goal"])[0]:
            before_retry_ok += 1

        p1 = plan_with_post_verify(_flawed_first_pass_planner, c["instruction"], c["robot"], skills, scene, max_retries=1)
        _, w1, _ = simulate_on_copy(scene, c["robot"], p1["steps"], skills)
        if goal_satisfied(w1, c["robot"], c["goal"])[0]:
            after_retry_ok += 1

    # ---- 实验 5：基于 Shuxiao Ma 确定性参考计划变异集的交叉评测（无标注独立核对器 vs 真值上界） ----
    exp5_mutation = run_mutation_suite(instructions, scene, skills, records=mutation_cases)

    return {
        "meta": {
            "experiment": "g3_r5_verify",
            "machine": f"{platform.system()} {platform.release()} ({platform.machine()}) / Python {platform.python_version()}",
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "command": "uv run --offline python -m g3.r5_eval --out results/g3/r5_eval_results.json",
        },
        "exp1_keyword_baseline_silent_errors": {
            "total_silent_errors_found": len(kw_silent_errors),
            "caught_by_pre_validator": f"{kw_caught_by_pre}/{len(kw_silent_errors)}",
            "caught_by_indep_post_verifier": f"{kw_caught_by_post}/{len(kw_silent_errors)}",
            "cases": kw_silent_errors,
        },
        "exp2_silent_failure_detection": {
            "n": len(silent_suite),
            "pre_validator_recall": f"{pre_detected}/{len(silent_suite)}",
            "spec_verifier_recall_overall": f"{spec_detected}/{len(silent_suite)}",
            "spec_verifier_recall_when_spec_present": f"{spec_detected}/{spec_applicable}",
            "spec_plus_text_recall_when_spec_present": f"{spec_fused_detected}/{spec_applicable}",
            "self_contract_recall": f"{self_detected}/{len(silent_suite)}",
            "indep_post_verifier_recall": f"{indep_detected}/{len(silent_suite)}",
            "by_fault_type": by_fault_type,
        },
        "exp3_false_positive_check": {
            "n": len(positives),
            "v1_naive_clause_false_positives": f"{len(v1_false_positives)}/{len(positives)}",
            "v2_discourse_false_positives_total": f"{len(false_positives)}/{len(positives)}",
            "by_kind": {k: f"{v['fp']}/{v['total']}" for k, v in pos_by_kind.items()},
            "by_split": {k: f"{v['fp']}/{v['total']}" for k, v in pos_by_split.items()},
            "v1_ablation_cases": v1_false_positives,
            "false_positive_cases": false_positives,
        },
        "exp4_closed_loop_replan": {
            "n": len(silent_suite),
            "success_without_post_verify": f"{before_retry_ok}/{len(silent_suite)}",
            "success_with_post_verify_1_retry": f"{after_retry_ok}/{len(silent_suite)}",
            "replan_triggered": f"{replan_calls}/{len(silent_suite)}",
        },
        "exp5_mutation_suite": exp5_mutation,
        "exp6_r1_complex_instructions": run_mutation_suite(r1_instructions, scene, skills),
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="组三 R5 执行后核对实验评测")
    ap.add_argument("--out", type=Path, default=Path("results/g3/r5_eval_results.json"))
    ap.add_argument("--cases-out", type=Path, help="将实验 5 的逐案例记录写入 JSONL 文件")
    args = ap.parse_args(argv)
    if args.cases_out is not None and args.out.resolve() == args.cases_out.resolve():
        ap.error("--out 和 --cases-out 须使用不同路径")
    mutation_cases = [] if args.cases_out is not None else None
    res = run_evaluation(mutation_cases)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    if mutation_cases is not None:
        args.cases_out.parent.mkdir(parents=True, exist_ok=True)
        with args.cases_out.open("w", encoding="utf-8") as stream:
            for case in mutation_cases:
                stream.write(json.dumps(case, ensure_ascii=False) + "\n")
    summary = {k: v for k, v in res.items() if k not in ("exp1_keyword_baseline_silent_errors", "exp5_mutation_suite")}
    exp5_brief = {k: v for k, v in res["exp5_mutation_suite"].items() if k != "missed_cases"}
    summary["exp5_mutation_suite"] = exp5_brief
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(
        f"exp1 keyword_plan 真实静默错误: 共 {res['exp1_keyword_baseline_silent_errors']['total_silent_errors_found']} 条，"
        f"执行前拦截 {res['exp1_keyword_baseline_silent_errors']['caught_by_pre_validator']}，"
        f"执行后核对拦截 {res['exp1_keyword_baseline_silent_errors']['caught_by_indep_post_verifier']}"
    )
    print(
        f"exp5 mutation_suite: 检出 {exp5_brief['overall_indep_post_verifier_recall']}，"
        f"参考误判 {exp5_brief['overall_reference_false_positives']}"
    )


if __name__ == "__main__":
    main()
