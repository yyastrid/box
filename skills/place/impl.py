from box import contracts as C


def run(world, robot_id: str, args: dict) -> dict:
    r = world.robots[robot_id]
    if r["holding"] is None:
        return {
            "ok": False,
            "error_code": C.E_HANDS_EMPTY,
            "detail": "手上没有物体",
            "duration_s": 0.0,
        }
    t = world.durations["place"]
    world.detach(robot_id)
    world.advance(robot_id, t)
    return {
        "ok": True,
        "error_code": None,
        "detail": "",
        "duration_s": round(t, 3),
    }
