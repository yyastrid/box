"""组三：执行前计划校验器（g3_validator）。

在真正改动世界状态前，拦截格式非法、未知 skill、错误参数以及在沙盒副本预演中违反物理前提的步骤。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from box import contracts as C
from box.world import World

from .skills_runtime import discover_skills, preview_step


def validate_plan(
    plan: dict,
    skills: list[dict],
    scene: dict,
    robot_id: str,
    skills_dirs: Optional[list[Path]] = None,
) -> list[str]:
    """检查决策模块输出的计划是否合法可执行；返回问题列表（空列表表示通过）。"""
    if not isinstance(plan, dict):
        return ["计划输出必须是 JSON 对象（dict）"]

    fmt_errs = C.schema_errors(plan, "plan")
    if fmt_errs:
        return [f"计划格式错误: {e}" for e in fmt_errs]

    robots = {r["id"] for r in scene.get("robots", [])}
    if robot_id not in robots:
        return [f"场景中不存在机器人 {robot_id!r}"]

    # feasible=False 且已通过 plan.schema.json 校验（steps 为空、reason 非空）属于合法的“拒绝执行”输出
    if plan["feasible"] is False:
        return []

    allowed = {s["name"]: s for s in skills}
    dirs = skills_dirs if skills_dirs is not None else [C.ROOT / "skills"]
    plugin_registry = discover_skills(dirs)

    sim_world = World(scene)
    problems: list[str] = []

    for idx, step in enumerate(plan["steps"]):
        sname = step.get("skill")
        sargs = step.get("args", {})

        if sname not in allowed:
            problems.append(f"第 {idx} 步: 未知或未允许的 skill {sname!r}")
            break

        arg_errs = C.args_errors(sargs, allowed[sname])
        if arg_errs:
            problems.append(f"第 {idx} 步 ({sname}) 参数不合法: {'; '.join(arg_errs)}")
            break

        res = preview_step(sim_world, robot_id, step, skills, plugin_registry)

        if not res["ok"]:
            problems.append(
                f"第 {idx} 步 ({sname}) 前提条件不满足 [{res['error_code']}]: {res['detail']}"
            )
            break

    return problems
