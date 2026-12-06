from box import contracts as C


def run(world, robot_id: str, args: dict) -> dict:
    obj = args["object"]
    r = world.robots[robot_id]
    if obj not in world.objects:
        return {
            "ok": False,
            "error_code": C.E_UNKNOWN_TARGET,
            "detail": f"没有物体 {obj!r}",
            "duration_s": 0.0,
        }
    if r["holding"] is not None:
        return {
            "ok": False,
            "error_code": C.E_HANDS_FULL,
            "detail": f"手上已经拿着 {r['holding']}",
            "duration_s": 0.0,
        }
    if world.objects[obj]["at"] != r["at"]:
        return {
            "ok": False,
            "error_code": C.E_NOT_HERE,
            "detail": f"{obj} 不在 {r['at']}",
            "duration_s": 0.0,
        }
    if world.objects[obj]["weight_kg"] > r["payload_kg"]:
        return {
            "ok": False,
            "error_code": C.E_TOO_HEAVY,
            "detail": f"{obj} 重 {world.objects[obj]['weight_kg']}kg，超过载重 {r['payload_kg']}kg",
            "duration_s": 0.0,
        }
    t = world.durations["pick"]
    world.attach(robot_id, obj)
    world.advance(robot_id, t)
    return {
        "ok": True,
        "error_code": None,
        "detail": "",
        "duration_s": round(t, 3),
    }
