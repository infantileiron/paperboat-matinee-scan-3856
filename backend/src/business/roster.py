"""班次抽查清单的选择策略（纯函数，不依赖数据库或 Web 框架）。

业务口径（来自值守组需求）：

* 每班只有 ``capacity``（默认 4）个验票窗口回看名额；
* 第一次出清单时没有任何已核实回报，完全按 LOF 离群程度从强到弱挑选；
* 收到「误报 / 真故障」回报后，用**同布置（setup）已核实样本**做平滑估计，
  再决定哪些未领窗口最可能真有故障；
* 每次重排都为「没查过的节拍」保留一个探索名额（仍有未查候选时）；
* 已领单（被值守人占住本班名额）的窗口锁定，晚到的回报只能影响未领选择；
* 每个入选窗口都返回可直接抄上清单的中文入选理由。

排序只使用 run 结果里已有的 ``lof_score``（越低越离群，``None`` 表示
笔数不足或缺少同布置基线、无法评分），保证在不同进程/测试间结果一致。
"""

from dataclasses import dataclass
from math import isfinite

CAPACITY = 4
PICK_OUTLIER = "outlier"        # 首轮：按离群程度
PICK_CALIBRATED = "calibrated"  # 回报后：同布置核实率校准
PICK_EXPLORE = "explore"        # 未查节拍探索名额
PICK_DATA_GAP = "data_gap"      # 无法评分时的补位（补采/补参考）

OUTCOME_TRUE = "true_fault"
OUTCOME_FALSE = "false_alarm"

OUTCOME_ALIASES = {
    "true_fault": OUTCOME_TRUE,
    "true": OUTCOME_TRUE,
    "fault": OUTCOME_TRUE,
    "real_fault": OUTCOME_TRUE,
    "confirmed_fault": OUTCOME_TRUE,
    "真故障": OUTCOME_TRUE,
    "故障": OUTCOME_TRUE,
    "误判为故障": OUTCOME_TRUE,
    "false_alarm": OUTCOME_FALSE,
    "false": OUTCOME_FALSE,
    "false_positive": OUTCOME_FALSE,
    "false-positive": OUTCOME_FALSE,
    "false alarm": OUTCOME_FALSE,
    "误报": OUTCOME_FALSE,
    "误判": OUTCOME_FALSE,
}

FEATURE_LABELS = {
    "camera_p90_ms": "读码 P90 时延",
    "ack_p90_ms": "回执 P90 时延",
    "retry_share": "重扫占比",
}


def normalize_outcome(value):
    """把接口可能收到的中英文回报口径归一为 true_fault / false_alarm。"""
    if value is None:
        raise ValueError("回报结论必须是 true_fault（真故障）或 false_alarm（误报）")
    key = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    # 中文不受 lower/replace 影响；先查原词，再查归一化键。
    if str(value).strip() in OUTCOME_ALIASES:
        return OUTCOME_ALIASES[str(value).strip()]
    if key in OUTCOME_ALIASES:
        return OUTCOME_ALIASES[key]
    raise ValueError(f"未知回报结论：{value!r}（应为 true_fault 或 false_alarm）")


def outlier_key(item):
    """离群程度排序键：有分的按 LOF 得分升序（越低越离群），无分的垫后，
    再以 case_id 保证完全确定。"""
    score = item.get("lof_score")
    if score is None:
        return (1, 0.0, str(item.get("case_id", "")))
    score = float(score)
    if not isfinite(score):
        return (1, 0.0, str(item.get("case_id", "")))
    return (0, score, str(item.get("case_id", "")))


def scored_items(items):
    return [item for item in items if item.get("lof_score") is not None]


def outlier_rank_map(items):
    """返回 {case_id: 离群排序名次（1 起）}，只在可评分窗口内排名。"""
    ranked = sorted(scored_items(items), key=outlier_key)
    return {item["case_id"]: index + 1 for index, item in enumerate(ranked)}


def setup_estimates(reports, setups):
    """按布置汇总已核实样本，Beta(1,1)（拉普拉斯）平滑估计真故障概率。

    ``reports`` 为含 ``setup`` 与 ``outcome`` 的映射序列（可以是全库累计的
    同布置核实样本）。零样本布置的估计为 0.5，排序时自然回落到离群程度。
    """
    stats = {setup: {"setup": setup, "verified": 0, "true_fault": 0,
                     "false_alarm": 0, "fault_probability": 0.5}
             for setup in setups}
    for report in reports:
        setup = report.get("setup") or "unknown"
        outcome = normalize_outcome(report.get("outcome"))
        bucket = stats.setdefault(setup, {"setup": setup, "verified": 0,
                                         "true_fault": 0, "false_alarm": 0,
                                         "fault_probability": 0.5})
        bucket["verified"] += 1
        if outcome == OUTCOME_TRUE:
            bucket["true_fault"] += 1
        else:
            bucket["false_alarm"] += 1
    for setup, bucket in stats.items():
        n, k = bucket["verified"], bucket["true_fault"]
        bucket["fault_probability"] = round((k + 1.0) / (n + 2.0), 4)
    return sorted(stats.values(), key=lambda row: (row["setup"]))


def estimate_for(estimates, setup):
    for row in estimates:
        if row["setup"] == setup:
            return row
    return {"setup": setup, "verified": 0, "true_fault": 0, "false_alarm": 0,
            "fault_probability": 0.5}


def _cutoff_text(item, cutoffs):
    if not cutoffs:
        return ""
    cutoff = cutoffs.get(item.get("setup"))
    if cutoff is None:
        return ""
    return f"同布置校准门线 {cutoff:.4f}"


def _evidence_clause(item):
    shifts = item.get("relative_shifts") or {}
    parts = []
    for field, label in FEATURE_LABELS.items():
        value = shifts.get(field)
        if isinstance(value, (int, float)) and isfinite(float(value)):
            parts.append(f"{label}缩放偏移 {float(value):+.2f}")
    return "、".join(parts)


def initial_reason(item, rank, n_scored, cutoffs):
    score = item.get("lof_score")
    cutoff_clause = _cutoff_text(item, cutoffs)
    evidence = _evidence_clause(item)
    if score is None:
        return (
            f"首轮按离群程度挑窗：{item.get('case_id')}（{item.get('setup')}）"
            f"暂无 LOF 离群分（{item.get('reason') or '缺少可评分数据'}），"
            f"按清单名额补入并安排补采/补参考；业务分流为「{item.get('action')}」。"
        )
    bits = [
        f"首轮按离群程度入选：LOF 新颖性得分 {float(score):.4f}（得分越低越离群"
        + (f"，{cutoff_clause}）" if cutoff_clause else "）"),
        f"在 {n_scored} 个可评分候核窗口中离群程度排第 {rank}",
    ]
    if evidence:
        bits.append(f"证据偏离：{evidence}")
    if item.get("action"):
        bits.append(f"分流动作「{item['action']}」")
    return "；".join(bits) + "。"


def calibrated_reason(item, est, rank, cutoffs):
    score = item.get("lof_score")
    pct = f"{est['fault_probability']:.0%}"
    if est["verified"] > 0:
        head = (
            f"回报校准入选：同布置「{item.get('setup')}」已有 {est['verified']} 个"
            f"已核实样本（真故障 {est['true_fault']}、误报 {est['false_alarm']}），"
            f"Beta(1,1) 平滑估计真故障概率 {pct}"
        )
    else:
        head = (
            f"回报校准入选：同布置「{item.get('setup')}」暂无已核实回报，"
            f"故障概率取平滑先验 {pct}，仍以离群程度为主依据"
        )
    score_clause = f"该窗口 LOF 得分 {float(score):.4f}" if score is not None else "该窗口暂无 LOF 得分"
    cutoff_clause = _cutoff_text(item, cutoffs)
    if cutoff_clause:
        score_clause += f"（{cutoff_clause}）"
    evidence = _evidence_clause(item)
    tail = [f"在未锁定候选中按「同布置故障概率→离群程度」排序第 {rank}", score_clause]
    if evidence:
        tail.append(f"证据偏离：{evidence}")
    if item.get("action"):
        tail.append(f"分流动作「{item['action']}」")
    return head + "；" + "，".join(tail) + "。"


def explore_reason(item, rank, n_scored, cutoffs):
    score = item.get("lof_score")
    if score is None:
        score_clause = f"暂无可比 LOF 离群分（{item.get('reason') or '数据不足'}）"
    else:
        score_clause = f"LOF 得分 {float(score):.4f}（越低越离群"
        cutoff_clause = _cutoff_text(item, cutoffs)
        if cutoff_clause:
            score_clause += f"，{cutoff_clause}"
        score_clause += "）"
    rank_clause = (
        f"在 {n_scored} 个可评分的未查节拍中离群程度排第 {rank}"
        if rank is not None else "在未查节拍中按离群程度排在最前"
    )
    evidence = _evidence_clause(item)
    text = (
        f"未查节拍探索名额：{item.get('case_id')}（{item.get('setup')}）本班尚无领单/回报记录，"
        f"为覆盖已核实样本未触达的节拍而保留本名额；{rank_clause}，{score_clause}"
    )
    if evidence:
        text += f"；证据偏离：{evidence}"
    if item.get("action"):
        text += f"；分流动作「{item['action']}」"
    return text + "。"


@dataclass
class PlannedEntry:
    case_id: str
    setup: str
    pick: str
    reason: str
    detail: dict

    def as_dict(self, position):
        return {
            "position": position,
            "case_id": self.case_id,
            "setup": self.setup,
            "pick": self.pick,
            "reason": self.reason,
            "detail": self.detail,
        }


def _detail(item, **extra):
    detail = {
        "lof_score": item.get("lof_score"),
        "action": item.get("action"),
        "item_reason": item.get("reason"),
        "relative_shifts": item.get("relative_shifts"),
    }
    detail.update(extra)
    return detail


def initial_plan(items, capacity=CAPACITY, cutoffs=None):
    """第一次出清单：纯粹按离群程度取前 ``capacity`` 个。"""
    capacity = max(1, int(capacity))
    ranked = sorted(items, key=outlier_key)
    ranks = outlier_rank_map(items)
    n_scored = len(scored_items(items))
    plan = []
    for item in ranked[:capacity]:
        rank = ranks.get(item["case_id"])
        pick = PICK_OUTLIER if item.get("lof_score") is not None else PICK_DATA_GAP
        reason = initial_reason(item, rank or len(ranked), n_scored, cutoffs)
        plan.append(PlannedEntry(
            case_id=item["case_id"], setup=item.get("setup", ""), pick=pick,
            reason=reason,
            detail=_detail(item, outlier_rank=rank, n_scored=n_scored,
                           selection="outlier_degree"),
        ))
    return plan


def adaptive_plan(items, capacity=CAPACITY, reports=(), claimed_cases=(),
                  checked_cases=(), existing=(), cutoffs=None):
    """回报到达后的重排策略。

    * ``claimed_cases``：本班已领单窗口——锁定，保留清单原条目与理由，
      占住 ``capacity`` 名额，任何晚到回报都不能替换（需求硬性规则）；
    * ``reports``：全部已核实样本（按布置汇总估计用，可跨班次累计）；
    * ``checked_cases``：本班已有回报记录的窗口——视为查过的节拍，
      不能再占「未查节拍」探索名额；但其结论已进入同布置估计，本人仍可
      作为校准候选参与排序；
    * 剩余名额先留 1 个给「没查过的节拍」中离群最强者（探索），其余按
      同布置核实故障概率降序、离群程度升序补选（校准）。
    """
    capacity = max(1, int(capacity))
    by_id = {item["case_id"]: item for item in items}
    estimates = setup_estimates(reports, {item.get("setup") for item in items})
    ranks = outlier_rank_map(items)
    n_scored = len(scored_items(items))

    existing_by_case = {row["case_id"]: row for row in existing}
    claimed_set = set(claimed_cases)
    claimed_order = [row["case_id"] for row in existing if row["case_id"] in claimed_set]
    # 若已有条目顺序里没有（理论上不会），按 claimed_cases 给定顺序兜底。
    seen = set(claimed_order)
    for cid in claimed_cases:
        if cid not in seen:
            claimed_order.append(cid)
            seen.add(cid)

    pinned = []
    for cid in claimed_order[:capacity]:
        old = existing_by_case.get(cid)
        item = by_id.get(cid)
        if old is not None:
            pinned.append(PlannedEntry(
                case_id=cid, setup=old.get("setup") or (item or {}).get("setup", ""),
                pick=old.get("pick") or PICK_OUTLIER,
                reason=old.get("reason") or (initial_reason(item, ranks.get(cid), n_scored, cutoffs)
                                             if item else f"{cid} 已领单，占用本班名额。"),
                detail=old.get("detail") or _detail(item or {}, locked="claimed"),
            ))
        elif item is not None:
            pinned.append(PlannedEntry(
                case_id=cid, setup=item.get("setup", ""), pick=PICK_OUTLIER,
                reason=initial_reason(item, ranks.get(cid), n_scored, cutoffs)
                + " 该窗口已领单，锁定本班名额。",
                detail=_detail(item, locked="claimed"),
            ))

    locked = {entry.case_id for entry in pinned}
    checked = set(checked_cases)
    # 未领窗口都可以参与重排；已领的锁定不动。
    pool = [item for item in items if item["case_id"] not in locked]

    free_slots = capacity - len(pinned)
    plan = list(pinned)
    if free_slots <= 0 or not pool:
        return plan

    # 1) 探索名额：只在「没查过的节拍」（本班无回报、也未领单）中取离群最强者。
    explore_pool = [item for item in pool if item["case_id"] not in checked]
    explore_item = sorted(explore_pool, key=outlier_key)[0] if explore_pool else None
    if explore_item is not None:
        explore_rank = ranks.get(explore_item["case_id"])
        plan.append(PlannedEntry(
            case_id=explore_item["case_id"], setup=explore_item.get("setup", ""),
            pick=PICK_EXPLORE,
            reason=explore_reason(explore_item, explore_rank, n_scored, cutoffs),
            detail=_detail(explore_item, outlier_rank=explore_rank, n_scored=n_scored,
                           selection="explore_unchecked_beat", reserved_slot=True),
        ))
        free_slots -= 1
        pool = [item for item in pool if item["case_id"] != explore_item["case_id"]]

    # 2) 校准补选：同布置已核实故障概率优先，组内按离群程度。
    def calibrated_key(item):
        estimate = estimate_for(estimates, item.get("setup"))
        return (-float(estimate["fault_probability"]), outlier_key(item))

    ranked = sorted(pool, key=calibrated_key)
    for order, item in enumerate(ranked[:max(0, free_slots)], start=1):
        estimate = estimate_for(estimates, item.get("setup"))
        plan.append(PlannedEntry(
            case_id=item["case_id"], setup=item.get("setup", ""),
            pick=PICK_CALIBRATED,
            reason=calibrated_reason(item, estimate, order, cutoffs),
            detail=_detail(
                item, outlier_rank=ranks.get(item["case_id"]),
                setup_fault_probability=estimate["fault_probability"],
                setup_verified=estimate["verified"],
                setup_true_fault=estimate["true_fault"],
                setup_false_alarm=estimate["false_alarm"],
                calibrated_rank=order, selection="same_setup_verified_rate",
            ),
        ))
    return plan


def materialize(plan, capacity=CAPACITY):
    """给计划条目编上清单位置（1 起），并截断到本班名额。"""
    return [entry.as_dict(position=index + 1)
            for index, entry in enumerate(plan[:max(1, int(capacity))])]
