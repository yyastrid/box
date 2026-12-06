"""检查指令集：每条新增的指令提交前都要跑一遍，全部通过才能合进来。

  uv run python -m box.check_data
"""
from __future__ import annotations

import sys
from collections import Counter

from . import contracts as C
from .world import World, goal_satisfied, simulate_plan


def check(items: list[dict], scene: dict, skills: list[dict]) -> list[str]:
    problems = []
    ids = Counter(x.get("id") for x in items)
    for dup, n in ids.items():
        if n > 1:
            problems.append(f"编号重复：{dup}（{n} 次）")
    robots = {r["id"] for r in scene["robots"]}
    for it in items:
        tag = it.get("id", "?")
        for e in C.schema_errors(it, "instruction"):
            problems.append(f"{tag}: 格式 {e}")
        if it.get("robot") not in robots:
            problems.append(f"{tag}: 没有机器人 {it.get('robot')}")
            continue
        if it.get("feasible"):
            if not it.get("goal"):
                problems.append(f"{tag}: 能做的指令必须写目标谓词")
            if it.get("category") == "infeasible":
                problems.append(f"{tag}: category 是 infeasible，但 feasible=true")
            sim = simulate_plan(scene, it["robot"], it["reference_plan"], skills, world=World(scene))
            if not sim["ok"]:
                r = sim["results"][-1]
                problems.append(f"{tag}: 参考计划第 {sim['failed_step']} 步失败 {r['error_code']} {r['detail']}")
                continue
            ok, missing = goal_satisfied(sim["world"], it["robot"], it["goal"])
            if not ok:
                problems.append(f"{tag}: 参考计划执行完没满足目标 {missing}")
        else:
            if it.get("reference_plan") or it.get("goal"):
                problems.append(f"{tag}: 做不到的指令，goal 和 reference_plan 都应为空")
            if "why_infeasible" not in it:
                problems.append(f"{tag}: 做不到的指令要写 why_infeasible")
    return problems


def main() -> None:
    items = C.load_instructions()
    problems = check(items, C.load_scene(), C.load_skills())
    cnt = Counter((x["split"], x["category"]) for x in items)
    print(f"共 {len(items)} 条：" + "，".join(f"{s}/{c} {n}" for (s, c), n in sorted(cnt.items())))
    if problems:
        print("\n".join(problems))
        sys.exit(1)
    print("全部通过")


if __name__ == "__main__":
    main()
