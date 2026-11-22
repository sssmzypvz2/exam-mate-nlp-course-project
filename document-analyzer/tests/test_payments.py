"""SQLite/HTTP substitutes: no remote payment, real account or model invocation."""
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import payments_service as payments
from app import practice_service as practice
from app.db import get_db
from app.payments_api import router
from app.payments_db import PaymentNotification, PaymentRefund
from app.practice_api import CreateRequest
from app.practice_db import PracticePaper, PracticeQuote
from app.security import Principal, authorize
from tests.scope_sqlite import scope_db  # noqa: F401
from tests.test_practice_service import make_quote, prepared  # noqa: F401


@pytest.fixture
def paid_context(request, monkeypatch):
    context = request.getfixturevalue("prepared")
    db, principal, cid, *_ = context
    runtime = SimpleNamespace(environment="SANDBOX", app_id="2026000000000000", seller_id="2088000000000000")
    monkeypatch.setattr(payments, "load_runtime", lambda: runtime)
    quote = make_quote(context)
    record = db.get(PracticeQuote, UUID(quote["quote_id"]))
    record.payload = record.payload | {"payment": {"environment": runtime.environment, "app_id": runtime.app_id}}
    db.flush()
    order = payments.create_order(db, principal, record.id, "create-order-001")
    db.commit()
    return db, principal, cid, record, order, runtime


def receipt(order, runtime, **changes):
    return {"out_trade_no": order.out_trade_no, "total_amount": "0.40", "seller_id": runtime.seller_id,
            "app_id": runtime.app_id, "trade_no": "20260000000000000001", "trade_status": "TRADE_SUCCESS"} | changes


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-1", "0.001", "1e100000000", "", None, True])
def test_amount_rejects_unsafe_or_fractional_cents(value):
    assert payments.cents(value) is None


def test_unpaid_cannot_generate_and_order_price_is_server_owned(paid_context):
    db, principal, cid, quote, order, _ = paid_context
    assert order.amount_cents == quote.price_cents == 40
    with pytest.raises(HTTPException) as caught:
        practice.create_paper(db, principal, CreateRequest(course_id=cid, quote_id=quote.id, idempotency_key="bypass-001"))
    assert caught.value.status_code == 402
    assert db.scalar(select(func.count()).select_from(PracticePaper)) == 0
    assert payments.create_order(db, principal, quote.id, "create-order-001").id == order.id
    assert payments.create_order(db, principal, quote.id, "another-key-001").id == order.id


def test_payment_repeats_create_exactly_one_paper_even_after_quote_expiry(paid_context):
    db, _, _, quote, order, runtime = paid_context
    quote.expires_at = practice.now() - timedelta(seconds=1)
    payments.apply_receipt(db, order, receipt(order, runtime), runtime)
    db.commit()
    paper_id = order.paper_id
    payments.apply_receipt(db, order, receipt(order, runtime), runtime)
    db.commit()
    assert order.paper_id == paper_id and paper_id is not None
    assert db.scalar(select(func.count()).select_from(PracticePaper)) == 1
    paper = db.get(PracticePaper, paper_id)
    assert paper.billing_mode == "ALIPAY_SANDBOX" and paper.payable_cents == 40
    assert not practice.paper_view(paper)["answers_revealed"]


@pytest.mark.parametrize("change", [{"total_amount": "0.41"}, {"out_trade_no": "OTHER"},
    {"seller_id": "OTHER"}, {"app_id": "OTHER"}, {"trade_no": ""}, {"currency": "USD"}])
def test_wrong_notification_fields_never_mark_paid(paid_context, change):
    db, _, _, _, order, runtime = paid_context
    with pytest.raises(HTTPException):
        payments.apply_receipt(db, order, receipt(order, runtime, **change), runtime, notification=True)
    assert order.status == "PENDING" and order.paper_id is None


def test_signed_query_context_does_not_require_nonexistent_seller_response_field(paid_context):
    db, _, _, _, order, runtime = paid_context
    data = receipt(order, runtime)
    data.pop("seller_id")
    data.pop("app_id")
    payments.apply_receipt(db, order, data, runtime)
    assert order.status == "PAID" and order.paper_id


@pytest.mark.parametrize("extra", [{"out_biz_no": "refund-1"}, {"gmt_refund": "2026-10-17 12:00:00"}, {"refund_fee": "0.40"}])
def test_refund_events_are_not_payments(paid_context, extra):
    db, _, _, _, order, runtime = paid_context
    payments.apply_receipt(db, order, receipt(order, runtime, **extra), runtime, notification=True)
    assert order.status == "PENDING" and order.paper_id is None


def test_scope_changed_keeps_paid_fact_and_exposes_refund(paid_context):
    db, _, _, quote, order, runtime = paid_context
    quote.snapshot_hash = "changed-before-settlement"
    payments.apply_receipt(db, order, receipt(order, runtime), runtime)
    db.commit()
    assert order.status == "PAID" and order.paper_id is None
    assert order.fulfillment_error == "PRACTICE_SCOPE_CHANGED"
    assert payments.view(db, order)["can_refund"]


def test_other_user_cannot_read_or_create_for_quote(paid_context):
    db, _, _, quote, order, _ = paid_context
    other = Principal(uuid4())
    with pytest.raises(HTTPException) as caught:
        payments.owned_order(db, other, order.id)
    assert caught.value.status_code == 404
    with pytest.raises(HTTPException):
        payments.create_order(db, other, quote.id, "stolen-quote-001")


def test_callback_signature_and_deduplication(paid_context, monkeypatch):
    db, _, _, _, order, runtime = paid_context
    monkeypatch.setattr(payments, "AlipayProvider", lambda _r: SimpleNamespace(verify=lambda p: p.get("sign") == "valid-test-only"))
    data = receipt(order, runtime, notify_id="event-1", sign="invalid")
    with pytest.raises(HTTPException):
        payments.notify(db, data)
    assert order.status == "PENDING"
    data["sign"] = "valid-test-only"
    payments.notify(db, data)
    db.commit()
    payments.notify(db, data)
    db.commit()
    assert db.scalar(select(func.count()).select_from(PaymentNotification)) == 1
    assert db.scalar(select(func.count()).select_from(PracticePaper)) == 1


def test_full_refund_reservation_and_query_are_idempotent(paid_context, monkeypatch):
    db, principal, _, quote, order, runtime = paid_context
    quote.snapshot_hash = "changed"
    payments.apply_receipt(db, order, receipt(order, runtime), runtime)
    db.commit()
    order, refund = payments.prepare_refund(db, principal, order.id, "refund-order-001")
    db.commit()
    original_id = refund.id
    assert payments.prepare_refund(db, principal, order.id, "refund-order-001")[1].id == original_id
    with pytest.raises(HTTPException):
        payments.prepare_refund(db, principal, order.id, "second-refund-001")
    calls = []
    def fake_call(kind, fields):
        calls.append((kind, fields))
        if kind == "refund":
            return {"code": "10000", "fund_change": "Y"}
        return {"code": "10000", "refund_status": "REFUND_SUCCESS", "out_trade_no": order.out_trade_no,
                "out_request_no": refund.out_request_no, "refund_amount": "0.40"}
    monkeypatch.setattr(payments, "provider_for", lambda _o: SimpleNamespace(call=fake_call))
    payments.send_refund(db, principal, order.id, refund.id)
    db.commit()
    assert order.status == "REFUNDING" and order.refunded_cents == 0
    refund.created_at = practice.now() - timedelta(seconds=11)
    db.commit()
    payments.query_refund(db, principal, order.id, refund.id)
    payments.query_refund(db, principal, order.id, refund.id)
    db.commit()
    assert order.status == "REFUNDED" and order.refunded_cents == 40
    assert [kind for kind, _ in calls] == ["refund", "refund_query"]
    assert db.scalar(select(func.count()).select_from(PaymentRefund)) == 1


def test_crash_before_refund_send_can_retry_original_identity(paid_context, monkeypatch):
    db, principal, _, quote, order, runtime = paid_context
    quote.snapshot_hash = "changed"
    payments.apply_receipt(db, order, receipt(order, runtime), runtime)
    db.commit()
    _, refund = payments.prepare_refund(db, principal, order.id, "refund-crash-001")
    refund.status = "UNKNOWN"
    refund.attempted_at = practice.now() - timedelta(seconds=20)
    refund.created_at = practice.now() - timedelta(seconds=21)
    db.commit()
    calls = []
    def fake_call(kind, fields):
        calls.append((kind, fields))
        return {"code": "40004"} if kind == "refund_query" else {"code": "10000", "fund_change": "Y"}
    monkeypatch.setattr(payments, "provider_for", lambda _o: SimpleNamespace(call=fake_call))
    payments.send_refund(db, principal, order.id, refund.id)
    db.commit()
    assert [kind for kind, _ in calls] == ["refund_query", "refund"]
    assert all(fields["out_request_no"] == refund.out_request_no for _, fields in calls)
    assert calls[-1][1]["refund_amount"] == "0.40"


def test_http_rejects_client_price_and_untrusted_return_is_neutral(paid_context):
    db, principal, _, quote, order, _ = paid_context
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[authorize] = lambda: principal
    client = TestClient(app)
    assert client.post("/payments/orders", json={"quote_id": str(quote.id), "idempotency_key": "client-price-001", "amount_cents": 1}).status_code == 422
    response = client.get("/payments/return?out_trade_no=" + order.out_trade_no)
    assert response.status_code == 200 and "请从我的订单查看" in response.text
    assert str(order.id) not in response.text
    assert client.post("/payments/notify", data={"app_id": "untrusted"}).text == "fail"
    assert client.get("/payments/orders/" + str(order.id)).headers["cache-control"] == "no-store"
