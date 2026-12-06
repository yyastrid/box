# skill 包（组三负责）

每个 skill 一个文件夹，约定 v0：

```
skills/<name>/skill.json   说明书（MCP 工具定义 + _meta.failure_codes），要通过 schemas/skill.schema.json
skills/<name>/impl.py      def run(world, robot_id, args) -> {"ok", "error_code", "detail", "duration_s"}
```

`impl.py` 只能通过数字世界的本体接口（`world.move / attach / detach / say / idle / advance` 和查询属性）改状态。
加一个新 skill = 加一个文件夹，主程序不改一行。`tests/fixtures/skills/` 里有两个例子。
