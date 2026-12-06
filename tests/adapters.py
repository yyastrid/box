"""测试和你的代码之间的接线板（照 CS336 的 tests/adapters.py）。

测试只调用这里的函数。每组把自己负责的函数改成调用自己的实现即可，代码怎么组织由你们自己定
（建议分别放在 g1/、g2/、g3/ 包里）。一开始所有函数都抛 NotImplementedError，对应的测试全部失败；
接上一个，就多通过一组测试。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from box.contracts import Bidder, Planner, Transport
from box.world import World


# ============ 组一：端侧大模型决策 ============

def g1_plan(instruction: str, robot_id: str, skills: list[dict], scene: dict) -> dict:
    """返回符合 schemas/plan.schema.json 的字典：{"feasible", "steps": [{"skill", "args"}], "reason"}。

    instruction：一句中文指令；robot_id：执行它的机器人（box_a 或 box_b）；
    skills：skill 清单（data/skills.json 里的 skills）；scene：当前场景（格式同 data/scene.json）。
    """
    raise NotImplementedError


# ============ 组二：通信与协商 ============

def g2_make_transport_pair(workdir: Path) -> tuple[Transport, Transport]:
    """在本机建两个真正走网络（回环地址）的端点，节点编号分别是 "node_a"、"node_b"，并且已经互相连通。

    每个端点要有：node_id 属性、send(msg)、on_message(callback)、close()。
    msg 是符合 schemas/message.schema.json 的字典；to 为对方编号时只发给对方，为 "*" 时广播（不发回给自己）。
    """
    raise NotImplementedError


def g2_run_demo(config: dict) -> dict:
    """在本机跑一次完整协作（中央 + 每个盒子各一个节点，走真正的网络），跑完返回汇总。

    config 的键：
      scene, subtasks（data/subtasks.json 的 subtasks）, robots（如 ["box_a", "box_b"]）,
      workdir（Path，把消息日志写到 workdir/messages.jsonl，每行 {"msg": 消息, "bytes": 编码后字节数}）,
      time_scale（假执行时真实等待 = 模拟耗时 × time_scale）, heartbeat_s, heartbeat_timeout_s, bid_timeout_s,
      faults：{"fail_task": {task_id: 失败码}, "crash_on_task": {盒子编号: task_id}}（都可以缺省）。
    返回值要符合 schemas/summary.schema.json。协议规则见任务书“盒子之间怎么说话（协议 v0）”：
    中央只发任务、记录、判断掉线；谁来做由盒子之间协商（群发 BID，各自用 pick_winner 算，中标者群发 CLAIM）。
    """
    raise NotImplementedError


# ============ 组三：skill 库与盒子主程序 ============

def g3_list_skills(skills_dirs: list[Path]) -> list[dict]:
    """扫描这些目录里的 skill 包，返回说明书列表（每项符合 schemas/skill.schema.json）。"""
    from g3.skills_runtime import list_skills
    return list_skills(skills_dirs)


def g3_call_skill(skills_dirs: list[Path], world: World, robot_id: str, name: str, args: dict,
                  timeout_s: float = 10.0, inject: Optional[str] = None) -> dict:
    """执行一个 skill，返回 {"ok", "error_code", "detail", "duration_s"}。

    inject 不为空时，不执行、直接返回这个失败码（用来做故障注入）；超过 timeout_s 秒没返回算 E_TIMEOUT。
    """
    from g3.skills_runtime import call_skill
    return call_skill(skills_dirs, world, robot_id, name, args, timeout_s=timeout_s, inject=inject)


def g3_validate_plan(plan: dict, skills: list[dict], scene: dict, robot_id: str) -> list[str]:
    """执行前检查决策模块的输出，返回问题列表（空列表 = 可以执行）。"""
    from g3.validator import validate_plan
    return validate_plan(plan, skills, scene, robot_id)


def g3_make_box(robot_id: str, world: World, planner: Planner, transport: Transport, bidder: Bidder,
                skills_dirs: list[Path], peers: list[str], heartbeat_s: float = 0.5, bid_timeout_s: float = 1.0,
                time_scale: float = 0.0) -> Any:
    """造一个盒子（还没启动）。返回的对象要有 start() 和 stop()。

    peers 是所有盒子的编号（包括自己）。盒子按协议 v0 工作：
      收到 TASK：用 bidder 算出自己的报价，群发 BID；
      收齐 peers 里其他盒子对这个任务的 BID（或等满 bid_timeout_s），用 box.world.pick_winner 算中标者；
      自己中标就群发 CLAIM，把任务排进队列，依次“同步场景 → 规划 → 校验 → 逐个执行”，做完给中央发 RESULT；
      每隔 heartbeat_s 秒群发一次 HEARTBEAT。
    time_scale > 0 时，每个 skill 执行后真实等待 模拟耗时 × time_scale 秒。
    """
    from g3.box_agent import BoxAgent
    return BoxAgent(
        robot_id=robot_id,
        world=world,
        planner=planner,
        transport=transport,
        bidder=bidder,
        skills_dirs=skills_dirs,
        peers=peers,
        heartbeat_s=heartbeat_s,
        bid_timeout_s=bid_timeout_s,
        time_scale=time_scale,
    )
