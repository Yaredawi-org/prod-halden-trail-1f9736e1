import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class PolicyConfig(BaseModel):
    test_mode_only: bool = True
    idempotency_required: bool = True
    standard_window_days: int = 14
    window_days: int = 14
    late_window_days: int = 60
    defect_window_days: int = 365
    approval_limit_usd: float = 300.0
    hardware_approval_amount_usd: float = 300.0
    fee_usd: float = 0.0
    label_fee_usd: float = 0.0
    incomplete_deduction_pct: float = 0.0
    deduction_pct: float = 0.0
    late_credit_bonus_pct: float = 0.0
    bonus_pct: float = 0.0
    max_history_count: int = 3
    approval_channel: str = "#it-ops"
    escalation_channels: List[str] = Field(default_factory=lambda: ["#it-ops"])
    reply_signature: str = "— Automated Refund Bot"
    loan_max_duration_days: int = 14
    use_idempotency_key: bool = True
    refund_amount_limit_usd: Optional[float] = None
    refund_product_categories_excluded: List[str] = Field(default_factory=list)
    refund_time_window_days: Optional[int] = None


def parse_iso_datetime(dt_str: str) -> datetime:
    clean_str = dt_str.replace("Z", "+00:00")
    dt = datetime.fromisoformat(clean_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt
