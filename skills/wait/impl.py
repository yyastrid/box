def run(world, robot_id: str, args: dict) -> dict:
    t = float(args["seconds"])
    world.idle(robot_id, t)
    world.advance(robot_id, t)
    return {
        "ok": True,
        "error_code": None,
        "detail": "",
        "duration_s": round(t, 3),
    }
