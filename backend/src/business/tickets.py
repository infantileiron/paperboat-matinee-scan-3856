from .density import FEATURE_NAMES

ACTIONABLE_SHIFT = 1.25


def _assign(evidence):
    camera, ack, retry = evidence
    guidance = max(camera, retry) >= ACTIONABLE_SHIFT
    network = ack >= ACTIONABLE_SHIFT
    if guidance and network:
        return "入口与链路联合复演"
    if guidance:
        return "复核入口提示和机位"
    if network:
        return "复查回执链路"
    return "人工抽查窗口原始记录"


def classify(row, baseline, min_scans):
    base = {
        "case_id": row["case_id"], "setup": row["setup"],
        "performance": row["performance"], "scan_count": int(row["scan_count"]),
        "lof_score": None, "relative_shifts": None,
    }
    if row["scan_count"] < min_scans:
        return dict(base, action="补采验票窗口", reason="汇总笔数不足")
    if baseline is None:
        return dict(base, action="补同布置类型参考场次", reason="缺少可独立校准的同类数据")
    score, evidence = baseline.score(row)
    flagged = score < baseline.threshold
    return dict(
        base, lof_score=round(score, 4),
        relative_shifts=dict(zip(FEATURE_NAMES, evidence.round(4).tolist())),
        action=_assign(evidence) if flagged else "常规现场巡看",
        reason="低于独立场次校准门线" if flagged else "处于历史局部密度覆盖",
    )
