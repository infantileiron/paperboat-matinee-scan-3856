from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=150)
    password: str = Field(min_length=1, max_length=128)


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    options: dict[str, JsonValue] = Field(default_factory=dict, max_length=20)


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["approved", "returned"]
    note: str = Field(min_length=3, max_length=500)


class ChecklistCreate(BaseModel):
    """创建/获取某班次的抽查清单。run_id 也可由 /api/plans/{run_id}/checklist 路径提供。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    run_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    shift: str = Field(default="matinee", min_length=1, max_length=64)
    capacity: int = Field(default=4, ge=1, le=12)

    @model_validator(mode="before")
    @classmethod
    def _accept_aliases(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            if not data.get("shift"):
                data.setdefault("shift", data.get("shift_id") or data.get("shift_name") or data.get("banci"))
            if not data.get("capacity"):
                data.setdefault("capacity", data.get("capacity") or data.get("quota") or data.get("size"))
            data = {key: value for key, value in data.items() if value is not None}
        return data


class ClaimInput(BaseModel):
    """领单请求。case_id 省略时由系统按清单优先级分配下一个未领窗口。

    幂等键可放在请求体 ``idempotency_key``，也可放在 ``Idempotency-Key``
    请求头；重试同键返回原领单，不重复扣名额。
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    case_id: str | None = Field(default=None, min_length=1, max_length=150)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="before")
    @classmethod
    def _accept_aliases(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            if not data.get("case_id"):
                data.setdefault("case_id", data.get("window_id") or data.get("window")
                                or data.get("window_case"))
            if not data.get("idempotency_key"):
                data.setdefault("idempotency_key", data.get("request_id")
                                or data.get("claim_key") or data.get("idempotency"))
            data = {key: value for key, value in data.items() if value is not None}
        return data


class ReportInput(BaseModel):
    """核验回报：outcome 接受 true_fault/false_alarm 及中文「真故障/误报」等别名。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    case_id: str = Field(min_length=1, max_length=150)
    outcome: str = Field(min_length=1, max_length=40)
    note: str | None = Field(default=None, max_length=500)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="before")
    @classmethod
    def _accept_aliases(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            if not data.get("case_id"):
                data.setdefault("case_id", data.get("window_id") or data.get("window"))
            if not data.get("outcome"):
                data.setdefault("outcome", data.get("result") or data.get("verdict") or data.get("status"))
            if not data.get("idempotency_key"):
                data.setdefault("idempotency_key", data.get("request_id") or data.get("report_key"))
            data = {key: value for key, value in data.items() if value is not None}
        return data

