"""组二：两个端点之间真正走网络收发消息。"""
import threading
import time

import adapters
from box import contracts as C


def _wait(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_point_to_point_and_broadcast(tmp_path):
    a, b = adapters.g2_make_transport_pair(tmp_path)
    try:
        got_a, got_b, lock = [], [], threading.Lock()
        a.on_message(lambda m: (lock.acquire(), got_a.append(m), lock.release()))
        b.on_message(lambda m: (lock.acquire(), got_b.append(m), lock.release()))
        for i in range(50):
            a.send(C.make_message("HEARTBEAT", a.node_id, b.node_id, None, {"state": "idle", "i": i}))
        b.send(C.make_message("BID", b.node_id, a.node_id, "t1", {"cost_s": 12.5}))
        a.send(C.make_message("TASK", a.node_id, "*", "t9", {"subtask": {"task_id": "t9"}, "scene": {}}))
        assert _wait(lambda: len(got_b) == 51 and len(got_a) == 1), (len(got_a), len(got_b))
        assert [m["payload"]["i"] for m in got_b[:50]] == list(range(50)), "同一发送方的消息要按顺序到达"
        assert got_b[50]["type"] == "TASK" and got_a[0]["payload"]["cost_s"] == 12.5
        for m in got_a + got_b:
            assert C.schema_errors(m, "message") == []
    finally:
        a.close()
        b.close()
