"""组三研究题 R5（g3_r5_verify）：执行后结果核对器与闭环反馈重规划。

解决“每一步物理上都合法（通过 g3_validate_plan），但执行完结果与任务目标不符”的静默错误盲区。
提供三种核对模式供实验对比与实际接入：
1. verify_subtask_spec：基于结构化子任务 spec（中央侧或盒子侧核对物体是否到达目的地并放下）；
2. verify_self_contract：核对决策模块自报的 expected_goal（检验“言行不一”类漏步错误）；
3. verify_instruction_outcome：从原始中文和任务开始时的场景抽取目标，核对沙盒终态。
"""
from __future__ import annotations

import copy
import math
import re
from ast import literal_eval
from dataclasses import dataclass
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
_LOCATION_SYNONYMS = {"meeting": ("开会的地方", "开会的房间", "开会的地点")}
_CLAUSE_SPLIT_RE = re.compile(
    r"[，,；;。]|然后|接着|再(?=把|去|到|回)|完成后|放好后|弄完|办完以后|到了(?=\S*喊|\S*说|\S*通知)"
)
_DELIVERY_RE = re.compile(r"[送搬拿弄挪放带捎取交](?:到|回|给|过来)|送往")
_MOVE_VERB_RE = re.compile(r"去|到|前往|回")
_ORIGINAL_RE = re.compile(r"原本|原来|最初|起初")
_EXTREME_RE = re.compile(r"最([沉重轻])")
_THERE_RE = re.compile(r"那边|那儿|那里|同一(?:个)?地方")
_START_RE = re.compile(r"起点|出发点|出发地|(?:最开始|最初|原来)出发的(?:地点|地方|位置)")
_ABILITY_BRANCH_RE = re.compile(r"(?:^|[，,；;])(?:如果|若)?[拿搬](得动|不动)就")


class _UnresolvedGoal(ValueError):
    """给定指令与场景不足以确定验收目标。"""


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
        names = (loc["name"],) + _LOCATION_SYNONYMS.get(loc["id"], ())
        matches = [text.index(name) for name in names if name in text]
        if matches:
            hits.append((min(matches), loc["id"]))
    return sorted(hits)


def _unique(ids: list[str], description: str) -> str:
    if len(ids) != 1:
        choices = "、".join(ids) or "无"
        raise _UnresolvedGoal(f"无法唯一确定“{description}”，候选为{choices}")
    return ids[0]


def _objects_for(phrase: str, scene: dict, last_location: Optional[str] = None) -> list[str]:
    named = _find_objects_in_text(phrase, scene)
    extreme = _EXTREME_RE.search(phrase)
    implicit_item = re.search(r"物品|物体|东西|设备|那件|那个|那样", phrase)
    initial_item = _ORIGINAL_RE.search(phrase) and implicit_item and not named
    if not (extreme or "唯一" in phrase or initial_item):
        return named

    candidates = scene["objects"]
    locations = _find_locations_in_text(phrase, scene)
    if locations:
        source = _unique([loc for _, loc in locations], phrase)
        candidates = [o for o in candidates if o["at"] == source]
    elif _THERE_RE.search(phrase) and last_location is None:
        raise _UnresolvedGoal(f"无法确定“{phrase}”指的地点")
    elif last_location and not re.search(r"全楼|整栋楼|全场|所有地点", phrase):
        candidates = [o for o in candidates if o["at"] == last_location]
    if named:
        candidates = [o for o in candidates if o["id"] in named]
    if extreme and candidates:
        choose = min if extreme[1] == "轻" else max
        weight = choose(o["weight_kg"] for o in candidates)
        candidates = [o for o in candidates if o["weight_kg"] == weight]
    return [_unique([o["id"] for o in candidates], phrase)]


def _robot(scene: dict, robot_id: Optional[str]) -> dict:
    robots = [r for r in scene["robots"] if robot_id is None or r["id"] == robot_id]
    if len(robots) != 1:
        raise _UnresolvedGoal("判断载重或出发点需要指定执行这条指令的机器人")
    return robots[0]


def _can_lift(oid: str, scene: dict, robot_id: Optional[str]) -> bool:
    obj = next(o for o in scene["objects"] if o["id"] == oid)
    return obj["weight_kg"] <= _robot(scene, robot_id)["payload_kg"]


def _active_branch(text: str, scene: dict, robot_id: Optional[str]) -> tuple[str, list[str]]:
    """条件取值来自起始场景。条件中点过名的物体可供所选分支里的“它”引用。"""
    ability = list(_ABILITY_BRANCH_RE.finditer(text))
    if ability:
        topic = _unique(_objects_for(text[:ability[0].start()], scene), "要搬动的物体")
        can_lift = _can_lift(topic, scene, robot_id)
        for i, branch in enumerate(ability):
            if (branch[1] == "得动") == can_lift:
                end = ability[i + 1].start() if i + 1 < len(ability) else len(text)
                return text[branch.end():end], [topic]
        raise _UnresolvedGoal("指令没有给出当前载重条件下要做的动作")

    if not text.startswith(("如果", "假如", "若")):
        return text, []
    parts = re.split(r"[；;，,]?(?:否则|不然)", text, maxsplit=1)
    branch = re.fullmatch(r"(?:如果|假如|若)(.+?)(?:[，,](?:那么|就)?|就)(.+)", parts[0])
    if not branch:
        raise _UnresolvedGoal("无法分辨条件和条件成立时的动作")
    condition, action = branch.groups()
    lift = re.fullmatch(r"(.+?)[拿搬](得动|不动)", condition)
    if lift:
        oid = _unique(_objects_for(lift[1], scene), lift[1])
        satisfied = _can_lift(oid, scene, robot_id) == (lift[2] == "得动")
    else:
        relation = re.fullmatch(r"(.+?)(不在|在|没有|有)(.+)", condition)
        if not relation:
            raise _UnresolvedGoal(f"无法判断条件“{condition}”")
        left, verb, right = relation.groups()
        subject, place = (right, left) if verb in ("有", "没有") else (left, right)
        oid = _unique(_objects_for(subject, scene), subject)
        location = _unique([loc for _, loc in _find_locations_in_text(place, scene)], place)
        obj = next(o for o in scene["objects"] if o["id"] == oid)
        satisfied = (obj["at"] == location) == (verb in ("有", "在"))
    if satisfied:
        return action, [oid]
    if len(parts) == 2:
        return parts[1], [oid]
    raise _UnresolvedGoal("条件未成立，指令没有给出后续动作")


def _destination(
    phrase: str, scene: dict, robot_id: Optional[str], user_at: str, last_location: Optional[str],
) -> Optional[str]:
    if _START_RE.search(phrase):
        return _robot(scene, robot_id)["start"]
    original = _ORIGINAL_RE.search(phrase)
    if original and re.match(r"(?:所在|的?(?:那个|那间)?(?:房间|地方|地点|位置))", phrase[original.end():]):
        oid = _unique(_find_objects_in_text(phrase[:original.start()], scene), phrase)
        obj = next(o for o in scene["objects"] if o["id"] == oid)
        if obj["at"] is None:
            raise _UnresolvedGoal(f"任务开始时 {oid} 没有所在房间")
        return obj["at"]
    locations = _find_locations_in_text(phrase, scene)
    if locations:
        return _unique([loc for _, loc in locations], phrase)
    if _THERE_RE.search(phrase):
        if last_location is None:
            raise _UnresolvedGoal(f"“{phrase}”缺少先前提到的地点")
        return last_location
    if any(w in phrase for w in ("给我", "我这", "这儿", "这里", "回来")):
        return user_at
    return None


def _inherited_cargo(subject: str, topics: list[str]) -> list[str]:
    explicit = re.search(r"[把将](.+)", subject)
    if explicit and not re.fullmatch(r"(?:它们?(?:俩|两个)?|这件|那件)(?:也|都|一起)?", explicit[1]):
        raise _UnresolvedGoal(f"无法识别要搬的物体“{explicit[1]}”")
    if len(topics) > 1 and re.search(r"它(?!们|俩)|这件|那件", subject):
        raise _UnresolvedGoal(f"“{subject}”可能指{'、'.join(topics)}中的任意一件")
    return topics


def _instruction_goals(
    instruction: str, scene: dict, discourse_aware: bool, robot_id: Optional[str],
) -> list[dict]:
    user_at = (scene.get("people") or [{"at": "central"}])[0]["at"]
    action, topics = _active_branch("".join(instruction.split()), scene, robot_id)
    object_goals: dict[str, str] = {}
    holding_goals: dict[str, str] = {}
    last_location: Optional[str] = None
    robot_at_goal: Optional[str] = None
    told_user = False
    waited_s = 0

    for clause in filter(None, _CLAUSE_SPLIT_RE.split(action)):
        if any(w in clause for w in _SPEAK_PATTERNS):
            told_user = True
        wait = re.search(r"(\d+)秒", clause)
        if wait:
            waited_s += int(wait[1])

        delivery = _DELIVERY_RE.search(clause)
        if delivery is None and "给我" in clause and not clause.startswith("给我"):
            delivery = re.search("给(?=我)", clause)
        # “送到水杯原本所在的房间”里的水杯描述地点，并非又一件待搬物体。
        subject = clause[:delivery.start()] if delivery else clause
        objs = _objects_for(subject, scene, last_location)
        if objs:
            topics = objs
        if delivery or "放下" in clause:
            cargo = objs or (_inherited_cargo(subject, topics) if discourse_aware else [])
            target = clause[delivery.end():] if delivery else clause
            dest = _destination(target, scene, robot_id, user_at, last_location)
            if dest is None and delivery and any(w in clause[delivery.start():] for w in _USER_DEST_PATTERNS):
                dest = user_at
            if dest is None and "放下" in clause and delivery is None:
                dest = last_location
            if cargo and dest:
                for oid in cargo:
                    object_goals[oid] = dest
                    holding_goals.pop(oid, None)
                last_location = dest
                if discourse_aware:
                    robot_at_goal = None
            elif discourse_aware:
                raise _UnresolvedGoal(f"无法确定“{clause}”中要搬的物体或送达地点")
            elif not cargo and _find_locations_in_text(target, scene):
                # 旧的逐分句消融将没有宾语的“挪到某地”当作机器人移动。
                robot_at_goal = dest
        elif any(w in clause for w in ("拿起", "抓起", "带上")):
            cargo = objs or (_inherited_cargo(subject, topics) if discourse_aware else [])
            if not cargo and discourse_aware:
                raise _UnresolvedGoal(f"无法确定“{clause}”中要拿起的物体")
            for oid in cargo:
                holding_goals[oid] = oid
                object_goals.pop(oid, None)
        elif _MOVE_VERB_RE.search(clause):
            dest = _destination(clause, scene, robot_id, user_at, last_location)
            if dest:
                last_location = dest
                if not wait:
                    robot_at_goal = dest
            elif discourse_aware:
                raise _UnresolvedGoal(f"无法确定“{clause}”中要前往的地点")

    predicates = [{"object_at": [oid, loc]} for oid, loc in object_goals.items()]
    predicates.extend({"holding": oid} for oid in holding_goals)
    if waited_s > 0:
        predicates.append({"waited_min_s": waited_s})
    if robot_at_goal is not None:
        predicates.append({"robot_at": robot_at_goal})
    if told_user:
        predicates.append({"told_user": True})
    return predicates


def extract_postconditions(
    instruction: str, scene: dict, discourse_aware: bool = True, *, robot_id: Optional[str] = None,
) -> list[dict]:
    """从起始场景推导目标。载重与返程依赖 robot_id，指代不明确时返回空列表。

    discourse_aware=False 关闭跨分句话题继承与途经点覆盖，用于原有消融实验。
    """
    try:
        return _instruction_goals(instruction, scene, discourse_aware, robot_id)
    except _UnresolvedGoal:
        return []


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
    try:
        inferred_goal = _instruction_goals(instruction, scene, discourse_aware, robot_id)
    except _UnresolvedGoal as exc:
        return [str(exc)]
    if not inferred_goal:
        return ["未能从指令中提取出明确的可验证目标状态"]
    return _goal_errors(world, robot_id, inferred_goal)


def _goal_errors(world: World, robot_id: str, goal: list[dict]) -> list[str]:
    try:
        missing = verify_goal(world, robot_id, goal)["missing"]
    except KeyError as exc:
        return [f"执行后的场景缺少核验所需的实体或状态：{exc}"]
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


@dataclass(frozen=True)
class VerificationTarget:
    """本次任务确定的验收依据，预演、返工和实际结果核验都可以使用。"""

    source: str
    goal: list[dict]
    error: Optional[str] = None

    def check(self, world: World, robot_id: str, *, log_start: int = 0) -> dict:
        if self.error:
            missing = [self.error]
        elif self.source == "spec":
            obj, dest = self.goal[0]["object_at"]
            delivery = verify_delivery(world, {"object": obj, "to": dest})
            missing = [] if delivery["ok"] else [f"期望物体 {obj} 在 {dest}，实际在 {delivery['actual']!r}"]
            if len(self.goal) > 1:
                sliced = world
                if log_start:
                    sliced = copy.copy(world)
                    sliced.log = world.log[log_start:]
                missing.extend(_goal_errors(sliced, robot_id, self.goal[1:]))
        else:
            if log_start:
                # 同一盒子连续接单时，前一单的发言和等待不能抵扣本单的要求。
                world = copy.copy(world)
                world.log = world.log[log_start:]
            missing = _goal_errors(world, robot_id, self.goal)
        return {"source": self.source, "ok": not missing, "missing": missing}


def _annotation_error(goal: object, scene: dict) -> Optional[str]:
    if not isinstance(goal, list):
        return "任务标注 goal 应为目标列表"
    objects = [o["id"] for o in scene["objects"]]
    locations = [loc["id"] for loc in scene["locations"]]
    for predicate in goal:
        if not isinstance(predicate, dict) or len(predicate) != 1:
            return f"任务标注中的目标格式错误：{predicate!r}"
        (key, value), = predicate.items()
        if key == "object_at":
            valid = (isinstance(value, list) and len(value) == 2
                     and value[0] in objects and value[1] in locations)
        elif key == "robot_at":
            valid = value in locations
        elif key == "holding":
            valid = value is None or value in objects
        elif key == "told_user":
            valid = value is True
        elif key == "waited_min_s":
            valid = (type(value) in (int, float) and value >= 0
                     and (isinstance(value, int) or math.isfinite(value)))
        else:
            valid = False
        if not valid:
            return f"任务标注中的条件或场景实体无效：{predicate!r}"
    return None


def instruction_text(task: str | dict) -> str:
    """题库条目使用 instruction，中央子任务使用 text。"""
    return task if isinstance(task, str) else task.get("text") or task.get("instruction", "")


def _spec_side_goals(text: str, scene: dict, robot_id: str) -> list[dict]:
    """单件送达 spec 只表达 {object, to}；若原句还要求等待、汇报或送完返程，一并补入验收条件。"""
    cleaned = "".join(text.split())
    if not cleaned:
        return []
    try:
        inferred = _instruction_goals(cleaned, scene, True, robot_id)
    except _UnresolvedGoal:
        inferred = []
    if inferred:
        has_delivery = any("object_at" in g for g in inferred)
        extras: list[dict] = []
        for g in inferred:
            if "waited_min_s" in g or "told_user" in g:
                extras.append(g)
            elif "robot_at" in g and has_delivery:
                extras.append(g)
        return extras

    try:
        branch_text, _ = _active_branch(cleaned, scene, robot_id)
    except _UnresolvedGoal:
        branch_text = cleaned
    waited_s = sum(int(m[1]) for m in re.finditer(r"(\d+)秒", branch_text))
    told_user = any(w in branch_text for w in _SPEAK_PATTERNS)
    extras = []
    if waited_s > 0:
        extras.append({"waited_min_s": waited_s})
    if told_user:
        extras.append({"told_user": True})
    return extras


def select_verification_target(task: str | dict, robot_id: str, scene: dict) -> VerificationTarget:
    """仅使用任务方随本次任务提供的标注，按完整 goal、送达 spec（补全原句附加条件）、中文指令的顺序选取。"""
    if not any(r["id"] == robot_id for r in scene.get("robots", [])):
        return VerificationTarget("robot", [], f"任务场景中没有机器人 {robot_id}")
    if isinstance(task, dict):
        if task.get("robot", robot_id) != robot_id:
            return VerificationTarget("robot", [], f"任务指定了 {task['robot']}，当前为 {robot_id}")
        if task.get("feasible") is False:
            reason = task.get("why_infeasible") or "任务方标为不可行"
            return VerificationTarget("feasible", [], f"任务标注为不可行：{reason}")
        goal = task.get("goal")
        if goal is not None and goal != []:
            error = _annotation_error(goal, scene)
            return VerificationTarget("goal", [] if error else copy.deepcopy(goal), error)
        spec = task.get("spec")
        if spec is not None and spec != {}:
            if not isinstance(spec, dict):
                return VerificationTarget("spec", [], "中央送达标注 spec 应包含 object 和 to")
            goal = [{"object_at": [spec.get("object"), spec.get("to")]}]
            error = _annotation_error(goal, scene)
            if not error:
                goal.extend(_spec_side_goals(instruction_text(task), scene, robot_id))
            return VerificationTarget("spec", goal, error)

    try:
        goal = _instruction_goals(instruction_text(task), scene, True, robot_id)
    except _UnresolvedGoal as exc:
        return VerificationTarget("instruction", [], str(exc))
    return VerificationTarget("instruction", goal, None if goal else "未能从指令中提取出明确的可验证目标状态")


def plan_with_post_verify(
    planner: Callable[[str, str, list[dict], dict], dict],
    instruction: str | dict,
    robot_id: str,
    skills: list[dict],
    scene: dict,
    max_retries: int = 1,
    skills_dirs: Optional[list[Path]] = None,
) -> dict:
    """带执行后预演核对与错误反馈重规划的包装器（可与组一大模型无缝组合）。

    传入题库条目或中央子任务时优先用任务方标注，传入原句时独立推导目标。
    规划器接收中文指令；默认允许一次根据核验差错重新规划。
    """
    target = select_verification_target(instruction, robot_id, scene)
    if target.error and target.source != "instruction":
        return {"feasible": False, "steps": [], "reason": target.error}
    text = instruction_text(instruction)
    prompt = text
    feedback = "没有生成通过核验的计划"
    for attempt in range(max_retries + 1):
        plan = planner(prompt, robot_id, skills, copy.deepcopy(scene))
        if not isinstance(plan, dict) or C.schema_errors(plan, "plan"):
            errors = ["规划器返回的计划格式不合法"]
        elif not plan["feasible"]:
            if not isinstance(instruction, dict) or instruction.get("feasible") is not True:
                return plan
            errors = [f"任务方标注本题可行，但规划器回复不可行（{plan['reason']}）"]
        else:
            errors = validate_plan(plan, skills, scene, robot_id, skills_dirs=skills_dirs)
            if not errors:
                ok, sim_world, error = simulate_on_copy(
                    scene, robot_id, plan["steps"], skills, skills_dirs=skills_dirs
                )
                if ok:
                    errors = target.check(sim_world, robot_id)["missing"]
                else:
                    errors = [error or "沙盒执行失败"]
        if not errors:
            return plan
        feedback = "；".join(errors)

        if attempt < max_retries:
            prompt = f"{text}（注意：上一次计划存在错误——{feedback}，请修正并确保最终状态达标）"
    return {"feasible": False, "steps": [], "reason": f"未生成通过核验的计划。{feedback}"}
