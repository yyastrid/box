from box import contracts as C


def run(world, robot_id: str, args: dict) -> dict:
    to = args["location"]
    if to not in world.loc_xy:
        return {
            "ok": False,
            "error_code": C.E_UNKNOWN_TARGET,
            "detail": f"没有地点 {to!r}",
            "duration_s": 0.0,
        }
    t = world.travel_time(robot_id, to)
    world.move(robot_id, to)
    world.advance(robot_id, t)
    return {
        "ok": True,
        "error_code": None,
        "detail": "",
        "duration_s": round(t, 3),
    }
