"""三组共用的约定：文件位置、读数据、按 Schema 校验、失败码、三个可替换模块的接口。

这个文件由负责人维护。各组不要改它；需要改约定时先在群里提出，三组都同意后再改。
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SCHEMAS = ROOT / "schemas"
CENTRAL_ID = "central"   # 中央节点的编号

# 失败码（skill 自己的失败码写在 skill 说明书里，这里列出所有模块都可能用到的）
E_UNKNOWN_SKILL = "E_UNKNOWN_SKILL"
E_BAD_ARGS = "E_BAD_ARGS"
E_TIMEOUT = "E_TIMEOUT"
E_INJECTED = "E_INJECTED"
E_UNKNOWN_TARGET = "E_UNKNOWN_TARGET"
E_HANDS_FULL = "E_HANDS_FULL"
E_HANDS_EMPTY = "E_HANDS_EMPTY"
E_NOT_HERE = "E_NOT_HERE"
E_TOO_HEAVY = "E_TOO_HEAVY"
E_INVALID_PLAN = "E_INVALID_PLAN"   # 盒子执行前校验不通过
E_INFEASIBLE = "E_INFEASIBLE"       # 决策模块判断这台机器人做不到
E_PLANNER = "E_PLANNER"             # 决策模块出错（异常、超时、输出格式不对）
E_DEP_FAILED = "E_DEP_FAILED"       # 依赖的子任务失败，本子任务被中央跳过


def read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_jsonl(path: Path | str) -> list[dict]:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines if x.strip()]


def load_scene() -> dict:
    return read_json(DATA / "scene.json")


def load_skills() -> list[dict]:
    return read_json(DATA / "skills.json")["skills"]


def load_instructions(split: Optional[str] = None) -> list[dict]:
    items = read_jsonl(DATA / "instructions.jsonl")
    return [x for x in items if split is None or x["split"] == split]


def load_subtasks() -> list[dict]:
    return read_json(DATA / "subtasks.json")["subtasks"]


_validators: dict[str, Draft202012Validator] = {}


def schema_errors(instance: Any, schema_name: str) -> list[str]:
    """按 schemas/<schema_name>.schema.json 校验，返回错误列表（空列表表示合格）。"""
    if schema_name not in _validators:
        _validators[schema_name] = Draft202012Validator(read_json(SCHEMAS / f"{schema_name}.schema.json"))
    v = _validators[schema_name]
    return [f"{'/'.join(map(str, e.path)) or '(根)'}: {e.message}" for e in v.iter_errors(instance)]


def args_errors(args: Any, skill: dict) -> list[str]:
    """按 skill 说明书里的 inputSchema 校验参数。"""
    v = Draft202012Validator(skill["inputSchema"])
    return [e.message for e in v.iter_errors(args)]


def make_message(type_: str, sender: str, to: str, task_id: Optional[str], payload: dict) -> dict:
    return {"v": 1, "type": type_, "msg_id": uuid.uuid4().hex, "from": sender, "to": to,
            "task_id": task_id, "ts": time.time(), "payload": payload}


# ---- 三个可替换的模块：拼接时就是把替身换成各组的实现 ----

class Planner(Protocol):
    """组一实现。输入一句话、这台机器人的编号、skill 清单、当前场景；输出符合 plan.schema.json 的字典。"""
    def __call__(self, instruction: str, robot_id: str, skills: list[dict], scene: dict) -> dict: ...


class Transport(Protocol):
    """组二实现。一个节点（中央或某个盒子）收发消息的端点。消息是符合 message.schema.json 的字典。"""
    node_id: str
    def send(self, msg: dict) -> None: ...
    def on_message(self, callback: Callable[[dict], None]) -> None: ...
    def close(self) -> None: ...


class Bidder(Protocol):
    """报价：第一版用默认规则 box.world.default_bid。返回预计完成时刻（秒），做不了返回 None。
    中标者由每个盒子用 box.world.pick_winner 各自算出（协议 v0：中央只发任务，盒子之间协商）。"""
    def __call__(self, spec: dict, robot_state: dict, scene: dict) -> Optional[float]: ...
