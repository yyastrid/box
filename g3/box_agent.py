"""组三：盒子主程序（g3_box）。

按协议 v0 实现去中心化协商抢单、状态防回退同步、规划-校验-执行流水线与周期心跳。
"""
from __future__ import annotations

import copy
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from box import contracts as C
from box.contracts import Bidder, Planner, Transport
from box.world import (
    World,
    initial_robot_state,
    pick_winner,
    report_state,
    sync_world,
)

from .skills_runtime import call_skill, list_skills
from .validator import validate_plan
from .verifier import E_GOAL_MISMATCH, instruction_text, select_verification_target


@dataclass
class _AuctionState:
    task_id: str
    subtask: dict
    scene: dict
    bid_spec: dict
    bids: dict[str, Optional[float]] = field(default_factory=dict)
    deadline: float = 0.0
    settled: bool = False


class BoxAgent:
    """单个协作盒子节点，集成通信、去中心化竞标、决策调用、计划校验与 skill 执行。"""

    def __init__(
        self,
        robot_id: str,
        world: World,
        planner: Planner,
        transport: Transport,
        bidder: Bidder,
        skills_dirs: list[Path],
        peers: list[str],
        heartbeat_s: float = 0.5,
        bid_timeout_s: float = 1.0,
        time_scale: float = 0.0,
        verify_result: bool = False,
    ) -> None:
        self.robot_id = robot_id
        self.world = world
        self.planner = planner
        self.transport = transport
        self.bidder = bidder
        self.skills_dirs = [Path(p) for p in skills_dirs]
        self.peers = list(dict.fromkeys(peers)) if peers else [robot_id]
        if robot_id not in self.peers:
            self.peers.append(robot_id)
        self.heartbeat_s = heartbeat_s
        self.bid_timeout_s = bid_timeout_s
        self.time_scale = time_scale
        self.verify_result = verify_result

        self._lock = threading.RLock()
        self._auction_cv = threading.Condition(self._lock)
        self._stop_evt = threading.Event()
        self._started = False
        self._busy = False

        # 防“旧快照覆盖刚完成的新结果”：记录 {被本盒子修改过的物体编号: 对应的 task_id}
        self.pending: dict[str, str] = {}
        # 防“连续接单低估自身报价”：记录已认领任务全部做完后的预计位置与预计时刻
        self.projected_state: dict[str, Any] = initial_robot_state(self.world.state(), self.robot_id)
        # 追踪已认领但尚未执行完毕的任务 spec，供报价场景推演与失败修正使用
        self._claimed_specs: list[tuple[str, dict]] = []

        # 协商状态表与“BID 先于 TASK 到达”的暂存池
        self._auctions: dict[str, _AuctionState] = {}
        self._early_bids: dict[str, dict[str, Optional[float]]] = {}

        self._task_queue: "queue.Queue[Optional[tuple[dict, dict]]]" = queue.Queue()
        self._auction_thread = threading.Thread(
            target=self._auction_loop, name=f"box-auction-{robot_id}", daemon=True
        )
        self._worker_thread = threading.Thread(
            target=self._worker_loop, name=f"box-worker-{robot_id}", daemon=True
        )
        self._hb_thread = threading.Thread(
            target=self._heartbeat_loop, name=f"box-hb-{robot_id}", daemon=True
        )

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._stop_evt.clear()
        self.transport.on_message(self._on_message)
        self._auction_thread.start()
        self._worker_thread.start()
        self._hb_thread.start()

    def stop(self) -> None:
        with self._lock:
            if not self._started or self._stop_evt.is_set():
                return
            self._stop_evt.set()
            self._auction_cv.notify_all()
        self._task_queue.put(None)
        for t in (self._auction_thread, self._worker_thread, self._hb_thread):
            if t.is_alive() and t is not threading.current_thread():
                t.join(timeout=1.5)
        self.transport.close()

    # ---- 消息接收与去中心化协商 ----

    def _on_message(self, msg: dict) -> None:
        if self._stop_evt.is_set() or not isinstance(msg, dict):
            return
        mtype = msg.get("type")
        if mtype == "TASK":
            self._handle_task(msg)
        elif mtype == "BID":
            self._handle_bid(msg)

    def _effective_bid_scene(self, task_scene: dict) -> dict:
        """基于中央发来的快照叠加本盒子未合并的本地结果与已排队任务效果，生成用于报价的场景。"""
        s = copy.deepcopy(task_scene)
        merged = set(s.get("merged_tasks", []))
        with self._lock:
            for obj_id, tid in list(self.pending.items()):
                if tid in merged:
                    del self.pending[obj_id]
                    continue
                if obj_id in self.world.objects:
                    local_at = self.world.objects[obj_id]["at"]
                    for o in s.get("objects", []):
                        if o["id"] == obj_id:
                            o["at"] = local_at
                            if local_at is None:
                                o["held_by"] = self.robot_id
                            else:
                                o.pop("held_by", None)
            for _, spec in self._claimed_specs:
                obj_id, dest = spec.get("object"), spec.get("to")
                if obj_id and dest:
                    for o in s.get("objects", []):
                        if o["id"] == obj_id:
                            o["at"] = dest
                            o.pop("held_by", None)
        return s

    def _spec_for_bid(self, task: dict, scene: dict) -> Optional[dict]:
        if task.get("robot", self.robot_id) != self.robot_id or task.get("feasible") is False:
            return None
        spec = task.get("spec") or {}
        if not spec or (self.verify_result and task.get("goal")):
            target = select_verification_target(task, self.robot_id, scene)
            deliveries = [g["object_at"] for g in target.goal if "object_at" in g]
            if not target.error and len(deliveries) == 1:
                # v0 给这件送达报价。等待、汇报等附加条件仍随原任务参与完整验收。
                obj, dest = deliveries[0]
                spec = {**(spec if isinstance(spec, dict) else {}), "object": obj, "to": dest}
        if not isinstance(spec, dict) or any(not isinstance(spec.get(k, ""), str) for k in ("object", "to")):
            return None
        return spec

    def _handle_task(self, msg: dict) -> None:
        task_id = msg.get("task_id")
        payload = msg.get("payload") or {}
        subtask = payload.get("subtask")
        task_scene = payload.get("scene")
        if not task_id or not isinstance(subtask, dict) or not isinstance(task_scene, dict):
            return

        with self._lock:
            # 如果本盒子已经在排队或正在执行同一个任务，忽略重复下发
            if any(tid == task_id for tid, _ in self._claimed_specs):
                return

            bid_scene = self._effective_bid_scene(task_scene)
            # 推导的报价参数不写回任务，验收仍能区别中央标注与中文推导。
            bid_spec = self._spec_for_bid(subtask, bid_scene)
            my_cost = self.bidder(bid_spec, dict(self.projected_state), bid_scene) if bid_spec is not None else None

            # 新一轮拍卖：清空上一轮（如掉线重派前）已结算的旧报价，合并本轮提前到达的同伴报价
            buffered = self._early_bids.pop(task_id, {})
            bids: dict[str, Optional[float]] = dict(buffered)
            bids[self.robot_id] = my_cost

            auction = _AuctionState(
                task_id=task_id,
                subtask=subtask,
                scene=task_scene,
                bid_spec=bid_spec or {},
                bids=bids,
                deadline=time.monotonic() + self.bid_timeout_s,
                settled=False,
            )
            self._auctions[task_id] = auction

        # 先群发自己的 BID，再检查是否已收齐报价可立即拍板
        self.transport.send(
            C.make_message("BID", self.robot_id, "*", task_id, {"cost_s": my_cost})
        )

        with self._lock:
            current = self._auctions.get(task_id)
            if current is auction and not auction.settled:
                if all(p in auction.bids for p in self.peers):
                    self._settle_locked(auction)
                else:
                    self._auction_cv.notify_all()

    def _handle_bid(self, msg: dict) -> None:
        task_id = msg.get("task_id")
        sender = msg.get("from")
        payload = msg.get("payload") or {}
        if not task_id or sender not in self.peers or sender == self.robot_id or "cost_s" not in payload:
            return
        cost_s = payload["cost_s"]

        with self._lock:
            auction = self._auctions.get(task_id)
            if auction is None or auction.settled:
                # 报价早于中央的 TASK（或新一轮重派 TASK）到达，先暂存不丢弃
                self._early_bids.setdefault(task_id, {})[sender] = cost_s
                return

            auction.bids[sender] = cost_s
            if all(p in auction.bids for p in self.peers):
                self._settle_locked(auction)
            else:
                self._auction_cv.notify_all()

    def _settle_locked(self, auction: _AuctionState) -> None:
        if auction.settled:
            return
        auction.settled = True
        winner = pick_winner(auction.bids)
        if winner != self.robot_id:
            return

        my_cost = auction.bids[self.robot_id]
        assert my_cost is not None
        spec = auction.bid_spec
        if "to" in spec:
            self.projected_state = {
                "robot_id": self.robot_id,
                "at": spec["to"],
                "busy_until_s": float(my_cost),
            }
        self._claimed_specs.append((auction.task_id, spec))

        # 群发认领消息并排入本盒子的串行执行队列
        self.transport.send(
            C.make_message("CLAIM", self.robot_id, "*", auction.task_id, {"cost_s": float(my_cost)})
        )
        self._task_queue.put((auction.subtask, auction.scene))

    def _auction_loop(self) -> None:
        while not self._stop_evt.is_set():
            with self._lock:
                now = time.monotonic()
                next_wait: Optional[float] = None
                for auction in list(self._auctions.values()):
                    if auction.settled:
                        continue
                    if now >= auction.deadline or all(p in auction.bids for p in self.peers):
                        self._settle_locked(auction)
                    else:
                        rem = auction.deadline - now
                        next_wait = rem if next_wait is None else min(next_wait, rem)
                if self._stop_evt.is_set():
                    return
                self._auction_cv.wait(timeout=next_wait if next_wait is not None else 0.5)

    # ---- 任务串行执行与回报 ----

    def _worker_loop(self) -> None:
        while not self._stop_evt.is_set():
            item = self._task_queue.get()
            if item is None or self._stop_evt.is_set():
                return
            subtask, task_scene = item
            self._busy = True
            try:
                self._execute_subtask(subtask, task_scene)
            finally:
                with self._lock:
                    self._claimed_specs = [
                        (tid, sp) for tid, sp in self._claimed_specs if tid != subtask["task_id"]
                    ]
                    if not self._claimed_specs:
                        # 队列已清空时，将预计位置与时刻对齐到真实世界状态（防止失败任务导致预计位置漂移）
                        self.projected_state = {
                            "robot_id": self.robot_id,
                            "at": self.world.robots[self.robot_id]["at"],
                            "busy_until_s": round(self.world.clock[self.robot_id], 3),
                        }
                self._busy = False

    def _send_result(
        self,
        task_id: str,
        ok: bool,
        error_code: Optional[str],
        duration_s: float,
        touched_objects: list[str],
        verification: Optional[dict] = None,
    ) -> None:
        with self._lock:
            for oid in touched_objects:
                self.pending[oid] = task_id
            state = report_state(self.world, self.robot_id, touched_objects)
        payload = {
            "ok": ok,
            "error_code": error_code,
            "duration_s": round(float(duration_s), 3),
            "state": state,
        }
        if verification is not None:
            payload["verification"] = verification
        self.transport.send(C.make_message("RESULT", self.robot_id, C.CENTRAL_ID, task_id, payload))

    def _execute_subtask(self, subtask: dict, task_scene: dict) -> None:
        task_id = subtask["task_id"]
        instruction = instruction_text(subtask)

        # 1. 用 sync_world 安全更新场景（保护本盒子刚改过但中央尚未合并的物体不被旧快照回滚）
        with self._lock:
            sync_world(self.world, task_scene, self.robot_id, self.pending)
            cur_scene = self.world.state()
            log_start = len(self.world.log)

        skills = list_skills(self.skills_dirs)
        target = select_verification_target(subtask, self.robot_id, cur_scene) if self.verify_result else None
        if target and target.error and target.source != "instruction":
            code = C.E_INFEASIBLE if target.source == "feasible" else E_GOAL_MISMATCH
            self._send_result(task_id, False, code, 0.0, [], target.check(self.world, self.robot_id))
            return

        # 2. 调用决策模块生成计划
        try:
            plan = self.planner(instruction, self.robot_id, skills, copy.deepcopy(cur_scene))
        except Exception:  # noqa: BLE001
            self._send_result(task_id, False, C.E_PLANNER, 0.0, [])
            return

        if not isinstance(plan, dict) or C.schema_errors(plan, "plan"):
            self._send_result(task_id, False, C.E_PLANNER, 0.0, [])
            return

        if plan["feasible"] is False:
            if target and subtask.get("feasible") is True:
                verification = {"source": target.source, "ok": False, "missing": ["任务标注为可行，规划器回复不可行"]}
                self._send_result(task_id, False, E_GOAL_MISMATCH, 0.0, [], verification)
                return
            self._send_result(task_id, False, C.E_INFEASIBLE, 0.0, [])
            return

        # 3. 执行前校验：不通过则一步都不执行，直接回报 E_INVALID_PLAN
        problems = validate_plan(plan, skills, cur_scene, self.robot_id, skills_dirs=self.skills_dirs)
        if problems:
            self._send_result(task_id, False, C.E_INVALID_PLAN, 0.0, [])
            return
        if target and target.error:
            self._send_result(task_id, False, E_GOAL_MISMATCH, 0.0, [], target.check(self.world, self.robot_id))
            return

        # 4. 一步步执行 skill
        touched: list[str] = []
        total_duration = 0.0

        for step in plan["steps"]:
            if self._stop_evt.is_set():
                return
            with self._lock:
                working_world = copy.deepcopy(self.world)
            prev_holding = working_world.robots[self.robot_id]["holding"]
            res = call_skill(self.skills_dirs, working_world, self.robot_id, step["skill"], step["args"])

            if self._stop_evt.is_set():
                return
            if not res["ok"]:
                self._send_result(task_id, False, res["error_code"], total_duration, touched)
                return

            now_holding = working_world.robots[self.robot_id]["holding"]
            with self._lock:
                self.world.__dict__.update(vars(working_world))
            total_duration += res["duration_s"]
            for candidate in (prev_holding, now_holding, step.get("args", {}).get("object")):
                if candidate and candidate in self.world.objects and candidate not in touched:
                    touched.append(candidate)

            if self.time_scale > 0 and res["duration_s"] > 0:
                self._stop_evt.wait(res["duration_s"] * self.time_scale)

        # 5. 按执行前选定的目标核验本次任务，回报真实终态及验收来源。
        verification = None
        if target:
            with self._lock:
                verification = target.check(self.world, self.robot_id, log_start=log_start)
        ok = verification is None or verification["ok"]
        self._send_result(task_id, ok, None if ok else E_GOAL_MISMATCH, total_duration, touched, verification)

    # ---- 周期心跳 ----

    def _heartbeat_loop(self) -> None:
        while not self._stop_evt.is_set():
            with self._lock:
                at = self.world.robots[self.robot_id]["at"]
            state_str = "busy" if self._busy else "idle"
            self.transport.send(
                C.make_message(
                    "HEARTBEAT",
                    self.robot_id,
                    "*",
                    None,
                    {"state": state_str, "at": at},
                )
            )
            if self._stop_evt.wait(self.heartbeat_s):
                return
