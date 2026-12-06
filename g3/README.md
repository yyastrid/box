# 组三（g3）：Skill 插件库、执行前校验与盒子主程序

yy 实现了插件化运行时、双盒子演示和从中文指令独立抽取目标的后置核对。合并版采用了 Shuxiao Ma 的单盒子派单与日志、执行后送达核验和确定性变异评测。 [队友版本 `1c6ec70`](https://github.com/Msmile-shiny/SwarmIntelligence_challengecup/commit/1c6ec7032abce32a9e6b08e3d68bd8e080d78b91)

## 模块说明

| 模块 | 职责 |
| :--- | :--- |
| `g3/skills_runtime.py` | 扫描并缓存加载插件，在守护线程中运行世界副本。按时成功的调用提交副本状态，超时的调用返回 `E_TIMEOUT` 并丢弃副本结果。支持 `E_INJECTED` 故障注入。 |
| `g3/validator.py` | 检查计划格式、技能清单、参数和物理前提。目录中有对应插件时，使用插件在世界副本上预演，其余技能按共用规范预演。 |
| `g3/box_agent.py` | `BoxAgent` 盒子主程序：实现协议 v0 竞标（`TASK`/`BID`/`CLAIM`/`RESULT`/`HEARTBEAT`）、早到 `BID` 暂存、连续接单 `projected_state` 算价、`sync_world` + `pending` 防旧快照回滚、可选 `verify_result` 送达核验。 |
| `g3/main.py` | 单盒子派单、`--demo` 双盒子演示、`--out` 消息导出、`--verify-result` 任务结果核验和真实模块接入。 |
| `g3/verifier.py` | R5 执行后结果核对器：提供 `verify_delivery`（子任务 `spec` 核对）、`verify_goal`（外部独立目标核对）、`verify_instruction_outcome`（不依赖人工标注 `goal` 的中文指令后置状态核对器）与 `plan_with_post_verify` 错误反馈重规划包装器。 |
| `g3/r5_eval.py` | R5 离线评测覆盖原基线、异构计划、闭环重规划和 173 条错误变异。补充实验单独核验 R1 的 11 条可行参考计划与 83 条错误变异。 |
| `g3/test_r5.py` | R5 盒子级送达核验（`--verify-result` / `E_GOAL_MISMATCH`）独立测试。 |

## R5 怎样选择验收目标

启用 `--verify-result` 的盒子和沙盒返工函数 `plan_with_post_verify` 都按以下顺序选取当前任务的验收依据。

| 任务方提供的内容 | 核验方式 | 验收来源 |
| --- | --- | --- |
| 明确标为 `feasible=false` | 依照指定机器人的不可行标注处理，使用题目给出的原因 | `feasible` |
| 非空的 `goal` | 按标注逐项核验。除了送达，可以同时要求返程、汇报或等待 | `goal` |
| 只有单件送达的 `spec` | 用 `spec` 核对指定物体是否放在指定地点，并自动从原句补全等待、汇报或送完返程等附加要求 | `spec` |
| 只有中文指令 | 方案 C 结合本次起始场景和机器人独立推导条件 | `instruction` |

从题库读出记录 `item` 后，调用 `plan_with_post_verify(planner, item, item["robot"], skills, scene)` 即可使用该题的标注。传入 `item["instruction"]` 表示只提供原句。同一句话在另一台机器人或另一份场景中可能有不同目标，因此按本次任务携带的标注选择。规划器首次调用只收到原句、机器人编号、技能和场景。验收失败时，返工提示带有具体差错。

盒子完成核验后，消息日志的 `RESULT.payload.verification` 记录 `source`、`ok` 和未满足的条件。默认竞价器可为单件送达报价。纯等待、汇报等指令可以直接交给沙盒返工函数核验。

题库的前 40 条随起始包提供，新增 12 条署名 `yy`。出题时记录指令、机器人和可行性。可行题填写预期终态 `goal` 及一份参考计划，不可行题填写 `why_infeasible` 并将目标与步骤留空。`python -m box.check_data` 会在沙盒中运行参考计划，检查结果是否满足已写下的目标。中央 6 个演示子任务另在 `data/subtasks.json` 中给出人工拆好的物体和目的地。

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

省略 `--task` 时，A 默认执行 `t1`，B 默认执行 `t2`。`--timeout` 设置替身演示的等待上限。

## 三组拼接切换真实模块

组一规划器和组二通信端点就绪后，可通过 `模块:函数` 传入。下面的模块路径是联调示例。

```powershell
uv run --offline python -m g3.main --robot box_a --planner g1.planner:plan --transport g2.transport:make_endpoint --verify-result
```
