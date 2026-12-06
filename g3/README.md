# 组三（g3）：Skill 插件库、执行前校验与盒子主程序

yy 实现了插件化运行时、双盒子演示和从中文指令独立抽取目标的后置核对。合并版采用了 Shuxiao Ma 的超时进程终止、单盒子派单与日志、执行后送达核验和确定性变异评测。 [队友版本 `1c6ec70`](https://github.com/Msmile-shiny/SwarmIntelligence_challengecup/commit/1c6ec7032abce32a9e6b08e3d68bd8e080d78b91)

## 模块说明

| 模块 | 职责 |
| :--- | :--- |
| `g3/skills_runtime.py` | 动态扫描插件并校验参数，在子进程中运行技能。成功时提交世界副本，超时后终止子进程并返回 `E_TIMEOUT`。支持 `E_INJECTED` 故障注入。 |
| `g3/validator.py` | 检查计划格式、技能清单、参数和物理前提。内置技能按共用规范预演，扩展或覆盖的技能在副本上运行插件。 |
| `g3/box_agent.py` | `BoxAgent` 盒子主程序：实现协议 v0 竞标（`TASK`/`BID`/`CLAIM`/`RESULT`/`HEARTBEAT`）、早到 `BID` 暂存、连续接单 `projected_state` 算价、`sync_world` + `pending` 防旧快照回滚、可选 `verify_result` 送达核验。 |
| `g3/main.py` | 单盒子派单、`--demo` 双盒子演示、`--out` 消息导出、`--verify-result` 送达核验和真实模块接入。 |
| `g3/verifier.py` | R5 执行后结果核对器：提供 `verify_delivery`（子任务 `spec` 核对）、`verify_goal`（外部独立目标核对）、`verify_instruction_outcome`（不依赖人工标注 `goal` 的中文指令后置状态核对器）与 `plan_with_post_verify` 错误反馈重规划包装器。 |
| `g3/r5_eval.py` | R5 离线对比评测脚本（含基线真实错题分析、五类盲区对比、正样本与异构计划误判率消融、闭环重规划及 173 条确定性变异集交叉评测）。 |
| `g3/test_r5.py` | R5 盒子级送达核验（`--verify-result` / `E_GOAL_MISMATCH`）独立测试。 |

## 常用运行与验证命令

依赖安装完成后，在项目根目录运行以下命令。

```powershell
# 1. 验证 R1 扩充后的 52 条指令集
uv run --offline python -m box.check_data

# 2. 运行起始包和组三测试
uv run --offline pytest tests/test_kit.py tests/test_g3_skills.py tests/test_g3_box.py g3 -q

# 3. 让单个盒子执行指定子任务并导出消息
uv run --offline python -m g3.main --robot box_a --planner stub --transport stub --task t1 --out results/g3/stub_box_a.json

# 4. 单机双盒子 6 子任务完整演示（可选 --verify-result 开启 R5 送达核验）
uv run --offline python -m g3.main --demo
uv run --offline python -m g3.main --demo --verify-result --out results/g3/stub_demo_messages.json

# 5. 复现 R5 实验汇总并导出变异实验的逐案例记录
uv run --offline python -m g3.r5_eval --out results/g3/r5_eval_results.json --cases-out results/g3/r5_mutation_cases.jsonl
```

省略 `--task` 时，A 默认执行 `t1`，B 默认执行 `t2`。`--timeout` 设置替身演示的等待上限。自定义 Python 脚本直接调用技能执行器时，在 `if __name__ == "__main__":` 下启动，以支持 Windows 子进程。

## 三组拼接切换真实模块

组一规划器和组二通信端点就绪后，可通过 `模块:函数` 传入。下面的模块路径是联调示例。

```powershell
uv run --offline python -m g3.main --robot box_a --planner g1.planner:plan --transport g2.transport:make_endpoint --verify-result
```
