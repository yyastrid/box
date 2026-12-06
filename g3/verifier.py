"""组三研究题 R5（g3_r5_verify）：执行后结果核对器与闭环反馈重规划。

解决“每一步物理上都合法（通过 g3_validate_plan），但执行完结果与任务目标不符”的静默错误盲区。
提供三种核对模式供实验对比与实际接入：
1. verify_subtask_spec：基于结构化子任务 spec（中央侧或盒子侧核对物体是否到达目的地并放下）；
2. verify_self_contract：核对决策模块自报的 expected_goal（检验“言行不一”类漏步错误）；
3. verify_instruction_postconditions：独立从原始中文指令抽取后置状态谓词并核对执行后世界状态（不依赖模型自审）。
"""
from __future__ import annotations

import re
from ast import literal_eval
from pathlib import Path
from typing import Callable, Optional

from box import contracts as C
from box.world import World, execute_step, goal_satisfied

from .skills_runtime import call_skill, discover_skills
from .validator import validate_plan

# 第三组 R5 实验中使用的本地实验性错误码（不修改共用 box/contracts.py）
E_GOAL_MISMATCH = "E_GOAL_MISMATCH"

# 面向统一场景的通用口语同义词表（仅基于场景实体名称的自然语言简称，不依赖任何评测集特例）
_OBJECT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "red_box": ("红色箱子", "红箱子"),
    "toolkit": ("工具箱",),
    "blue_box": ("蓝色箱子", "蓝箱子", "蓝色那个小箱子", "蓝色小箱子"),
    "cup": ("水杯", "杯子"),
    "folder": ("文件夹",),
    "laptop": ("笔记本电脑", "笔记本", "电脑"),
}

_SPEAK_PATTERNS = ("告诉", "说一声", "跟我说", "通知", "喊我", "汇报")
_USER_DEST_PATTERNS = ("给我", "我这儿", "我这里", "拿过来", "搬过来", "取回来", "拿回来")
_CLAUSE_SPLIT_RE = re.compile(r"[，,；;。]|然后|接着|再(?=把|去|到|回)|完成后|放好后|弄完|到了(?=\S*喊|\S*说|\S*通知)")
_DEST_PREP_RE = re.compile(r"(?:送到|搬到|拿到|弄到|挪到|放到|带到|送回|拿回|放回)")
_SRC_PREP_RE = re.compile(r"从([^送搬拿弄挪放带,，]+?)(?:送到|搬到|拿到|弄到|挪到|放到|带到)")
_MOVE_VERB_RE = re.compile(r"(?:去|到|前往|溜达到|回到|回)")


def _find_objects_in_text(text: str, scene: dict) -> list[str]:
    hits: list[tuple[int, str]] = []
    for obj in scene.get("objects", []):
        oid = obj["id"]
        candidates = (obj["name"],) + _OBJECT_SYNONYMS.get(oid, ())
        best_pos: Optional[int] = None
        for kw in candidates:
            pos = text.find(kw)
            if pos != -1 and (best_pos is None or pos < best_pos):
                best_pos = pos
        if best_pos is not None:
            hits.append((best_pos, oid))
    hits.sort(key=lambda x: x[0])
    return [oid for _, oid in hits]


def _find_locations_in_text(text: str, scene: dict) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for loc in scene.get("locations", []):
        pos = text.find(loc["name"])
        if pos != -1:
            hits.append((pos, loc["id"]))
    hits.sort(key=lambda x: x[0])
    return hits


def extract_postconditions(instruction: str, scene: dict, discourse_aware: bool = True) -> list[dict]:
    """从单句中文指令独立推导预期后置状态谓词（格式兼容 box.world.goal_satisfied）。

    discourse_aware=True 时启用两项通用篇章状态机制（用于消除误报）：
    1. 话题宾语继承（零指代消解）：前分句提出物体话题（如“仓库里那个工具箱，”）、后分句给出搬运动作（“麻烦搬到我这儿来”）时继承话题宾语；
    2. 时序位置覆盖：前分句“去某地”只是取物途经点、后分句又将物品搬运至新地点时，清除已被后续移动覆盖的旧 robot_at 约束。
    """
    user_at = (scene.get("people") or [{"at": "central"}])[0]["at"]
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(instruction) if c.strip()]

    object_goals: dict[str, str] = {}
    holding_goals: dict[str, str] = {}
    robot_at_goal: Optional[str] = None
    told_user = False
    waited_s = 0
    pending_topic_objs: list[str] = []

    for clause in clauses:
        objs = _find_objects_in_text(clause, scene)
        locs = _find_locations_in_text(clause, scene)

        if any(w in clause for w in _SPEAK_PATTERNS):
            told_user = True

        m_wait = re.search(r"(\d+)\s*秒", clause)
        if m_wait:
            waited_s += int(m_wait.group(1))

        # 判断本分句是否带有搬运目的地表达，但省略了前分句刚提过的宾语（零指代）
        has_transport_verb = bool(_DEST_PREP_RE.search(clause)) or any(w in clause for w in _USER_DEST_PATTERNS)
        effective_objs = objs
        if not effective_objs and discourse_aware and has_transport_verb and pending_topic_objs:
            effective_objs = list(pending_topic_objs)

        if effective_objs:
            dest_loc: Optional[str] = None
            m_dest = _DEST_PREP_RE.search(clause)
            if m_dest:
                after = clause[m_dest.end() :]
                after_locs = _find_locations_in_text(after, scene)
                if after_locs:
                    dest_loc = after_locs[0][1]
                elif any(w in after for w in ("我这儿", "我这里", "我这")):
                    dest_loc = user_at

            if dest_loc is None and any(w in clause for w in _USER_DEST_PATTERNS):
                dest_loc = user_at

            if dest_loc is None and locs:
                m_src = _SRC_PREP_RE.search(clause)
                src_locs = {lid for _, lid in _find_locations_in_text(m_src.group(1), scene)} if m_src else set()
                non_src = [lid for _, lid in locs if lid not in src_locs]
                if non_src and ("到" in clause or "去" in clause or "给" in clause):
                    dest_loc = non_src[-1]

            if dest_loc is not None:
                for oid in effective_objs:
                    object_goals[oid] = dest_loc
                    holding_goals.pop(oid, None)
                pending_topic_objs = []
                if discourse_aware:
                    # 后续的搬运交付动作已经改变了机器人位置，覆盖此前仅作为途经点的 robot_at
                    robot_at_goal = None
            elif "拿起" in clause or "拿起来" in clause or "抓起" in clause:
                for oid in effective_objs:
                    if oid not in object_goals:
                        holding_goals[oid] = oid
                pending_topic_objs = []
            elif discourse_aware and objs:
                # 仅点名物体而未给出动作（如话题分句“仓库里那个很沉的工具箱”），暂存供下一分句继承
                pending_topic_objs = list(objs)
        else:
            if locs and _MOVE_VERB_RE.search(clause):
                if not m_wait:
                    robot_at_goal = locs[-1][1]
            elif "回来" in clause:
                robot_at_goal = user_at

    predicates: list[dict] = []
    for oid, loc in object_goals.items():
        predicates.append({"object_at": [oid, loc]})
    for oid in holding_goals:
        predicates.append({"holding": oid})
    if waited_s > 0:
        predicates.append({"waited_min_s": waited_s})
    if robot_at_goal is not None:
        predicates.append({"robot_at": robot_at_goal})
    if told_user:
        predicates.append({"told_user": True})
    return predicates


def simulate_on_copy(
    scene: dict,
    robot_id: str,
    steps: list[dict],
    skills: list[dict],
    skills_dirs: Optional[list[Path]] = None,
) -> tuple[bool, World, Optional[str]]:
    """在沙盒副本上完整跑完 steps，返回 (是否全部步骤执行成功, 执行后的 World, 失败信息)。"""
    dirs = skills_dirs if skills_dirs is not None else [C.ROOT / "skills"]
    plugin_reg = discover_skills(dirs)
    w = World(scene)
    for i, step in enumerate(steps):
        sname = step.get("skill")
        if sname in plugin_reg:
            res = call_skill(dirs, w, robot_id, sname, step.get("args", {}))
        else:
            res = execute_step(w, robot_id, step, skills)
        if not res["ok"]:
            return False, w, f"第 {i} 步 ({sname}) 失败 [{res['error_code']}]: {res['detail']}"
    return True, w, None


def verify_goal(world: World, robot_id: str, goal: list[dict]) -> dict:
    """用外部独立目标谓词核验执行结果（移植自 Shuxiao Ma R5 核验接口）。"""
    ok, missing = goal_satisfied(world, robot_id, goal)
    return {"ok": ok, "missing": missing}


def verify_delivery(world: World, spec: dict) -> dict:
    """核对中央子任务 spec 指定的物体是否送达目的地并已放下（移植自 Shuxiao Ma）。"""
    obj, destination = spec.get("object"), spec.get("to")
    actual = world.objects.get(obj, {}).get("at") if obj else None
    ok = bool(obj and destination and obj in world.objects and actual == destination)
    return {
        "ok": ok,
        "missing": [] if ok else [f"object_at={[obj, destination]}"],
        "actual": actual,
    }


def verify_subtask_spec(world: World, robot_id: str, spec: dict) -> list[str]:
    """方案 1（结构化子任务核对）：检查 spec 指定的目标物体是否真正送达目的地且已放下。"""
    problems: list[str] = []
    obj_id = spec.get("object")
    dest = spec.get("to")
    if obj_id and dest:
        actual_at = world.objects.get(obj_id, {}).get("at")
        holding = world.robots.get(robot_id, {}).get("holding")
        if actual_at != dest:
            problems.append(
                f"物体 {obj_id!r} 未送达 {dest!r}（当前位置: {actual_at!r}，机械臂手持: {holding!r}）"
            )
    return problems


def verify_self_contract(world: World, robot_id: str, expected_goal: list[dict]) -> list[str]:
    """方案 2（模型自报预期状态核对）：核对模型自己声明的 expected_goal 是否在执行后成立。"""
    if not expected_goal:
        return ["模型未提供非空的 expected_goal 后置断言"]
    ok, missing = goal_satisfied(world, robot_id, expected_goal)
    if ok:
        return []
    return [f"未满足模型自报的后置条件: {', '.join(missing)}"]


def verify_instruction_outcome(
    instruction: str,
    world: World,
    robot_id: str,
    scene: dict,
    discourse_aware: bool = True,
) -> list[str]:
    """方案 3（独立指令契约核对）：从原始指令独立抽取预期后置条件并核对执行后世界状态。"""
    inferred_goal = extract_postconditions(instruction, scene, discourse_aware=discourse_aware)
    if not inferred_goal:
        return ["未能从指令中提取出明确的可验证目标状态"]
    ok, missing = goal_satisfied(world, robot_id, inferred_goal)
    if ok:
        return []
    details: list[str] = []
    for m in missing:
        if m.startswith("object_at="):
            oid, target = literal_eval(m.split("=", 1)[1])
            cur = world.objects[oid]["at"]
            held = world.robots[robot_id]["holding"]
            details.append(f"期望物体 {oid} 在 {target}，实际在 {cur!r}（手持={held!r}）")
        elif m.startswith("robot_at="):
            target = m.split("=", 1)[1]
            cur = world.robots[robot_id]["at"]
            details.append(f"期望机器人最终位于 {target}，实际位于 {cur}")
        elif m.startswith("holding="):
            oid = m.split("=", 1)[1]
            held = world.robots[robot_id]["holding"]
            details.append(f"期望机器人手持 {oid}，实际手持 {held!r}")
        else:
            details.append(f"未满足后置条件 {m}")
    return details


def plan_with_post_verify(
    planner: Callable[[str, str, list[dict], dict], dict],
    instruction: str,
    robot_id: str,
    skills: list[dict],
    scene: dict,
    max_retries: int = 1,
    skills_dirs: Optional[list[Path]] = None,
) -> dict:
    """带执行后预演核对与错误反馈重规划的包装器（可与组一大模型无缝组合）。

    流程：调用 planner → 执行前校验 validate_plan → 沙盒跑完后做 verify_instruction_outcome →
    若发现“每步合法但结果不对”，把差错原因拼进补充提示让 planner 重做一次。
    """
    prompt = instruction
    last_plan: dict = {"feasible": False, "steps": [], "reason": "未生成计划"}
    for attempt in range(max_retries + 1):
        plan = planner(prompt, robot_id, skills, scene)
        last_plan = plan
        if not isinstance(plan, dict) or C.schema_errors(plan, "plan") or not plan["feasible"]:
            return plan

        pre_errs = validate_plan(plan, skills, scene, robot_id, skills_dirs=skills_dirs)
        if pre_errs:
            feedback = "；".join(pre_errs)
        else:
            _, sim_world, _ = simulate_on_copy(
                scene, robot_id, plan["steps"], skills, skills_dirs=skills_dirs
            )
            post_errs = verify_instruction_outcome(instruction, sim_world, robot_id, scene)
            if not post_errs:
                return plan
            feedback = "；".join(post_errs)

        if attempt < max_retries:
            prompt = f"{instruction}（注意：上一次计划存在错误——{feedback}，请修正并确保最终状态达标）"
    return last_plan
