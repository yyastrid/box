"""技能运行时的进程终止回归测试。"""
import json
import multiprocessing
import os

from box import contracts as C
from box.world import World
from g3.skills_runtime import call_skill


def test_timeout_stops_plugin_process_without_committing_world(tmp_path):
    plugin = tmp_path / "blocked"
    plugin.mkdir()
    manifest = C.read_json(C.ROOT / "skills" / "wait" / "skill.json")
    manifest["name"] = "blocked"
    (plugin / "skill.json").write_text(json.dumps(manifest), encoding="utf-8")
    marker = tmp_path / "plugin.pid"
    (plugin / "impl.py").write_text(
        "import os\n"
        "import time\n"
        "from pathlib import Path\n"
        "def run(world, robot_id, args):\n"
        "    world.move(robot_id, 'lab_a')\n"
        f"    Path({str(marker)!r}).write_text(str(os.getpid()))\n"
        "    time.sleep(60)\n",
        encoding="utf-8",
    )

    world = World(C.load_scene())
    before = world.state()
    result = call_skill([tmp_path], world, "box_a", "blocked", {"seconds": 1}, timeout_s=3.0)

    assert result["error_code"] == C.E_TIMEOUT
    assert world.state() == before
    plugin_pid = int(marker.read_text())
    assert plugin_pid != os.getpid()
    assert plugin_pid not in {process.pid for process in multiprocessing.active_children()}
