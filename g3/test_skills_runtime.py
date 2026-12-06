"""技能超时隔离及自定义插件预演的回归测试。"""
from threading import Event
from types import SimpleNamespace

from box import contracts as C
from box.world import World
from g3 import skills_runtime
from g3.validator import validate_plan
from g3.verifier import simulate_on_copy


FIXTURES = C.ROOT / "tests" / "fixtures" / "skills"


def test_timeout_discards_late_plugin_state(monkeypatch):
    release = Event()
    moved = Event()

    def run(copy_world, robot_id, args):
        release.wait()
        copy_world.move(robot_id, "lab_a")
        moved.set()
        return {"ok": True, "error_code": None, "detail": "", "duration_s": 0.0}

    monkeypatch.setattr(skills_runtime, "_load_impl_module", lambda _path, _name: SimpleNamespace(run=run))
    world = World(C.load_scene())
    before = world.state()
    try:
        result = skills_runtime.call_skill([FIXTURES], world, "box_a", "sleepy", {}, timeout_s=0.1)
        assert result["error_code"] == C.E_TIMEOUT
        assert world.state() == before
    finally:
        release.set()

    assert moved.wait(timeout=2.0)
    assert world.state() == before


def test_plan_preview_runs_a_new_plugin_from_its_directory():
    scene = C.load_scene()
    dirs = [C.ROOT / "skills", FIXTURES]
    skills = skills_runtime.list_skills(dirs)
    steps = [{"skill": "beep", "args": {}}]
    plan = {"feasible": True, "steps": steps, "reason": "提示音"}

    assert validate_plan(plan, skills, scene, "box_a", skills_dirs=dirs) == []
    ok, world, error = simulate_on_copy(scene, "box_a", steps, skills, skills_dirs=dirs)
    assert ok, error
    assert world.clock["box_a"] == 1.0
