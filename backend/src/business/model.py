from collections import Counter
from math import isfinite

from .density import fit_baseline
from .tickets import classify
from .windows import split_rows


def calculate(rows, options):
    tail = options.get("tail_fraction", .08)
    minimum = options.get("min_scans", 12)
    if set(options) - {"tail_fraction", "min_scans"}:
        raise ValueError("只支持 tail_fraction 和 min_scans 参数")
    if isinstance(tail, bool) or not isinstance(tail, (int, float)) or not isfinite(tail) or not .03 <= tail <= .25:
        raise ValueError("tail_fraction 须在 0.03 至 0.25 之间")
    if isinstance(minimum, bool) or not isinstance(minimum, int) or not 8 <= minimum <= 40:
        raise ValueError("min_scans 须为 8 至 40 的整数")
    if not 40 <= len(rows) <= 4000:
        raise ValueError("入口分析需要 40 至 4,000 条汇总窗口")
    candidates, history = split_rows(rows, minimum)
    if not candidates:
        raise ValueError("请提供当前验票窗口汇总")
    baselines = {}
    for setup, reference in sorted(history.items()):
        baseline = fit_baseline(reference, tail)
        if baseline:
            baselines[setup] = baseline
    if not baselines:
        raise ValueError("至少一种布置需 5 个独立历史场次，含 24 条拟合和 12 条校准窗口")
    items = [classify(row, baselines.get(row["setup"]), minimum) for row in candidates]
    return {"metrics": {
        "tail_fraction": tail, "min_scans": minimum,
        "baselines": [{"setup": setup, **baseline.detail} for setup, baseline in baselines.items()],
        "action_counts": dict(Counter(item["action"] for item in items)),
    }, "items": items}
