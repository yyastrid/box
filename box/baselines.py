"""组一的朴素基线：只认场景里物体和地点的正式名称，按固定句式拼计划，不用任何模型。

用途是给模型一个“至少要明显超过”的对照：
  uv run python -m box.eval_plan --planner box.baselines:keyword_plan --split report --out results/g1/baseline.json
"""
from __future__ import annotations

import re

SPEAK_WORDS = ("告诉", "说一声", "跟我说", "通知", "喊我")
TO_USER_WORDS = ("给我", "我这儿", "我这里", "拿过来", "拿回来")


def _mentions(text: str, items: list[dict]) -> list[str]:
    hits = [(text.find(x["name"]), x["id"]) for x in items if x["name"] in text]
    return [i for _, i in sorted(hits)]


def keyword_plan(instruction: str, robot_id: str, skills: list[dict], scene: dict) -> dict:
    robot = next(r for r in scene["robots"] if r["id"] == robot_id)
    at = robot.get("at", robot["start"])
    objs = {o["id"]: o for o in scene["objects"]}
    obj_ids = _mentions(instruction, scene["objects"])
    locs = _mentions(instruction, scene["locations"])
    user_at = scene["people"][0]["at"]
    steps: list[dict] = []
    if len(obj_ids) == 1:
        o = objs[obj_ids[0]]
        if o["weight_kg"] > robot["payload_kg"]:
            return {"feasible": False, "steps": [], "reason": f"{o['name']}超过载重"}
        dest = [l for l in locs if l != o["at"]]
        if any(w in instruction for w in TO_USER_WORDS):
            dest.append(user_at)
        if o["at"] != at:
            steps.append({"skill": "navigate_to", "args": {"location": o["at"]}})
        steps.append({"skill": "pick", "args": {"object": o["id"]}})
        if dest:
            steps += [{"skill": "navigate_to", "args": {"location": dest[-1]}}, {"skill": "place", "args": {}}]
    elif not obj_ids and locs:
        steps.append({"skill": "navigate_to", "args": {"location": locs[-1]}})
    m = re.search(r"(\d+)\s*秒", instruction)
    if m and steps:
        steps.append({"skill": "wait", "args": {"seconds": int(m.group(1))}})
    if any(w in instruction for w in SPEAK_WORDS):
        steps.append({"skill": "speak", "args": {"text": "任务完成"}})
    if not steps:
        return {"feasible": False, "steps": [], "reason": "没有匹配到已知的物体、地点或动作"}
    return {"feasible": True, "steps": steps, "reason": "关键词规则"}
