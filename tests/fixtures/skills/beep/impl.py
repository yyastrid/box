def run(world, robot_id, args):
    world.advance(robot_id, 1.0)
    return {"ok": True, "error_code": None, "detail": "beep", "duration_s": 1.0}
