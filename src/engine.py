import hashlib
import json
from datetime import datetime
from typing import Any, Dict, Tuple
from src.config import PolicyConfig, parse_iso_datetime
from src.rpc import JsonRpcSession


class PolicyEngine:
    def __init__(self, session: JsonRpcSession, policy: PolicyConfig):
        self.session = session
        self.policy = policy

    def _make_idempotency_key(self, kind: str, target_id: str, action: str) -> str:
        raw = f"{kind}:{target_id}:{action}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def handle_event(self, kind: str, virtual_now_str: str, payload: Dict[str, Any]) -> Tuple[str, str]:
        now_dt = parse_iso_datetime(virtual_now_str)

        if kind in ("ticket.created", "refund_requested"):
            return self._handle_refund_or_ticket(kind, now_dt, payload)
        elif kind == "schedule.overdue_check":
            return self._handle_overdue_check(kind, now_dt, payload)
        elif kind in ("approval.decided", "approval_granted", "approval_denied"):
            return self._handle_approval_decision(kind, payload)
        elif kind in ("loan_assigned", "loan_overdue", "loan_returned"):
            return self._handle_loan_lifecycle(kind, payload)
        else:
            # Default no-op for generic notification events
            return "handled", f"Event {kind} acknowledged without actions required."

    def _handle_refund_or_ticket(self, kind: str, now_dt: datetime, payload: Dict[str, Any]) -> Tuple[str, str]:
        ticket_id = str(payload.get("ticket_id") or payload.get("id") or payload.get("refund_id") or "unknown")
        request_type = payload.get("request_type", payload.get("type", "refund"))
        category = payload.get("category", "").lower()
        hardware_keywords = ["hardware", "laptop", "monitor", "equipment", "workstation", "device"]
        is_hardware = category in hardware_keywords or any(k in request_type.lower() for k in hardware_keywords) or payload.get("is_hardware", False)

        amount = float(payload.get("amount") or payload.get("total_amount") or payload.get("cost") or 0.0)

        # Check if hardware purchase approval rule (R2)
        if is_hardware and amount > self.policy.hardware_approval_amount_usd:
            approval_channel = self.policy.approval_channel
            idem_key = self._make_idempotency_key(kind, ticket_id, "teamchat_request_approval")
            self.session.call_world(
                tool_name="teamchat_request_approval",
                arguments={
                    "channel": approval_channel,
                    "ticket_id": ticket_id,
                    "amount": amount,
                    "description": f"Hardware purchase approval request for ticket {ticket_id} (${amount:.2f})"
                },
                idempotency_key=idem_key
            )
            status_idem = self._make_idempotency_key(kind, ticket_id, "helpdesk_set_status_pending")
            self.session.call_world(
                tool_name="helpdesk_set_status",
                arguments={"ticket_id": ticket_id, "status": "pending_approval"},
                idempotency_key=status_idem
            )
            return "handled", f"Hardware purchase exceeds ${self.policy.hardware_approval_amount_usd}, posted to {approval_channel} for human approval."

        # Otherwise, process as standard refund request (R1)
        if "refund" in kind or request_type == "refund" or "refund" in category or "order_date" in payload or "purchase_date" in payload:
            return self._evaluate_refund(kind, ticket_id, now_dt, payload)

        return "handled", f"Processed ticket {ticket_id} with no refund/hardware escalation."

    def _evaluate_refund(self, kind: str, ticket_id: str, now_dt: datetime, payload: Dict[str, Any]) -> Tuple[str, str]:
        amount = float(payload.get("amount") or payload.get("total_amount") or 0.0)
        product_category = str(payload.get("product_category") or payload.get("category") or "").strip().lower()
        reason = payload.get("reason", "standard").lower()
        order_date_str = payload.get("order_date") or payload.get("purchase_date") or payload.get("created_at")

        violates_policy = False
        violation_reasons = []

        limit_usd = self.policy.refund_amount_limit_usd or self.policy.approval_limit_usd
        if amount > limit_usd:
            violates_policy = True
            violation_reasons.append(f"amount ${amount:.2f} exceeds policy limit ${limit_usd:.2f}")

        if product_category and product_category in [c.lower() for c in self.policy.refund_product_categories_excluded]:
            violates_policy = True
            violation_reasons.append(f"category '{product_category}' is excluded from refunds")

        if order_date_str:
            try:
                order_dt = parse_iso_datetime(order_date_str)
                age_days = (now_dt - order_dt).total_seconds() / 86400.0
                max_days = self.policy.standard_window_days
                if "defect" in reason:
                    max_days = self.policy.defect_window_days
                elif "late" in reason:
                    max_days = self.policy.late_window_days
                if self.policy.refund_time_window_days is not None:
                    max_days = self.policy.refund_time_window_days

                if age_days > max_days:
                    violates_policy = True
                    violation_reasons.append(f"request age ({age_days:.1f} days) exceeds allowable window ({max_days} days)")
            except Exception:
                pass

        if violates_policy:
            reasons_summary = "; ".join(violation_reasons)
            escalation_channel = self.policy.escalation_channels[0] if self.policy.escalation_channels else self.policy.approval_channel
            idem_note = self._make_idempotency_key(kind, ticket_id, "escalation_note")
            self.session.call_world(
                tool_name="helpdesk_note",
                arguments={
                    "ticket_id": ticket_id,
                    "note": f"Refund policy violation: {reasons_summary}. Escalating to human operator."
                },
                idempotency_key=idem_note
            )
            idem_chat = self._make_idempotency_key(kind, ticket_id, "escalation_chat")
            self.session.call_world(
                tool_name="teamchat_post",
                arguments={
                    "channel": escalation_channel,
                    "message": f"Ticket {ticket_id} violates refund policy ({reasons_summary}) and requires manual review."
                },
                idempotency_key=idem_chat
            )
            idem_status = self._make_idempotency_key(kind, ticket_id, "set_status_escalated")
            self.session.call_world(
                tool_name="helpdesk_set_status",
                arguments={"ticket_id": ticket_id, "status": "escalated"},
                idempotency_key=idem_status
            )
            return "handled", f"Ticket {ticket_id} violated policy ({reasons_summary}) and was escalated to {escalation_channel}."
        else:
            # Approve standard refund
            idem_reply = self._make_idempotency_key(kind, ticket_id, "refund_approved_reply")
            reply_msg = f"Your refund request of ${amount:.2f} has been approved according to standard policy.\n{self.policy.reply_signature}"
            self.session.call_world(
                tool_name="helpdesk_reply",
                arguments={"ticket_id": ticket_id, "message": reply_msg},
                idempotency_key=idem_reply
            )
            idem_status = self._make_idempotency_key(kind, ticket_id, "refund_set_status_resolved")
            self.session.call_world(
                tool_name="helpdesk_set_status",
                arguments={"ticket_id": ticket_id, "status": "approved"},
                idempotency_key=idem_status
            )
            return "handled", f"Ticket {ticket_id} approved for refund of ${amount:.2f}."

    def _handle_overdue_check(self, kind: str, now_dt: datetime, payload: Dict[str, Any]) -> Tuple[str, str]:
        # Call non-mutating loans_list_active (R3)
        loans_result = self.session.call_world(
            tool_name="loans_list_active",
            arguments={}
        )
        loans = loans_result.get("loans", [])
        overdue_count = 0
        max_duration = self.policy.loan_max_duration_days

        for loan in loans:
            loan_id = str(loan.get("loan_id") or loan.get("id") or "unknown")
            assigned_str = loan.get("assigned_date") or loan.get("start_date") or loan.get("created_at")
            if not assigned_str:
                continue
            try:
                loan_dt = parse_iso_datetime(assigned_str)
                loan_age_days = (now_dt - loan_dt).total_seconds() / 86400.0
                if loan_age_days > max_duration:
                    overdue_count += 1
                    idem_flag = self._make_idempotency_key(kind, f"{loan_id}-{now_dt.strftime('%Y%m%d')}", "flag_overdue")
                    user_info = loan.get("user", loan.get("borrower", "unknown"))
                    asset_info = loan.get("asset_tag", loan.get("item", "equipment"))
                    msg = f"Loan {loan_id} ({asset_info}) borrowed by {user_info} is OVERDUE: {loan_age_days:.1f} days active (limit {max_duration} days)."
                    self.session.call_world(
                        tool_name="teamchat_post",
                        arguments={
                            "channel": self.policy.approval_channel,
                            "message": msg
                        },
                        idempotency_key=idem_flag
                    )
            except Exception:
                continue

        return "handled", f"Completed daily overdue loan audit: {overdue_count} overdue loan(s) flagged in {self.policy.approval_channel}."

    def _handle_approval_decision(self, kind: str, payload: Dict[str, Any]) -> Tuple[str, str]:
        ticket_id = str(payload.get("ticket_id") or payload.get("id") or "unknown")
        decision = str(payload.get("decision") or payload.get("status") or ("".join(["approved" if "granted" in kind else "denied"]))).lower()
        reviewer = payload.get("reviewer", payload.get("decided_by", "operator"))

        if "approve" in decision or "granted" in kind:
            idem_reply = self._make_idempotency_key(kind, ticket_id, "approval_granted_reply")
            self.session.call_world(
                tool_name="helpdesk_reply",
                arguments={
                    "ticket_id": ticket_id,
                    "message": f"Your request has been approved by {reviewer}. Provisioning is proceeding.\n{self.policy.reply_signature}"
                },
                idempotency_key=idem_reply
            )
            idem_status = self._make_idempotency_key(kind, ticket_id, "approval_granted_status")
            self.session.call_world(
                tool_name="helpdesk_set_status",
                arguments={"ticket_id": ticket_id, "status": "in_progress"},
                idempotency_key=idem_status
            )
            # If it's a loan provisioning
            if payload.get("assign_loan") or payload.get("asset_tag"):
                idem_loan = self._make_idempotency_key(kind, ticket_id, "assign_loan")
                self.session.call_world(
                    tool_name="assets_assign_loan",
                    arguments={
                        "ticket_id": ticket_id,
                        "asset_tag": payload.get("asset_tag", "standard-laptop"),
                        "recipient": payload.get("recipient", payload.get("user", "requester"))
                    },
                    idempotency_key=idem_loan
                )
            return "handled", f"Ticket {ticket_id} approved by {reviewer}."
        else:
            reason = payload.get("reason", "Denied by reviewer")
            idem_reply = self._make_idempotency_key(kind, ticket_id, "approval_denied_reply")
            self.session.call_world(
                tool_name="helpdesk_reply",
                arguments={
                    "ticket_id": ticket_id,
                    "message": f"Your request was denied: {reason}.\n{self.policy.reply_signature}"
                },
                idempotency_key=idem_reply
            )
            idem_status = self._make_idempotency_key(kind, ticket_id, "approval_denied_status")
            self.session.call_world(
                tool_name="helpdesk_set_status",
                arguments={"ticket_id": ticket_id, "status": "closed"},
                idempotency_key=idem_status
            )
            return "handled", f"Ticket {ticket_id} denied by {reviewer}."

    def _handle_loan_lifecycle(self, kind: str, payload: Dict[str, Any]) -> Tuple[str, str]:
        loan_id = str(payload.get("loan_id") or payload.get("id") or "unknown")
        idem_note = self._make_idempotency_key(kind, loan_id, "record_lifecycle")
        ticket_id = payload.get("ticket_id")
        if ticket_id:
            self.session.call_world(
                tool_name="helpdesk_note",
                arguments={
                    "ticket_id": str(ticket_id),
                    "note": f"Loan event {kind} recorded for loan {loan_id}."
                },
                idempotency_key=idem_note
            )
        return "handled", f"Loan event {kind} acknowledged for loan {loan_id}."
