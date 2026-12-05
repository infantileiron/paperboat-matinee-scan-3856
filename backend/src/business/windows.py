from collections import defaultdict
from hashlib import sha256


def validate(row):
    scans, retries = row["scan_count"], row["retry_count"]
    if not (0 < scans <= 100_000 and scans == int(scans) and 0 <= retries <= scans and retries == int(retries)):
        raise ValueError(f"{row['case_id']} 扫描和重试须为整数，重试数不得超过扫描数")
    if not (1 <= row["camera_p90_ms"] <= 60_000 and 1 <= row["ack_p90_ms"] <= 60_000):
        raise ValueError(f"{row['case_id']} 延迟超出 1 至 60,000 毫秒量程")


def measurements(row):
    return [row["camera_p90_ms"], row["ack_p90_ms"], row["retry_count"] / row["scan_count"]]


def split_rows(rows, min_scans):
    candidates, references = [], defaultdict(list)
    for row in sorted(rows, key=lambda record: record["case_id"]):
        validate(row)
        if row["cohort"] == "candidate":
            candidates.append(row)
        elif row["scan_count"] >= min_scans:
            references[row["setup"]].append(row)
    for setup, history in references.items():
        candidate_shows = {row["performance"] for row in candidates if row["setup"] == setup}
        references[setup] = [row for row in history if row["performance"] not in candidate_shows]
    return candidates, references


def partition(rows):
    shows = sorted({row["performance"] for row in rows}, key=lambda key: (sha256(key.encode()).digest(), key))
    if len(shows) < 5:
        return [], []
    calibration_shows = set(shows[::3])
    return (
        [row for row in rows if row["performance"] not in calibration_shows],
        [row for row in rows if row["performance"] in calibration_shows],
    )
