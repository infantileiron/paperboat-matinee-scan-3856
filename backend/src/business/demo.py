from random import Random


def rows():
    rng = Random(5443)
    out = []
    for mode, base_camera, base_ack in [("fixed-rail", 360, 190), ("mobile", 530, 310)]:
        for show in range(9):
            for slot in range(9):
                n = rng.randint(22, 48)
                shade = slot % 3
                out.append(_row(
                    f"PH-{mode}-{show:02d}-{slot:02d}", "history", mode, f"M-{show:02d}", n,
                    round(rng.gauss(base_camera + 27 * shade, 24), 2),
                    round(rng.gauss(base_ack + 25 * (slot % 2), 19), 2),
                    max(0, min(n, round(n * rng.gauss(.07 + .043 * shade, .027)))),
                ))
    for i, (mode, count, camera, ack, retry) in enumerate([
        ("fixed-rail", 35, 392, 205, 3),
        ("fixed-rail", 30, 1120, 195, 15),
        ("mobile", 36, 545, 1100, 3),
        ("mobile", 40, 1250, 1550, 16),
        ("new-lane", 37, 510, 280, 5),
        ("fixed-rail", 5, 840, 1210, 4),
        ("mobile", 45, 566, 321, 5),
    ], 1):
        out.append(_row(f"PM-{i:02d}", "candidate", mode, "MAT-NEW", count, camera, ack, retry))
    return out


def _row(case_id, cohort, setup, performance, count, camera, ack, retry):
    return {
        "case_id": case_id, "cohort": cohort, "setup": setup, "performance": performance,
        "scan_count": count, "camera_p90_ms": camera, "ack_p90_ms": ack,
        "retry_count": retry,
    }
