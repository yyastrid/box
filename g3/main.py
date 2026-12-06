"""组三：盒子命令行启动入口（g3_box & int_demo0 拼接入口）。

标准启动示例（使用替身）：
  uv run python -m g3.main --robot box_a --planner stub --transport stub

切换真实模块示例（三组拼接时只改参数，不改代码）：
  uv run python -m g3.main --robot box_a --planner g1.planner:plan --transport g2.transport:make_endpoint

单机自测完整 6 子任务演示：
  uv run python -m g3.main --demo
"""
from __future__ import annotations

import argparse
import importlib
import inspect
import json
import math
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from box import contracts as C
from box.baselines import keyword_plan
from box.stubs import InMemoryBus, OraclePlanner
from box.world import World, default_bid, merge_state

from .box_agent import BoxAgent


def _load_symbol(spec: str) -> Any:
    mod_name, _, attr = spec.partition(":")
    if not attr:
        raise ValueError(f"模块规格应写为 '包.模块:对象名'，收到: {spec!r}")
    mod = importlib.import_module(mod_name)
    return getattr(mod, attr)


def resolve_planner(spec: str) -> C.Planner:
    if spec == "stub":
        return OraclePlanner()
    if spec == "baseline":
        return keyword_plan
    obj = _load_symbol(spec)
    return obj() if inspect.isclass(obj) else obj


def resolve_bidder(spec: str) -> C.Bidder:
    if spec in ("default", "stub"):
        return default_bid
    obj = _load_symbol(spec)
    return obj() if inspect.isclass(obj) else obj


def resolve_transport(
    spec: str,
    robot_id: str,
    bus: Optional[InMemoryBus] = None,
    transport_arg: Optional[str] = None,
) -> tuple[C.Transport, Optional[InMemoryBus]]:
    if spec == "stub":
        owned_bus = bus or InMemoryBus()
        return owned_bus.endpoint(robot_id), (owned_bus if bus is None else None)
    factory: Callable[..., C.Transport] = _load_symbol(spec)
    if transport_arg is not None:
        return factory(robot_id, transport_arg), None
    return factory(robot_id), None


def run_local_demo(
    planner_spec: str = "stub",
    time_scale: float = 0.01,
    verify_result: bool = False,
    timeout_s: float = 30.0,
    out: Optional[Path] = None,
) -> dict:
    """在单机 InMemoryBus 上启动 box_a + box_b + 简易中央派单器，验证 6 个子任务完整闭环。"""
    scene = C.load_scene()
    subtasks = C.load_subtasks()
    peers = ["box_a", "box_b"]
    skills_dirs = [C.ROOT / "skills"]

    bus = InMemoryBus()
    central_ep = bus.endpoint(C.CENTRAL_ID)
    planner = resolve_planner(planner_spec)

    boxes = [
        BoxAgent(
            rid,
            World(scene),
            planner,
            bus.endpoint(rid),
            default_bid,
            skills_dirs,
            peers=peers,
            heartbeat_s=0.3,
            bid_timeout_s=0.5,
            time_scale=time_scale,
            verify_result=verify_result,
        )
        for rid in peers
    ]

    claims: dict[str, str] = {}
    results: dict[str, dict] = {}
    auth_scene = scene
    updates = threading.Condition()

    def _on_central(msg: dict) -> None:
        nonlocal auth_scene
        tid = msg.get("task_id")
        if not tid or msg["type"] not in ("CLAIM", "RESULT"):
            return
        with updates:
            if msg["type"] == "CLAIM":
                claims[tid] = msg["from"]
            else:
                auth_scene = merge_state(auth_scene, msg["payload"]["state"], task_id=tid)
                results[tid] = {**msg["payload"], "by": msg["from"]}
            updates.notify_all()

    central_ep.on_message(_on_central)
    try:
        for b in boxes:
            b.start()
        dispatched: set[str] = set()
        deadline = time.monotonic() + timeout_s

        with updates:
            while len(results) < len(subtasks) and time.monotonic() < deadline:
                for task in subtasks:
                    if time.monotonic() >= deadline:
                        break
                    tid = task["task_id"]
                    if tid in dispatched or tid in results:
                        continue
                    deps = task.get("depends_on", [])
                    if any(dep in results and not results[dep]["ok"] for dep in deps):
                        results[tid] = {
                            "ok": False,
                            "error_code": C.E_DEP_FAILED,
                            "duration_s": 0.0,
                            "by": "",
                        }
                    elif all(dep in results for dep in deps):
                        dispatched.add(tid)
                        central_ep.send(
                            C.make_message("TASK", C.CENTRAL_ID, "*", tid, {"subtask": task, "scene": auth_scene})
                        )
                        # 等认领后再继续派下一单。
                        remaining = min(2.0, deadline - time.monotonic())
                        updates.wait_for(lambda: tid in claims, timeout=max(0.0, remaining))
                updates.wait(timeout=max(0.0, min(0.02, deadline - time.monotonic())))

            summary = {
                "claims": dict(claims),
                "results": {
                    tid: {key: result[key] for key in ("by", "ok", "error_code", "duration_s")}
                    for tid, result in results.items()
                },
                "objects": {obj["id"]: obj["at"] for obj in auth_scene["objects"]},
            }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary
    finally:
        for b in boxes:
            b.stop()
        central_ep.close()
        bus.close()
        if out is not None:
            _write_message_log(out, bus)


def _write_message_log(out: Path, bus: InMemoryBus) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(bus.sent, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _run_stub_task(bus: InMemoryBus, scene: dict, task: dict, timeout_s: float) -> int:
    central = bus.endpoint(C.CENTRAL_ID)
    results: queue.Queue[dict] = queue.Queue()
    task_id = task["task_id"]

    def on_message(message: dict) -> None:
        if message["type"] == "RESULT" and message["task_id"] == task_id:
            results.put(message)

    central.on_message(on_message)
    try:
        central.send(C.make_message("TASK", C.CENTRAL_ID, "*", task_id, {"subtask": task, "scene": scene}))
        result = results.get(timeout=timeout_s)
    except queue.Empty:
        print(f"等待任务 {task_id} 的 RESULT 超时。", file=sys.stderr)
        return 1
    finally:
        central.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["payload"]["ok"] else 1


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="协作盒子主程序（组三 g3.main）")
    ap.add_argument("--robot", default="box_a", help="本盒子的机器人编号，例如 box_a 或 box_b")
    ap.add_argument("--planner", default="stub", help="stub | baseline | 模块:函数（如 g1.planner:plan）")
    ap.add_argument("--transport", default="stub", help="stub | 模块:工厂函数")
    ap.add_argument("--transport-arg", default=None, help="传给自定义通信端点工厂的附加连接参数（如中央地址）")
    ap.add_argument("--bidder", default="default", help="default | 模块:函数")
    ap.add_argument("--peers", nargs="+", help="参与协作的盒子编号，可用空格或逗号分隔")
    ap.add_argument("--scene", type=Path, default=C.DATA / "scene.json", help="初始场景 JSON 路径")
    ap.add_argument(
        "--skills-dir",
        action="append",
        type=Path,
        default=None,
        help="skill 插件目录（可多次传入；默认使用项目下的 skills/）",
    )
    ap.add_argument("--heartbeat-s", type=float, default=0.5, help="心跳发送间隔（秒）")
    ap.add_argument("--bid-timeout-s", type=float, default=1.0, help="等待同伴报价超时（秒）")
    ap.add_argument("--time-scale", type=float, help="模拟时间缩放倍率（0 表示立即完成）")
    ap.add_argument(
        "--duration-s",
        type=float,
        default=0.0,
        help="运行指定秒数后停止，stub 模式只启动盒子，不自动派单",
    )
    ap.add_argument("--verify-result", action="store_true", help="开启 R5 结果核验，依次采用任务 goal、送达 spec 或中文指令")
    ap.add_argument("--demo", action="store_true", help="在单机进程内跑一次双盒子 6 子任务完整演示并退出")
    ap.add_argument("--task", help="单盒子 stub 演示任务编号，默认 box_a 做 t1、box_b 做 t2")
    ap.add_argument("--timeout", type=float, default=30.0, help="stub 演示等待上限（秒）")
    ap.add_argument("--out", type=Path, help="将 stub 消息日志写入 JSON 文件")
    return ap


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout 必须是有限正数")
    for flag, value in (("--time-scale", args.time_scale), ("--duration-s", args.duration_s)):
        if value is not None and (not math.isfinite(value) or value < 0):
            parser.error(f"{flag} 必须是有限非负数")
    if args.task and (args.demo or args.transport != "stub" or args.duration_s > 0):
        parser.error("--task 仅用于单盒子 stub 派单演示")
    if args.out is not None and not args.demo and args.transport != "stub":
        parser.error("--out 仅用于 stub 消息日志")
    if args.demo:
        summary = run_local_demo(
            planner_spec=args.planner,
            time_scale=0.01 if args.time_scale is None else args.time_scale,
            verify_result=args.verify_result,
            timeout_s=args.timeout,
            out=args.out,
        )
        complete = len(summary["results"]) == len(C.load_subtasks())
        return 0 if complete and all(result["ok"] for result in summary["results"].values()) else 1

    scene = C.read_json(args.scene)
    skills_dirs = args.skills_dir if args.skills_dir else [C.ROOT / "skills"]
    stub = args.transport == "stub"
    peers = [p for entry in (args.peers or []) for p in entry.replace(",", " ").split()]
    if not peers:
        peers = [args.robot] if stub else ["box_a", "box_b"]

    task = None
    if stub and args.duration_s == 0:
        task_id = args.task or {"box_a": "t1", "box_b": "t2"}.get(args.robot)
        task = next((entry for entry in C.load_subtasks() if entry["task_id"] == task_id), None)
        if task is None:
            parser.error(f"未知演示任务 {task_id!r}，请用 --task 指定任务编号")

    planner = resolve_planner(args.planner)
    bidder = resolve_bidder(args.bidder)
    transport, owned_bus = resolve_transport(
        args.transport, args.robot, transport_arg=args.transport_arg
    )

    box = BoxAgent(
        robot_id=args.robot,
        world=World(scene),
        planner=planner,
        transport=transport,
        bidder=bidder,
        skills_dirs=skills_dirs,
        peers=peers,
        heartbeat_s=args.heartbeat_s,
        bid_timeout_s=args.bid_timeout_s,
        time_scale=args.time_scale or 0.0,
        verify_result=args.verify_result,
    )
    try:
        box.start()
        if task is not None and owned_bus is not None:
            return _run_stub_task(owned_bus, scene, task, args.timeout)
        print(
            f"[{args.robot}] 盒子已启动 (planner={args.planner}, transport={args.transport}, peers={peers})。"
            + (f" 将在 {args.duration_s}s 后退出..." if args.duration_s > 0 else " 按 Ctrl+C 停止。")
        )
        if args.duration_s > 0:
            time.sleep(args.duration_s)
        else:
            while True:
                time.sleep(0.5)
    except KeyboardInterrupt:
        print(f"\n[{args.robot}] 收到退出信号，正在停止...")
    finally:
        box.stop()
        if owned_bus is not None:
            owned_bus.close()
            if args.out is not None:
                _write_message_log(args.out, owned_bus)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
