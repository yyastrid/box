"""组一：决策模块的输出必须是合法、可执行的格式。这里只检查格式；做得好不好用 box.eval_plan 评测。"""
import pytest

import adapters
from box import contracts as C

SCENE, SKILLS = C.load_scene(), C.load_skills()
SKILL_BY_NAME = {s["name"]: s for s in SKILLS}
# 每类取两条（都来自 tune 集），覆盖单步、多步、口语、做不到
SAMPLE = []
for cat in ["single", "multi", "colloquial", "infeasible"]:
    SAMPLE += [x for x in C.load_instructions("tune") if x["category"] == cat][:2]


@pytest.mark.parametrize("item", SAMPLE, ids=lambda x: x["id"])
def test_plan_output_is_valid(item):
    out = adapters.g1_plan(item["instruction"], item["robot"], SKILLS, SCENE)
    assert C.schema_errors(out, "plan") == []
    for step in out["steps"]:
        assert step["skill"] in SKILL_BY_NAME, f"清单里没有 {step['skill']}"
        assert C.args_errors(step["args"], SKILL_BY_NAME[step["skill"]]) == []


def test_plan_says_infeasible_with_reason():
    item = next(x for x in C.load_instructions("tune") if x["id"] == "i05")   # 帮我把门打开
    out = adapters.g1_plan(item["instruction"], item["robot"], SKILLS, SCENE)
    assert out["feasible"] is False and out["steps"] == [] and out["reason"].strip()
