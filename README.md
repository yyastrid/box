# 协作盒子作业 0

本仓库收录组三的技能插件、执行前校验、盒子主程序和 R5 送达核验。单盒子和双盒子演示可使用替身规划器与进程内通信离线运行。两机演示依赖组一的端侧模型和组二的通信与中央模块。 [任务书](Tasks.pdf) · [组三运行说明](g3/README.md) · [R5 报告](results/g3/r5_verify.md)

## 验证与演示

```bash
uv sync --locked
uv run --offline python -m box.check_data
uv run --offline pytest tests/test_kit.py tests/test_g3_skills.py tests/test_g3_box.py g3 -q
uv run --offline python -m g3.main --demo --verify-result
```

`data/instructions.jsonl` 包含 40 条起始指令和 yy 新增的 12 条指令。 [R1 指令说明](results/g3/r1_instructions_notes.md)
