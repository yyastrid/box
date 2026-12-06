"""数字世界：第一版 demo 里代替真机器人的“虚拟本体”，由负责人提供，三组共用。

分两层：
1. 本体接口（World 的 move / attach / detach / say / advance 等）：相当于机器人驱动，
   只改状态、不做检查。组三写的 skill 调用这一层，以后换成真机器人时只换这一层。
2. 规范语义（execute_step / simulate_plan）：每个 skill 什么时候成功、失败返回哪个失败码、
   耗时多少的“标准答案”。组一的评测、组二的报价规则、组三的一致性测试都以它为准。
"""
from __future__ import annotations

import copy
import math
from typing import Any, Optional

from . import contracts as C


class World:
    def __init__(self, scene: dict):
        self.scene = copy.deepcopy(scene)
        self.loc_xy = {l["id"]: tuple(l["xy"]) for l in scene["locations"]}
        self.objects = {o["id"]: dict(o) for o in scene["objects"]}          # at: 地点编号，或 None（在手上）
        # scene 可以是初始场景，也可以是 World.state() 给出的“当前场景”（带 at / holding）
        self.robots = {r["id"]: {**r, "at": r.get("at", r["start"]), "holding": r.get("holding")}
                       for r in scene["robots"]}
        self.durations = dict(scene["durations_s"])
        self.clock: dict[str, float] = {rid: 0.0 for rid in self.robots}      # 每台机器人自己的模拟时钟
        self.log: list[dict] = []                                           # 本体接口记下的事件（speak / place / wait）

    # ---- 本体接口（只改状态，不检查） ----
    def distance(self, a: str, b: str) -> float:
        (x1, y1), (x2, y2) = self.loc_xy[a], self.loc_xy[b]
        return math.hypot(x2 - x1, y2 - y1)

    def travel_time(self, robot_id: str, to: str) -> float:
        r = self.robots[robot_id]
        return self.distance(r["at"], to) / r["speed_mps"]

    def move(self, robot_id: str, to: str) -> None:
        self.robots[robot_id]["at"] = to

    def attach(self, robot_id: str, obj_id: str) -> None:
        self.objects[obj_id]["at"] = None
        self.robots[robot_id]["holding"] = obj_id

    def detach(self, robot_id: str) -> str:
        r = self.robots[robot_id]
        obj_id, r["holding"] = r["holding"], None
        self.objects[obj_id]["at"] = r["at"]
        self.log.append({"robot": robot_id, "event": "place", "object": obj_id, "at": r["at"]})
        return obj_id

    def say(self, robot_id: str, text: str) -> None:
        self.log.append({"robot": robot_id, "event": "speak", "text": text})

    def idle(self, robot_id: str, seconds: float) -> None:
        self.log.append({"robot": robot_id, "event": "wait", "seconds": seconds})

    def advance(self, robot_id: str, seconds: float) -> None:
        self.clock[robot_id] += seconds

    # ---- 查询 ----
    def state(self) -> dict:
        """当前状态，写成和 scene.json 一样的格式（给决策模块当“当前场景”用）。"""
        s = copy.deepcopy(self.scene)
        for o in s["objects"]:
            o["at"] = self.objects[o["id"]]["at"]
            holder = [rid for rid, r in self.robots.items() if r["holding"] == o["id"]]
            if holder:
                o["held_by"] = holder[0]
        for r in s["robots"]:
            r["at"] = self.robots[r["id"]]["at"]
            r["holding"] = self.robots[r["id"]]["holding"]
        return s


def _skill_index(skills: list[dict]) -> dict[str, dict]:
    return {s["name"]: s for s in skills}


def execute_step(world: World, robot_id: str, step: dict, skills: Optional[list[dict]] = None) -> dict:
    """规范语义：执行一步，返回 {ok, error_code, detail, duration_s}。

    检查顺序固定为：skill 是否存在 → 参数 → 目标是否存在 → 手上状态 → 是否在身边 → 重量。
    失败时不改变世界状态，耗时记 0。
    """
    skills = skills if skills is not None else C.load_skills()
    idx = _skill_index(skills)
    name, args = step.get("skill"), step.get("args", {})

    def fail(code: str, detail: str) -> dict:
        return {"ok": False, "error_code": code, "detail": detail, "duration_s": 0.0}

    if name not in idx:
        return fail(C.E_UNKNOWN_SKILL, f"没有名为 {name!r} 的 skill")
    errs = C.args_errors(args, idx[name])
    if errs:
        return fail(C.E_BAD_ARGS, "; ".join(errs))
    r = world.robots[robot_id]

    if name == "navigate_to":
        to = args["location"]
        if to not in world.loc_xy:
            return fail(C.E_UNKNOWN_TARGET, f"没有地点 {to!r}")
        t = world.travel_time(robot_id, to)
        world.move(robot_id, to)
    elif name == "pick":
        obj = args["object"]
        if obj not in world.objects:
            return fail(C.E_UNKNOWN_TARGET, f"没有物体 {obj!r}")
        if r["holding"] is not None:
            return fail(C.E_HANDS_FULL, f"手上已经拿着 {r['holding']}")
        if world.objects[obj]["at"] != r["at"]:
            return fail(C.E_NOT_HERE, f"{obj} 不在 {r['at']}")
        if world.objects[obj]["weight_kg"] > r["payload_kg"]:
            return fail(C.E_TOO_HEAVY, f"{obj} 重 {world.objects[obj]['weight_kg']}kg，超过载重 {r['payload_kg']}kg")
        t = world.durations["pick"]
        world.attach(robot_id, obj)
    elif name == "place":
        if r["holding"] is None:
            return fail(C.E_HANDS_EMPTY, "手上没有物体")
        t = world.durations["place"]
        world.detach(robot_id)
    elif name == "speak":
        t = world.durations["speak"]
        world.say(robot_id, args["text"])
    elif name == "wait":
        t = float(args["seconds"])
        world.idle(robot_id, t)
    else:  # 清单里有、但规范语义没定义的 skill（例如组三测试用的新 skill）
        return fail(C.E_UNKNOWN_SKILL, f"规范语义里没有定义 {name!r}")
    world.advance(robot_id, t)
    return {"ok": True, "error_code": None, "detail": "", "duration_s": round(t, 3)}


def simulate_plan(scene: dict, robot_id: str, steps: list[dict], skills: Optional[list[dict]] = None,
                  world: Optional[World] = None) -> dict:
    """从 scene（或给定的 world）出发按顺序执行 steps，遇到失败就停。"""
    w = world if world is not None else World(scene)
    results = []
    for i, step in enumerate(steps):
        res = execute_step(w, robot_id, step, skills)
        results.append(res)
        if not res["ok"]:
            return {"ok": False, "failed_step": i, "results": results, "world": w,
                    "duration_s": round(sum(x["duration_s"] for x in results), 3)}
    return {"ok": True, "failed_step": None, "results": results, "world": w,
            "duration_s": round(sum(x["duration_s"] for x in results), 3)}


def goal_satisfied(world: World, robot_id: str, goal: list[dict]) -> tuple[bool, list[str]]:
    """检查目标谓词。返回（是否全部满足，没满足的谓词列表）。"""
    missing = []
    r = world.robots[robot_id]
    events = [e for e in world.log if e["robot"] == robot_id]
    last_place = max([i for i, e in enumerate(events) if e["event"] == "place"], default=-1)
    for g in goal:
        (key, val), = g.items()
        if key == "object_at":
            ok = world.objects[val[0]]["at"] == val[1]
        elif key == "robot_at":
            ok = r["at"] == val
        elif key == "holding":
            ok = r["holding"] == val
        elif key == "told_user":   # 最后一次放下物体之后说过话
            ok = any(e["event"] == "speak" for e in events[last_place + 1:])
        elif key == "waited_min_s":
            ok = sum(e["seconds"] for e in events if e["event"] == "wait") >= val
        else:
            raise ValueError(f"不认识的目标谓词 {key}")
        if not ok:
            missing.append(f"{key}={val}")
    return (not missing), missing


def default_bid(spec: dict, robot_state: dict, scene: dict) -> Optional[float]:
    """第一版协商的默认报价规则：预计完成时刻（秒）。

    robot_state = {"robot_id", "at": 做完已接任务后所在地点, "busy_until_s": 已接任务预计做完的时刻}
    报价 = busy_until_s + 走到物体处 + pick + 走到目的地 + place。拿不动或目标不存在时返回 None。
    物体位置按传入的 scene 算：盒子应传入中央在 TASK 里附带的最新场景快照。
    """
    w = World(scene)
    obj, to = spec.get("object"), spec.get("to")
    if obj not in w.objects or to not in w.loc_xy:
        return None
    rob = w.robots[robot_state["robot_id"]]
    if w.objects[obj]["weight_kg"] > rob["payload_kg"]:
        return None
    src = w.objects[obj]["at"]
    if src is None:            # 物体正在别的机器人手上，现在没法报价
        return None
    speed = rob["speed_mps"]
    cost = (w.distance(robot_state["at"], src) / speed + w.durations["pick"]
            + w.distance(src, to) / speed + w.durations["place"])
    return round(robot_state["busy_until_s"] + cost, 3)


def initial_robot_state(scene: dict, robot_id: str) -> dict:
    r = next(x for x in scene["robots"] if x["id"] == robot_id)
    return {"robot_id": robot_id, "at": r["start"], "busy_until_s": 0.0}


def apply_spec(scene: dict, robot_id: str, spec: dict) -> dict:
    """返回一份新场景：假设 robot_id 已完成“把 spec.object 送到 spec.to”。"""
    s = copy.deepcopy(scene)
    for o in s["objects"]:
        if o["id"] == spec["object"]:
            o["at"] = spec["to"]
            o.pop("held_by", None)
    for r in s["robots"]:
        if r["id"] == robot_id:
            r["at"], r["holding"] = spec["to"], None
    return s


def merge_state(scene: dict, state: dict, task_id: Optional[str] = None) -> dict:
    """中央收到 RESULT 后，把盒子回报的状态并进权威场景，返回新场景。

    state = {"robot": {"id", "at", "holding"}, "objects": {物体编号: 地点编号或 None}}
    并把 task_id 记进场景的 merged_tasks，盒子据此判断快照是否已经包含自己回报过的变化。
    """
    s = copy.deepcopy(scene)
    if task_id is not None:
        s["merged_tasks"] = list(s.get("merged_tasks", [])) + [task_id]
    rob = state["robot"]
    for r in s["robots"]:
        if r["id"] == rob["id"]:
            r["at"], r["holding"] = rob["at"], rob["holding"]
    for o in s["objects"]:
        if o["id"] in state["objects"]:
            o["at"] = state["objects"][o["id"]]
            if o["at"] is None:
                o["held_by"] = rob["id"]
            else:
                o.pop("held_by", None)
    return s


def report_state(world: "World", robot_id: str, objects: list[str]) -> dict:
    """盒子做完一个子任务后要回报的状态：自己的位置和手上的东西，以及这次碰过的物体在哪。"""
    r = world.robots[robot_id]
    return {"robot": {"id": robot_id, "at": r["at"], "holding": r["holding"]},
            "objects": {o: world.objects[o]["at"] for o in objects if o in world.objects}}


def sync_world(world: "World", scene: dict, robot_id: str, pending: Optional[dict] = None) -> None:
    """盒子开始执行前，用中央的场景快照更新自己的数字世界。

    快照可能是旧的：拍卖这个子任务时，本盒子上一个子任务的 RESULT 可能还没到中央。
    所以 pending 记着“本盒子回报过、但中央还没并进去的物体 -> 那次的 task_id”：
    - 这些物体以本盒子自己的状态为准；快照的 merged_tasks 里出现了那个 task_id，说明中央已追上，就从 pending 删掉；
    - 其余物体（不在自己手上的）和别的机器人，以快照为准。
    """
    pending = pending if pending is not None else {}
    merged = set(scene.get("merged_tasks", []))
    for obj, tid in list(pending.items()):
        if tid in merged:
            del pending[obj]
    held = world.robots[robot_id]["holding"]
    for o in scene["objects"]:
        if o["id"] != held and o["id"] not in pending and o["id"] in world.objects:
            world.objects[o["id"]]["at"] = o["at"]
    for r in scene["robots"]:
        if r["id"] != robot_id and r["id"] in world.robots:
            world.robots[r["id"]]["at"] = r.get("at", r["start"])
            world.robots[r["id"]]["holding"] = r.get("holding")


def pick_winner(bids: dict[str, Optional[float]]) -> Optional[str]:
    """默认协商规则：每个盒子收齐大家的报价后，都用这条规则各自算出同一个中标者。

    报价最低的中标；报价相同按盒子编号的字典序；全都报 None（做不了）则没人中标。
    """
    valid = {rid: b for rid, b in bids.items() if b is not None}
    if not valid:
        return None
    return min(sorted(valid), key=lambda rid: valid[rid])


def reference_allocation(scene: dict, subtasks: list[dict], robots: list[str]) -> dict[str, Any]:
    """按默认规则协商，得到“规则下应有的”分配结果（组二、组三的测试拿它对照）。

    按文件顺序处理每个子任务（假设前面的都会成功）：各盒子用当时的场景报 default_bid，用 pick_winner 定中标者。
    分出去的子任务按完成后的效果更新场景。
    """
    states = {rid: initial_robot_state(scene, rid) for rid in robots}
    cur = copy.deepcopy(scene)
    out: dict[str, Any] = {}
    for t in subtasks:
        bids = {rid: default_bid(t["spec"], states[rid], cur) for rid in robots}
        winner = pick_winner(bids)
        out[t["task_id"]] = winner
        if winner is None:
            continue
        states[winner] = {"robot_id": winner, "at": t["spec"]["to"], "busy_until_s": bids[winner]}
        cur = apply_spec(cur, winner, t["spec"])
    return out


def expected_objects(scene: dict, subtasks: list[dict]) -> dict[str, Optional[str]]:
    """所有子任务都成功后，各物体应在的位置。"""
    pos = {o["id"]: o["at"] for o in scene["objects"]}
    for t in subtasks:
        pos[t["spec"]["object"]] = t["spec"]["to"]
    return pos
