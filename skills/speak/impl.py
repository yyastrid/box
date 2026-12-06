def run(world, robot_id: str, args: dict) -> dict:
    t = world.durations["speak"]
    world.say(robot_id, args["text"])
    world.advance(robot_id, t)
    return {
        "ok": True,
        "error_code": None,
        "detail": "",
        "duration_s": round(t, 3),
    }
