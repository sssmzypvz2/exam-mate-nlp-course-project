"""Persisted payments. A signed receipt grants one frozen quotation, never a model call."""
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select

from app.db import AccountUser, Course
from app.payments_config import load_runtime
from app.payments_db import PaymentNotification, PaymentOrder, PaymentRefund
from app.payments_provider import AlipayProvider
from app.practice_db import PracticePaper, PracticeQuote
from app.practice_service import now
from app.security import Principal, require_course_access


def cents(value):
    if not isinstance(value, (str, int)) or not re.fullmatch(r"\d{1,10}(?:\.\d{1,2})?", str(value)):
        return None
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount * 100 != (amount * 100).to_integral_value():
            return None
        return int(amount * 100)
    except (InvalidOperation, TypeError, ValueError):
        return None


def amount_text(value):
    return f"{value // 100}.{value % 100:02}"


def provider_for(order):
    runtime = load_runtime()
    if (runtime.environment != order.environment or runtime.app_id != order.app_id
            or runtime.seller_id != order.seller_id):
        raise HTTPException(409, "PAYMENT_ENVIRONMENT_CHANGED")
    return AlipayProvider(runtime)


def owned_order(db, principal, order_id, write=False):
    row = db.get(PaymentOrder, order_id)
    if row is None or (row.buyer_id != principal.user_id and principal.role != "ADMIN"):
        raise HTTPException(404, "PAYMENT_ORDER_NOT_FOUND")
    if write:
        # All generation and settlement paths lock course before order.
        db.scalar(select(Course).where(Course.id == row.course_id).with_for_update())
        row = db.scalar(select(PaymentOrder).where(PaymentOrder.id == row.id).with_for_update()
                        .execution_options(populate_existing=True))
    return row


def view(db, row):
    paper = db.get(PracticePaper, row.paper_id) if row.paper_id else None
    refund = db.scalar(select(PaymentRefund).where(PaymentRefund.order_id == row.id)
                       .order_by(PaymentRefund.created_at.desc(), PaymentRefund.id.desc()).limit(1))
    refundable = row.status in ("PAID", "PARTIALLY_REFUNDED") and (
        paper is None or paper.status in ("FAILED", "CANCELLED"))
    return {"id": str(row.id), "course_id": str(row.course_id), "quote_id": str(row.quote_id),
        "out_trade_no": row.out_trade_no, "title": row.title, "amount_cents": row.amount_cents,
        "refunded_cents": row.refunded_cents, "currency": "CNY", "environment": row.environment,
        "status": row.status, "paper_id": str(row.paper_id) if row.paper_id else None,
        "paper_status": paper.status if paper else None, "error_code": row.fulfillment_error,
        "fulfillment_status": "REFUNDED" if row.status == "REFUNDED" else "QUEUED" if paper else
            "BLOCKED" if row.fulfillment_error else "PENDING",
        "can_refund": refundable, "created_at": row.created_at.isoformat(),
        "expires_at": row.expires_at.isoformat(),
        "refund": {"id": str(refund.id), "status": refund.status} if refund else None}


def create_order(db, principal, quote_id, key):
    if principal.user_id is None:
        raise HTTPException(401, "PAYMENT_ACCOUNT_REQUIRED")
    quote = db.get(PracticeQuote, quote_id)
    if quote is None or quote.creator_id != principal.user_id:
        raise HTTPException(404, "PAYMENT_QUOTE_NOT_FOUND")
    course = require_course_access(db, quote.course_id, principal, write=True)
    previous = db.scalar(select(PaymentOrder).where(PaymentOrder.buyer_id == principal.user_id,
                                                  PaymentOrder.idempotency_key == key))
    if previous:
        if previous.quote_id != quote.id:
            raise HTTPException(409, "PAYMENT_IDEMPOTENCY_CONFLICT")
        return previous
    existing = db.scalar(select(PaymentOrder).where(PaymentOrder.quote_id == quote.id))
    if existing:
        return existing
    if quote.expires_at <= now():
        raise HTTPException(409, "PRACTICE_QUOTE_EXPIRED")
    runtime = load_runtime()
    binding = quote.payload.get("payment", {})
    if binding != {"environment": runtime.environment, "app_id": runtime.app_id}:
        raise HTTPException(409, "PAYMENT_NEW_QUOTE_REQUIRED")
    from app.practice_service import configured_tier, generation_snapshot
    scope, topics, _ = generation_snapshot(db, course.id, quote.payload["include_inferred"],
        [UUID(value) for value in quote.payload.get("reference_ids", [])])
    from app.practice_context import generation_hash
    scope = generation_hash(db, course.id, quote.payload, scope, topics)
    if scope != quote.snapshot_hash or configured_tier(quote.tier["id"]) != quote.tier:
        raise HTTPException(409, "PRACTICE_SCOPE_CHANGED")
    if db.scalar(select(PracticePaper.id).where(PracticePaper.quote_id == quote.id)):
        raise HTTPException(409, "PRACTICE_QUOTE_USED")
    if db.scalar(select(PracticePaper.id).where(PracticePaper.course_id == course.id,
                                              PracticePaper.status.in_(["QUEUED", "RUNNING"]))):
        raise HTTPException(409, "PRACTICE_TASK_ACTIVE")
    if not 1 <= quote.price_cents <= 1_000_000:
        raise HTTPException(409, "PAYMENT_AMOUNT_INVALID")
    row = PaymentOrder(buyer_id=principal.user_id, course_id=course.id, quote_id=quote.id,
        idempotency_key=key, out_trade_no="CJ" + uuid4().hex, title="考前搭子 · 课程练习与模拟卷",
        environment=runtime.environment, app_id=runtime.app_id, seller_id=runtime.seller_id,
        amount_cents=quote.price_cents,
        status="PENDING", refunded_cents=0, expires_at=now() + timedelta(minutes=15))
    db.add(row)
    db.flush()
    return row


def paid_order_for_quote(db, principal, quoted):
    row = db.scalar(select(PaymentOrder).where(PaymentOrder.quote_id == quoted.id).with_for_update())
    if (row is None or row.buyer_id != principal.user_id or row.status != "PAID"
            or row.refunded_cents or row.amount_cents != quoted.price_cents
            or quoted.payload.get("payment") != {"environment": row.environment, "app_id": row.app_id}):
        raise HTTPException(402, "PAYMENT_REQUIRED")
    return row


def fulfill(db, row):
    if row.status != "PAID" or row.refunded_cents or row.paper_id:
        return
    user = db.get(AccountUser, row.buyer_id)
    if user is None or not user.active:
        row.fulfillment_error = "PAYMENT_ACCOUNT_UNAVAILABLE"
        return
    from app.practice_service import create_paper
    try:
        with db.begin_nested():
            result = create_paper(db, Principal(user.id, user.username, user.role),
                SimpleNamespace(course_id=row.course_id, quote_id=row.quote_id,
                                idempotency_key="payment:" + str(row.id)))
            row.paper_id = UUID(result["id"])
            row.fulfillment_error = None
    except HTTPException as exc:
        row.fulfillment_error = str(exc.detail)[:80]


def validate_receipt(row, data, runtime, *, notification=False):
    if (row.environment != runtime.environment or row.app_id != runtime.app_id
            or data.get("out_trade_no") != row.out_trade_no
            or cents(data.get("total_amount")) != row.amount_cents
            or (data.get("app_id") if notification else runtime.app_id) != runtime.app_id
            or row.seller_id != runtime.seller_id
            or (notification and data.get("seller_id") != runtime.seller_id)
            or (not notification and data.get("seller_id") not in (None, runtime.seller_id))
            or (data.get("currency") not in (None, "CNY"))):
        raise HTTPException(409, "PAYMENT_RECEIPT_MISMATCH")
    trade = data.get("trade_no")
    if not isinstance(trade, str) or not trade or (row.trade_no and row.trade_no != trade):
        raise HTTPException(409, "PAYMENT_RECEIPT_MISMATCH")


def apply_receipt(db, row, data, runtime, *, notification=False):
    validate_receipt(row, data, runtime, notification=notification)
    state = data.get("trade_status")
    refund_event = any(data.get(key) for key in ("out_biz_no", "gmt_refund", "refund_fee"))
    if state in ("TRADE_SUCCESS", "TRADE_FINISHED") and not refund_event:
        row.trade_no = data["trade_no"]
        if row.status in ("PENDING", "CLOSED"):
            row.status, row.paid_at = "PAID", now()
        fulfill(db, row)
    elif state == "TRADE_CLOSED" and row.status == "PENDING":
        row.status = "CLOSED"


def sync_order(db, principal, order_id, *, force=False):
    row = owned_order(db, principal, order_id, write=True)
    if row.last_query_at and now() - row.last_query_at < timedelta(seconds=3) and not force:
        fulfill(db, row)
        return row
    if row.status == "REFUNDING":
        refund = db.scalar(select(PaymentRefund).where(PaymentRefund.order_id == row.id,
            PaymentRefund.status.in_(["PENDING", "UNKNOWN"])).limit(1))
        if refund:
            query_refund(db, principal, row.id, refund.id)
        row.last_query_at = now()
        return row
    provider = provider_for(row)
    result = provider.call("query", {"out_trade_no": row.out_trade_no})
    row.last_query_at = now()
    if result.get("code") == "10000":
        apply_receipt(db, row, result, provider.runtime)
    elif result.get("sub_code") != "ACQ.TRADE_NOT_EXIST":
        raise HTTPException(502, "PAYMENT_QUERY_UNAVAILABLE")
    return row


def checkout(db, principal, order_id):
    row = owned_order(db, principal, order_id)
    if row.status != "PENDING" or row.expires_at <= now():
        raise HTTPException(409, "PAYMENT_ORDER_NOT_PAYABLE")
    # The SDK signs one server-priced order and returns an HTML POST form.
    return provider_for(row).page(row)


def notify(db, params):
    runtime = load_runtime()
    provider = AlipayProvider(runtime)
    if not provider.verify(params):
        raise HTTPException(400, "PAYMENT_INVALID_SIGNATURE")
    row = db.scalar(select(PaymentOrder).where(PaymentOrder.out_trade_no == params.get("out_trade_no")))
    if row is None:
        raise HTTPException(404, "PAYMENT_ORDER_NOT_FOUND")
    row = owned_order(db, Principal(row.buyer_id), row.id, write=True)
    validate_receipt(row, params, runtime, notification=True)
    event_id = params.get("notify_id", "")
    if not event_id or len(event_id) > 128:
        raise HTTPException(400, "PAYMENT_NOTIFICATION_INVALID")
    existing = db.scalar(select(PaymentNotification).where(PaymentNotification.app_id == runtime.app_id,
                                                         PaymentNotification.notify_id == event_id))
    if existing:
        if existing.order_id != row.id:
            raise HTTPException(409, "PAYMENT_NOTIFICATION_INVALID")
        return
    apply_receipt(db, row, params, runtime, notification=True)
    db.add(PaymentNotification(order_id=row.id, app_id=runtime.app_id,
        notify_id=event_id, trade_status=params.get("trade_status", "UNKNOWN")[:32]))
    db.flush()


def close_order(db, principal, order_id):
    row = sync_order(db, principal, order_id, force=True)
    if row.status == "CLOSED":
        return row
    if row.status != "PENDING":
        raise HTTPException(409, "PAYMENT_ORDER_ALREADY_PAID")
    result = provider_for(row).call("close", {"out_trade_no": row.out_trade_no})
    if result.get("code") != "10000" and result.get("sub_code") != "ACQ.TRADE_NOT_EXIST":
        raise HTTPException(502, "PAYMENT_CLOSE_UNCERTAIN")
    row.status = "CLOSED"
    return row


def prepare_refund(db, principal, order_id, key):
    row = owned_order(db, principal, order_id, write=True)
    old = db.scalar(select(PaymentRefund).where(PaymentRefund.order_id == row.id,
                                              PaymentRefund.idempotency_key == key))
    if old:
        return row, old
    if not view(db, row)["can_refund"]:
        raise HTTPException(409, "PAYMENT_REFUND_NOT_AVAILABLE")
    reserved = db.scalar(select(func.coalesce(func.sum(PaymentRefund.amount_cents), 0)).where(
        PaymentRefund.order_id == row.id, PaymentRefund.status.in_(["PENDING", "UNKNOWN", "SUCCEEDED"])))
    remaining = row.amount_cents - int(reserved)
    if remaining <= 0:
        raise HTTPException(409, "PAYMENT_REFUND_IN_PROGRESS")
    refund = PaymentRefund(order_id=row.id, idempotency_key=key,
        out_request_no="CJR" + uuid4().hex, amount_cents=remaining, status="PENDING")
    db.add(refund)
    row.status = "REFUNDING"
    from app.accounts import audit
    audit(db, principal.user_id, row.buyer_id, "PAYMENT_REFUND_REQUESTED", {"order_id": str(row.id)})
    db.flush()
    return row, refund


def _settle_refund(db, order, refund, result):
    if result.get("refund_status") != "REFUND_SUCCESS":
        return False
    if (result.get("out_request_no") != refund.out_request_no
            or result.get("out_trade_no") != order.out_trade_no
            or cents(result.get("refund_amount")) != refund.amount_cents):
        raise HTTPException(409, "PAYMENT_RECEIPT_MISMATCH")
    if refund.status != "SUCCEEDED":
        refund.status = "SUCCEEDED"
        order.refunded_cents += refund.amount_cents
        order.status = "REFUNDED" if order.refunded_cents == order.amount_cents else "PARTIALLY_REFUNDED"
    return True


def query_refund(db, principal, order_id, refund_id):
    order = owned_order(db, principal, order_id, write=True)
    refund = db.get(PaymentRefund, refund_id)
    if refund is None or refund.order_id != order.id:
        raise HTTPException(404, "PAYMENT_REFUND_NOT_FOUND")
    if refund.status == "SUCCEEDED" or now() - refund.created_at < timedelta(seconds=10):
        return order, refund
    if refund.queried_at and now() - refund.queried_at < timedelta(seconds=3):
        return order, refund
    result = provider_for(order).call("refund_query", {"out_trade_no": order.out_trade_no,
                                                     "out_request_no": refund.out_request_no})
    refund.queried_at = now()
    if result.get("code") == "10000":
        _settle_refund(db, order, refund, result)
    return order, refund


def send_refund(db, principal, order_id, refund_id):
    order = owned_order(db, principal, order_id, write=True)
    refund = db.get(PaymentRefund, refund_id)
    if refund is None or refund.order_id != order.id:
        raise HTTPException(404, "PAYMENT_REFUND_NOT_FOUND")
    if refund.status == "SUCCEEDED":
        return order, refund
    provider = provider_for(order)
    # Persist the request identity before any network call. Timeouts retain the reservation.
    if refund.attempted_at:
        if now() - refund.attempted_at < timedelta(seconds=10):
            return order, refund
        try:
            order, refund = query_refund(db, principal, order_id, refund_id)
        except HTTPException:
            return order, refund
        if refund.status == "SUCCEEDED":
            return order, refund
        # A crash before send is indistinguishable from a lost response. Retrying the
        # exact persisted request after querying is safe under Alipay's request identity.
    refund.status = "UNKNOWN"
    refund.attempted_at = now()
    db.commit()
    order = owned_order(db, principal, order_id, write=True)
    refund = db.get(PaymentRefund, refund_id)
    try:
        result = provider.call("refund", {"out_trade_no": order.out_trade_no,
            "refund_amount": amount_text(refund.amount_cents), "out_request_no": refund.out_request_no,
            "refund_reason": "课程生成未交付，原路退款"})
    except HTTPException:
        return order, refund
    if result.get("code") == "10000" and result.get("fund_change") == "Y":
        # Even successful submissions are finalized through the explicit refund-query contract.
        refund.status = "PENDING"
    return order, refund
