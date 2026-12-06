"""组一的统一评测：所有人用同一把尺子，结果才能放在一起比。

用法：
  uv run python -m box.eval_plan --planner g1.planner:plan --split report --tag "qwen-2b-q4 / 约束输出" \
      --out results/g1/plan_qwen2b_q4.json

评分规则（写进任务书，改动要三组同意）：
- 格式合格：输出符合 schemas/plan.schema.json。
- 能做的指令：格式合格、feasible=true，并且在数字世界里从初始场景执行整条计划不出错、执行完满足全部目标谓词，才算成功。
  （按执行结果判，不要求和参考计划一模一样；参考计划只用来算“与参考一致”这项辅助指标。）
- 做不到的指令：格式合格且 feasible=false 才算成功。
- 时延：每条指令调用 planner 的墙钟时间，报告 P50 / P95 / 最大值。
"""
from __future__ import annotations

import argparse
import importlib
import json
import math
import platform
import time
from collections import defaultdict
from pathlib import Path
from typing import Callable

from . import contracts as C
from .world import World, goal_satisfied, simulate_plan


def load_planner(spec: str) -> Callable:
    mod, _, fn = spec.partition(":")
    return getattr(importlib.import_module(mod), fn or "plan")


def percentile(xs: list[float], p: float) -> float:
    if not xs:
        return float("nan")
    s = sorted(xs)
    k = max(0, math.ceil(p / 100 * len(s)) - 1)
    return s[k]


def _norm(steps: list[dict]) -> list:
    """比较“与参考一致”时忽略 speak 的具体内容。"""
    return [(s.get("skill"), None if s.get("skill") == "speak" else s.get("args")) for s in steps]


def score_item(item: dict, pred, scene: dict, skills: list[dict]) -> dict:
    rec = {"id": item["id"], "category": item["category"], "feasible": item["feasible"]}
    errs = C.schema_errors(pred, "plan") if isinstance(pred, dict) else ["输出不是 JSON 对象"]
    rec["format_ok"] = not errs
    rec["format_errors"] = errs[:3]
    if errs:
        rec["success"] = False
        return rec
    if not item["feasible"]:
        rec["success"] = pred["feasible"] is False
        rec["predicted_feasible"] = pred["feasible"]
        return rec
    rec["predicted_feasible"] = pred["feasible"]
    if not pred["feasible"]:
        rec["success"] = False
        return rec
    sim = simulate_plan(scene, item["robot"], pred["steps"], skills, world=World(scene))
    ok_goal, missing = goal_satisfied(sim["world"], item["robot"], item["goal"]) if sim["ok"] else (False, [])
    rec.update({"executed_ok": sim["ok"], "goal_ok": ok_goal, "missing_goals": missing,
                "failed_step": sim["failed_step"],
                "error_code": None if sim["ok"] else sim["results"][-1]["error_code"],
                "exact_match": _norm(pred["steps"]) == _norm(item["reference_plan"]),
                "success": sim["ok"] and ok_goal})
    return rec


def evaluate(planner: Callable, items: list[dict], scene: dict, skills: list[dict], verbose=True) -> dict:
    records = []
    for item in items:
        t0 = time.perf_counter()
        try:
            pred, exc = planner(item["instruction"], item["robot"], skills, scene), None
        except Exception as e:  # noqa: BLE001  决策模块出错也算这条失败，评测继续
            pred, exc = None, f"{type(e).__name__}: {e}"
        latency = time.perf_counter() - t0
        rec = score_item(item, pred, scene, skills)
        rec["latency_s"] = round(latency, 3)
        if exc:
            rec["exception"] = exc
        rec["prediction"] = pred
        records.append(rec)
        if verbose:
            print(f"{item['id']:>5} {'✓' if rec['success'] else '✗'} {latency:6.2f}s  {item['instruction']}")
    by_cat = defaultdict(list)
    for r in records:
        by_cat[r["category"]].append(r["success"])
    lat = [r["latency_s"] for r in records]
    feas = [r for r in records if r["feasible"]]
    infeas = [r for r in records if not r["feasible"]]
    return {
        "n": len(records),
        "success_rate": round(sum(r["success"] for r in records) / max(1, len(records)), 4),
        "feasible_success_rate": round(sum(r["success"] for r in feas) / max(1, len(feas)), 4),
        "infeasible_detect_rate": round(sum(r["success"] for r in infeas) / max(1, len(infeas)), 4),
        "format_ok_rate": round(sum(r["format_ok"] for r in records) / max(1, len(records)), 4),
        "exact_match_rate": round(sum(r.get("exact_match", False) for r in feas) / max(1, len(feas)), 4),
        "by_category": {k: round(sum(v) / len(v), 4) for k, v in sorted(by_cat.items())},
        "latency_s": {"p50": percentile(lat, 50), "p95": percentile(lat, 95), "max": max(lat, default=float("nan"))},
        "records": records,
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="组一统一评测")
    ap.add_argument("--planner", required=True, help="模块:函数，例如 g1.planner:plan")
    ap.add_argument("--split", default="report", choices=["tune", "report", "all"])
    ap.add_argument("--tag", default="", help="写清模型、参数量、量化、调用方式等")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    items = C.load_instructions(None if a.split == "all" else a.split)
    if a.limit:
        items = items[: a.limit]
    res = evaluate(load_planner(a.planner), items, C.load_scene(), C.load_skills())
    res["meta"] = {"planner": a.planner, "split": a.split, "tag": a.tag,
                   "machine": f"{platform.system()} {platform.machine()} {platform.processor()}",
                   "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "records"}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
