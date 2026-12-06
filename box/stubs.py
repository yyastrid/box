"""替身：每组开发时用它们代替另外两组的模块，三组可以同时开工、互不等待。

- OraclePlanner：代替组一。只认识指令集和子任务集里的句子，直接给出参考计划。
- InMemoryBus / InMemoryTransport：代替组二。同一个进程里的“网络”，消息按发送顺序送达。
- spec_plan：把子任务的结构化写法变成 skill 序列，组二做“假执行”时可以用它算耗时。
组三的 skill 运行时没有替身：其他组需要“执行”时，直接用 box.world.simulate_plan（规范语义）。
"""
from __future__ import annotations

import queue
import threading
from typing import Callable, Optional

from . import contracts as C


def spec_plan(spec: dict, scene: dict) -> list[dict]:
    """{"object": X, "to": Y} -> 走到物体处、拿起、走到目的地、放下。物体位置取 scene 里的当前位置。"""
    src = next(o["at"] for o in scene["objects"] if o["id"] == spec["object"])
    return [{"skill": "navigate_to", "args": {"location": src}},
            {"skill": "pick", "args": {"object": spec["object"]}},
            {"skill": "navigate_to", "args": {"location": spec["to"]}},
            {"skill": "place", "args": {}}]


class OraclePlanner:
    """组一的替身。认识的句子直接返回参考计划，不认识的返回“做不到”。"""

    def __init__(self):
        self.table = {(x["instruction"], x["robot"]): x for x in C.load_instructions()}
        self.subtasks = {t["text"]: t["spec"] for t in C.load_subtasks()}

    def __call__(self, instruction: str, robot_id: str, skills: list[dict], scene: dict) -> dict:
        if (instruction, robot_id) in self.table:
            it = self.table[(instruction, robot_id)]
            if it["feasible"]:
                return {"feasible": True, "steps": it["reference_plan"], "reason": "替身：参考计划"}
            return {"feasible": False, "steps": [], "reason": f"替身：{it['why_infeasible']}"}
        if instruction in self.subtasks:
            spec = self.subtasks[instruction]
            robot = next(r for r in scene["robots"] if r["id"] == robot_id)
            obj = next(o for o in scene["objects"] if o["id"] == spec["object"])
            if obj["weight_kg"] > robot["payload_kg"]:
                return {"feasible": False, "steps": [], "reason": "替身：太重"}
            steps = spec_plan(spec, scene)
            if robot.get("at", robot["start"]) == steps[0]["args"]["location"]:
                steps = steps[1:]
            return {"feasible": True, "steps": steps, "reason": "替身：按子任务结构生成"}
        return {"feasible": False, "steps": [], "reason": "替身不认识这句话"}


class InMemoryBus:
    """同一进程里的消息总线。to 为 "*" 时发给除发送方以外的所有节点。"""

    def __init__(self):
        self._eps: dict[str, "InMemoryTransport"] = {}
        self._q: "queue.Queue[Optional[dict]]" = queue.Queue()
        self.sent: list[dict] = []          # 所有发出的消息，测试和统计用
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def endpoint(self, node_id: str) -> "InMemoryTransport":
        ep = InMemoryTransport(self, node_id)
        self._eps[node_id] = ep
        return ep

    def _loop(self) -> None:
        while True:
            msg = self._q.get()
            if msg is None:
                return
            for nid, ep in list(self._eps.items()):
                if nid != msg["from"] and (msg["to"] in ("*", nid)) and not ep.closed:
                    for cb in list(ep.callbacks):
                        cb(msg)

    def put(self, msg: dict) -> None:
        errs = C.schema_errors(msg, "message")
        if errs:
            raise ValueError(f"消息不符合 message.schema.json：{errs}")
        self.sent.append(msg)
        self._q.put(msg)

    def close(self) -> None:
        self._q.put(None)


class InMemoryTransport:
    def __init__(self, bus: InMemoryBus, node_id: str):
        self.bus, self.node_id = bus, node_id
        self.callbacks: list[Callable[[dict], None]] = []
        self.closed = False

    def send(self, msg: dict) -> None:
        if not self.closed:
            self.bus.put(msg)

    def on_message(self, callback: Callable[[dict], None]) -> None:
        self.callbacks.append(callback)

    def close(self) -> None:
        self.closed = True
