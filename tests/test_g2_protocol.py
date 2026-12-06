"""组二：中央 + 两个盒子按协议 v0 完成一次协作（本机回环网络，执行用假动作）。"""
import json

import pytest

import adapters
from box import contracts as C
from box.world import expected_objects, reference_allocation

SCENE, SUBTASKS = C.load_scene(), C.load_subtasks()
ROBOTS = ["box_a", "box_b"]


def _run(tmp_path, faults=None):
    cfg = {"scene": SCENE, "subtasks": SUBTASKS, "robots": ROBOTS, "workdir": tmp_path,
           "time_scale": 0.01, "heartbeat_s": 0.2, "heartbeat_timeout_s": 1.0, "bid_timeout_s": 0.5,
           "faults": faults or {}}
    summary = adapters.g2_run_demo(cfg)
    assert C.schema_errors(summary, "summary") == []
    log = [json.loads(x) for x in (tmp_path / "messages.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    for rec in log:
        assert C.schema_errors(rec["msg"], "message") == [] and rec["bytes"] > 0
    return summary, log


def test_allocation_follows_default_rule(tmp_path):
    summary, log = _run(tmp_path)
    assert summary["assignments"] == reference_allocation(SCENE, SUBTASKS, ROBOTS)
    assert all(r["ok"] for r in summary["results"].values()) and len(summary["results"]) == len(SUBTASKS)
    assert summary["offline"] == []
    types = {rec["msg"]["type"] for rec in log}
    assert {"TASK", "BID", "CLAIM", "RESULT", "HEARTBEAT"} <= types
    # 谁来做由盒子决定：中央不发 BID、不发 CLAIM；BID 是群发给其他盒子的
    for rec in log:
        m = rec["msg"]
        if m["type"] in ("BID", "CLAIM"):
            assert m["from"] in ROBOTS and m["to"] == "*", "报价和认领都由盒子群发"
    assert summary["messages"]["count"] == len({rec["msg"]["msg_id"] for rec in log})
    # t6 依赖 t3：文件夹先到 B 实验室，再被送到会议室；中央的权威场景要跟上
    assert summary["objects"] == expected_objects(SCENE, SUBTASKS)
    t6_task = next(rec["msg"] for rec in log if rec["msg"]["type"] == "TASK" and rec["msg"]["task_id"] == "t6")
    folder = next(o for o in t6_task["payload"]["scene"]["objects"] if o["id"] == "folder")
    assert folder["at"] == "lab_b", "拍卖 t6 时附带的场景快照里，文件夹应已在 B 实验室"


def test_failure_is_reported_not_hidden(tmp_path):
    summary, _ = _run(tmp_path, {"fail_task": {"t3": "E_NOT_HERE"}})
    r = summary["results"]["t3"]
    assert r["ok"] is False and r["error_code"] == "E_NOT_HERE" and r["by"] == "box_b"
    t6 = summary["results"]["t6"]       # 依赖 t3，t3 失败就要跳过，不能硬做
    assert t6["ok"] is False and t6["error_code"] == "E_DEP_FAILED" and summary["assignments"]["t6"] is None
    assert all(v["ok"] for k, v in summary["results"].items() if k not in ("t3", "t6"))


def test_dropout_is_detected_and_tasks_reassigned(tmp_path):
    summary, _ = _run(tmp_path, {"crash_on_task": {"box_b": "t2"}})
    assert summary["offline"] == ["box_b"]
    assert all(r["ok"] and r["by"] == "box_a" for r in summary["results"].values())
    assert len(summary["results"]) == len(SUBTASKS)
