"""组三：skill 插件扫描器与受控执行引擎（g3_skills）。"""
from __future__ import annotations

import importlib.util
import multiprocessing
import time
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Optional

from box import contracts as C
from box.world import World, execute_step

_V0_SKILLS = {"navigate_to", "pick", "place", "speak", "wait"}


def _failure(code: str, detail: str) -> dict:
    return {"ok": False, "error_code": code, "detail": detail, "duration_s": 0.0}


def _run_plugin(
    send: Connection, impl_path: Path, world: World, robot_id: str, args: dict
) -> None:
    """在子进程中加载插件并执行，回传结果与本次执行后的世界。"""
    with send:
        try:
            spec = importlib.util.spec_from_file_location("_box_skill_plugin", impl_path)
            if spec is None or spec.loader is None:
                raise ImportError(f"无法加载 skill 实现文件: {impl_path}")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            result = module.run(world, robot_id, args)
            if result.get("ok"):
                result = {
                    "ok": True,
                    "error_code": None,
                    "detail": str(result.get("detail", "")),
                    "duration_s": round(float(result.get("duration_s", 0.0)), 3),
                }
                send.send((result, world))
            else:
                send.send((_failure(result.get("error_code") or C.E_BAD_ARGS, str(result.get("detail", ""))), None))
        except Exception as exc:
            send.send((_failure(C.E_INJECTED, f"skill 执行异常: {exc}"), None))


def discover_skills(skills_dirs: list[Path]) -> dict[str, tuple[dict, Path]]:
    """按目录顺序扫描所有合法 skill 插件包，返回 {skill_name: (skill_spec, impl_path)}。"""
    registry: dict[str, tuple[dict, Path]] = {}
    for raw_dir in skills_dirs:
        base = Path(raw_dir)
        if not base.is_dir():
            continue
        for sub in sorted(base.iterdir(), key=lambda p: p.name):
            if not sub.is_dir() or sub.name.startswith((".", "_")):
                continue
            spec_file = sub / "skill.json"
            impl_file = sub / "impl.py"
            if not (spec_file.is_file() and impl_file.is_file()):
                continue
            spec = C.read_json(spec_file)
            errs = C.schema_errors(spec, "skill")
            if errs:
                raise ValueError(f"{spec_file} 不符合 skill.schema.json: {errs}")
            registry[spec["name"]] = (spec, impl_file)
    return registry


def list_skills(skills_dirs: list[Path]) -> list[dict]:
    """扫描目录列表中的全部 skill 包并返回说明书列表。"""
    return [spec for spec, _ in discover_skills(skills_dirs).values()]


def call_skill(
    skills_dirs: list[Path],
    world: World,
    robot_id: str,
    name: str,
    args: dict,
    timeout_s: float = 10.0,
    inject: Optional[str] = None,
) -> dict:
    """执行单个 skill，成功时提交世界状态，超时则终止执行进程。"""
    if inject is not None:
        return _failure(inject, f"故障注入: {inject}")

    plugin = discover_skills(skills_dirs).get(name)
    if plugin is None:
        return _failure(C.E_UNKNOWN_SKILL, f"没有名为 {name!r} 的 skill")
    return _call_plugin(world, robot_id, args, plugin, timeout_s)


def _call_plugin(
    world: World, robot_id: str, args: dict, plugin: tuple[dict, Path], timeout_s: float = 10.0
) -> dict:
    spec, impl_path = plugin
    arg_errs = C.args_errors(args, spec)
    if arg_errs:
        return _failure(C.E_BAD_ARGS, "; ".join(arg_errs))

    timeout = f"skill {spec['name']!r} 执行超过 {timeout_s} 秒超时中止"
    if timeout_s <= 0:
        return _failure(C.E_TIMEOUT, timeout)

    context = multiprocessing.get_context("spawn")
    receive, send = context.Pipe(duplex=False)
    worker = context.Process(target=_run_plugin, args=(send, impl_path, world, robot_id, args), daemon=True)
    deadline = time.monotonic() + timeout_s
    try:
        worker.start()
        send.close()
        if not receive.poll(max(0.0, deadline - time.monotonic())):
            return _failure(C.E_TIMEOUT, timeout)
        result, updated_world = receive.recv()
        if time.monotonic() >= deadline:
            return _failure(C.E_TIMEOUT, timeout)
    except (EOFError, OSError) as exc:
        return _failure(C.E_INJECTED, f"skill 进程异常: {exc}")
    finally:
        if worker.pid is not None:
            if worker.is_alive():
                worker.kill()
            worker.join()
        worker.close()
        receive.close()
        send.close()

    if result["ok"]:
        world.__dict__.update(vars(updated_world))
    return result


def preview_step(
    world: World,
    robot_id: str,
    step: dict,
    skills: list[dict],
    registry: dict[str, tuple[dict, Path]],
) -> dict:
    """用规范语义预演内置技能，用插件本身预演新增或覆盖的技能。"""
    name = step.get("skill")
    plugin = registry.get(name)
    if plugin is None or (
        name in _V0_SKILLS and plugin[1].resolve() == (C.ROOT / "skills" / name / "impl.py").resolve()
    ):
        return execute_step(world, robot_id, step, skills)
    return _call_plugin(world, robot_id, step.get("args", {}), plugin)
