"""组三：skill 插件扫描器与受控执行引擎（g3_skills）。"""
from __future__ import annotations

import copy
import importlib.util
import threading
from pathlib import Path
from types import ModuleType
from typing import Any, Optional

from box import contracts as C
from box.world import World

_MODULE_CACHE: dict[tuple[str, int], ModuleType] = {}


def _load_impl_module(impl_path: Path, skill_name: str) -> ModuleType:
    resolved = str(impl_path.resolve())
    mtime_ns = impl_path.stat().st_mtime_ns
    key = (resolved, mtime_ns)
    if key in _MODULE_CACHE:
        return _MODULE_CACHE[key]
    mod_name = f"_box_skill_plugin_{skill_name}_{ abs(hash(resolved)) }"
    spec = importlib.util.spec_from_file_location(mod_name, impl_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载 skill 实现文件: {impl_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _MODULE_CACHE[key] = module
    return module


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
    """执行单个 skill：支持故障注入、参数校验、超时中止与失败零状态污染保证。"""
    if inject is not None:
        return {
            "ok": False,
            "error_code": inject,
            "detail": f"故障注入: {inject}",
            "duration_s": 0.0,
        }

    registry = discover_skills(skills_dirs)
    if name not in registry:
        return {
            "ok": False,
            "error_code": C.E_UNKNOWN_SKILL,
            "detail": f"没有名为 {name!r} 的 skill",
            "duration_s": 0.0,
        }

    spec, impl_path = registry[name]
    arg_errs = C.args_errors(args, spec)
    if arg_errs:
        return {
            "ok": False,
            "error_code": C.E_BAD_ARGS,
            "detail": "; ".join(arg_errs),
            "duration_s": 0.0,
        }

    module = _load_impl_module(impl_path, name)
    tmp_world = copy.deepcopy(world)
    outcome: dict[str, Any] = {}

    def _runner() -> None:
        try:
            outcome["res"] = module.run(tmp_world, robot_id, args)
        except BaseException as exc:  # noqa: BLE001
            outcome["exc"] = exc

    worker = threading.Thread(target=_runner, daemon=True)
    worker.start()
    worker.join(timeout=timeout_s)

    if worker.is_alive():
        return {
            "ok": False,
            "error_code": C.E_TIMEOUT,
            "detail": f"skill {name!r} 执行超过 {timeout_s} 秒超时中止",
            "duration_s": 0.0,
        }

    if "exc" in outcome:
        raise outcome["exc"]

    res = outcome.get("res") or {}
    if not res.get("ok"):
        return {
            "ok": False,
            "error_code": res.get("error_code") or C.E_BAD_ARGS,
            "detail": str(res.get("detail", "")),
            "duration_s": 0.0,
        }

    # 仅在执行成功时将沙盒副本的状态写回原 world，确保失败或超时绝不污染世界状态
    world.scene = tmp_world.scene
    world.loc_xy = tmp_world.loc_xy
    world.objects = tmp_world.objects
    world.robots = tmp_world.robots
    world.durations = tmp_world.durations
    world.clock = tmp_world.clock
    world.log = tmp_world.log

    return {
        "ok": True,
        "error_code": None,
        "detail": str(res.get("detail", "")),
        "duration_s": round(float(res.get("duration_s", 0.0)), 3),
    }
