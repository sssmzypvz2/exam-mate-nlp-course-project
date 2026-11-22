"""Payment locks and fulfillment on isolated PostgreSQL; providers are synthetic only."""
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import sessionmaker

from app import payments_config, payments_service, practice_service
from app.db import AccountAudit, AccountUser, Base, Course, ScopeTopic
from app.payments_db import PaymentNotification, PaymentOrder, PaymentRefund
from app.practice_api import CreateRequest, QuoteRequest
from app.practice_db import PracticePaper, PracticeQuote
from app.security import Principal
from tests.postgres_helpers import cleanup_courses
from tests.test_practice_postgres import prepare_course

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL"
)


@pytest.fixture
def payment_pg(monkeypatch):
    """Use the same explicitly supplied disposable PG mechanism as practice tests."""
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    course_ids, user_ids = [], []
    runtime = SimpleNamespace(
        environment="SANDBOX", app_id="2099000000000001", seller_id="2088000000000001"
    )
    tier = {
        "id": "basic", "model": "synthetic-payment-test-model", "available": True,
        "price_per_question_fen": 20, "max_questions": 20, "policy_version": 4,
        "max_repair_rounds": 2, "task_timeout_seconds": 600,
    }
    monkeypatch.setattr(payments_config, "billing_mode", lambda: "ALIPAY_SANDBOX")
    monkeypatch.setattr(payments_config, "load_runtime", lambda: runtime)
    monkeypatch.setattr(payments_service, "load_runtime", lambda: runtime)
    monkeypatch.setattr(practice_service, "configured_tier", lambda _tier: dict(tier))
    monkeypatch.setattr(practice_service, "SessionLocal", sessions)
    calls, results = [], {}
    call_lock = threading.Lock()

    class SyntheticProvider:
        def __init__(self, cfg):
            self.runtime = cfg

        def verify(self, params):
            return params.get("sign") == "synthetic-test-signature"

        def call(self, kind, fields):
            with call_lock:
                calls.append((kind, dict(fields)))
                response = results.get((kind, fields.get("out_trade_no")))
            if response is None:
                raise AssertionError(f"Unexpected synthetic provider operation: {kind}")
            return dict(response)

        def page(self, _order):
            raise AssertionError("These PG tests never open a real checkout")

    monkeypatch.setattr(payments_service, "AlipayProvider", SyntheticProvider)
    try:
        yield SimpleNamespace(
            sessions=sessions, course_ids=course_ids, user_ids=user_ids,
            runtime=runtime, calls=calls, results=results,
        )
    finally:
        with engine.begin() as connection:
            orders = select(PaymentOrder.id).where(PaymentOrder.course_id.in_(course_ids))
            connection.execute(delete(PaymentNotification).where(
                PaymentNotification.order_id.in_(orders)))
            connection.execute(delete(PaymentRefund).where(PaymentRefund.order_id.in_(orders)))
            connection.execute(delete(PaymentOrder).where(PaymentOrder.course_id.in_(course_ids)))
            connection.execute(delete(AccountAudit).where(
                (AccountAudit.actor_id.in_(user_ids)) | (AccountAudit.target_id.in_(user_ids))))
            cleanup_courses(connection, course_ids)
            connection.execute(delete(AccountUser).where(AccountUser.id.in_(user_ids)))
        engine.dispose()


def order_for_course(pg):
    course_id, _baseline = prepare_course(pg.sessions, pg.course_ids)
    with pg.sessions.begin() as db:
        buyer = AccountUser(
            username="payment-pg-" + uuid4().hex[:20], display_name="Synthetic buyer",
            password_hash="synthetic-test-only", role="USER", active=True,
        )
        db.add(buyer)
        db.flush()
        pg.user_ids.append(buyer.id)
        db.get(Course, course_id).owner_id = buyer.id
        principal = Principal(buyer.id, buyer.username, buyer.role)
        quote = practice_service.quote(db, principal, QuoteRequest(
            course_id=course_id, tier_id="basic", mode="MOCK", question_count=1,
            question_types=["SINGLE_CHOICE"], difficulty="STANDARD",
        ))
        order = payments_service.create_order(db, principal, UUID(quote["quote_id"]), uuid4().hex)
        identifiers = SimpleNamespace(
            order_id=order.id, quote_id=order.quote_id, course_id=course_id,
            principal=principal, amount=order.amount_cents, out_trade_no=order.out_trade_no,
        )
    return identifiers


def receipt_for(pg, item, *, notify_id=None):
    return {
        "out_trade_no": item.out_trade_no, "trade_no": "synthetic-trade-" + str(item.order_id),
        "trade_status": "TRADE_SUCCESS", "total_amount": payments_service.amount_text(item.amount),
        "app_id": pg.runtime.app_id, "seller_id": pg.runtime.seller_id, "currency": "CNY",
        "notify_id": notify_id or "synthetic-notify-" + uuid4().hex,
        "sign": "synthetic-test-signature", "sign_type": "RSA2",
    }


def run_together(*operations):
    """Start independent database transactions before either attempts its row lock."""
    barrier = threading.Barrier(len(operations))

    def invoke(operation):
        barrier.wait(timeout=10)
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        futures = [pool.submit(invoke, operation) for operation in operations]
        return [future.result(timeout=30) for future in futures]


@pytest.mark.parametrize("same_event", [True, False])
def test_pg_concurrent_payment_notifications_create_only_one_paper(payment_pg, same_event):
    pg = payment_pg
    item = order_for_course(pg)
    receipt = receipt_for(pg, item)

    def notify_one(event_id):
        with pg.sessions.begin() as db:
            payments_service.notify(db, dict(receipt, notify_id=event_id))

    event_a = receipt["notify_id"]
    event_b = event_a if same_event else "synthetic-notify-" + uuid4().hex
    run_together(lambda: notify_one(event_a), lambda: notify_one(event_b))
    with pg.sessions() as db:
        order = db.get(PaymentOrder, item.order_id)
        assert order.status == "PAID" and order.paper_id and not order.fulfillment_error
        papers = db.scalars(select(PracticePaper).where(PracticePaper.quote_id == item.quote_id)).all()
        assert len(papers) == 1 and papers[0].id == order.paper_id
        assert papers[0].status == "QUEUED" and papers[0].paid_stages == []
        assert papers[0].payable_cents == item.amount
        assert papers[0].billing_mode == "ALIPAY_SANDBOX"
        assert db.scalar(select(func.count()).select_from(PaymentNotification).where(
            PaymentNotification.order_id == item.order_id)) == (1 if same_event else 2)
    assert not pg.calls  # Payment settlement queues work; it must not invoke the model/provider.


def test_pg_query_racing_notification_creates_one_paper(payment_pg):
    pg = payment_pg
    item = order_for_course(pg)
    receipt = receipt_for(pg, item)
    pg.results[("query", item.out_trade_no)] = dict(receipt, code="10000")

    def notify():
        with pg.sessions.begin() as db:
            payments_service.notify(db, receipt)

    def query():
        with pg.sessions.begin() as db:
            payments_service.sync_order(db, item.principal, item.order_id, force=True)

    run_together(notify, query)
    with pg.sessions() as db:
        order = db.get(PaymentOrder, item.order_id)
        assert order.status == "PAID" and order.paper_id
        assert db.scalar(select(func.count()).select_from(PracticePaper).where(
            PracticePaper.quote_id == item.quote_id)) == 1
    assert [kind for kind, _fields in pg.calls] == ["query"]


def test_pg_unpaid_order_cannot_bypass_payment_through_create_paper(payment_pg):
    pg = payment_pg
    item = order_for_course(pg)
    with pytest.raises(HTTPException) as error, pg.sessions.begin() as db:
        practice_service.create_paper(db, item.principal, CreateRequest(
            course_id=item.course_id, quote_id=item.quote_id, idempotency_key="unpaid-bypass-test"))
    assert error.value.status_code == 402
    with pg.sessions() as db:
        assert not db.scalar(select(PracticePaper.id).where(PracticePaper.quote_id == item.quote_id))
        assert db.get(PaymentOrder, item.order_id).status == "PENDING"


def test_pg_changed_scope_preserves_receipt_and_allows_full_refund(payment_pg):
    pg = payment_pg
    item = order_for_course(pg)
    with pg.sessions.begin() as db:
        topic = db.scalar(select(ScopeTopic).where(
            ScopeTopic.course_id == item.course_id, ScopeTopic.status == "CONFIRMED"))
        topic.revision += 1
    with pg.sessions.begin() as db:
        payments_service.notify(db, receipt_for(pg, item))
    with pg.sessions.begin() as db:
        order = db.get(PaymentOrder, item.order_id)
        assert order.status == "PAID" and order.trade_no and order.paid_at
        assert order.paper_id is None and order.fulfillment_error == "PRACTICE_SCOPE_CHANGED"
        assert payments_service.view(db, order)["can_refund"] is True
        order, refund = payments_service.prepare_refund(
            db, item.principal, item.order_id, "scope-changed-refund")
        assert order.status == "REFUNDING" and refund.amount_cents == item.amount
    assert not pg.calls


def test_pg_receipt_after_quote_expiration_fulfills_frozen_purchase(payment_pg):
    pg = payment_pg
    item = order_for_course(pg)
    with pg.sessions.begin() as db:
        db.get(PracticeQuote, item.quote_id).expires_at = practice_service.now() - timedelta(seconds=1)
    with pg.sessions.begin() as db:
        payments_service.notify(db, receipt_for(pg, item))
    with pg.sessions() as db:
        order = db.get(PaymentOrder, item.order_id)
        assert order.status == "PAID" and order.paper_id and not order.fulfillment_error


def refundable_order(pg):
    item = order_for_course(pg)
    with pg.sessions.begin() as db:
        order = db.get(PaymentOrder, item.order_id)
        order.status, order.paid_at = "PAID", practice_service.now()
        order.trade_no = "synthetic-paid-" + str(order.id)
        order.fulfillment_error = "PRACTICE_SCOPE_CHANGED"
    return item


def test_pg_concurrent_same_refund_key_reserves_funds_only_once(payment_pg):
    pg = payment_pg
    item = refundable_order(pg)

    def reserve():
        with pg.sessions.begin() as db:
            _order, refund = payments_service.prepare_refund(
                db, item.principal, item.order_id, "one-refund-reservation")
            return refund.id

    first, second = run_together(reserve, reserve)
    assert first == second
    with pg.sessions() as db:
        assert db.scalar(select(func.count()).select_from(PaymentRefund).where(
            PaymentRefund.order_id == item.order_id)) == 1
        assert db.scalar(select(func.sum(PaymentRefund.amount_cents)).where(
            PaymentRefund.order_id == item.order_id)) == item.amount
    with pytest.raises(HTTPException) as error, pg.sessions.begin() as db:
        payments_service.prepare_refund(db, item.principal, item.order_id, "different-refund-key")
    assert error.value.status_code == 409


def test_pg_concurrent_refund_success_is_counted_once(payment_pg):
    pg = payment_pg
    item = refundable_order(pg)
    with pg.sessions.begin() as db:
        _order, refund = payments_service.prepare_refund(
            db, item.principal, item.order_id, "settlement-count-once")
        refund_id, request_no = refund.id, refund.out_request_no
    result = {
        "refund_status": "REFUND_SUCCESS", "out_trade_no": item.out_trade_no,
        "out_request_no": request_no, "refund_amount": payments_service.amount_text(item.amount),
    }

    def settle():
        with pg.sessions.begin() as db:
            order = payments_service.owned_order(db, item.principal, item.order_id, write=True)
            refund = db.get(PaymentRefund, refund_id)
            assert payments_service._settle_refund(db, order, refund, result)

    run_together(settle, settle)
    with pg.sessions() as db:
        order = db.get(PaymentOrder, item.order_id)
        assert order.refunded_cents == item.amount and order.status == "REFUNDED"
        assert db.get(PaymentRefund, refund_id).status == "SUCCEEDED"


def test_pg_unknown_refund_retains_reservation_without_claiming_success(payment_pg):
    pg = payment_pg
    item = refundable_order(pg)
    with pg.sessions.begin() as db:
        _order, refund = payments_service.prepare_refund(
            db, item.principal, item.order_id, "uncertain-refund")
        refund_id = refund.id
        refund.status = "UNKNOWN"
        refund.created_at = practice_service.now() - timedelta(minutes=1)
    pg.results[("refund_query", item.out_trade_no)] = {
        "code": "10000", "out_trade_no": item.out_trade_no, "refund_status": "REFUND_PROCESSING",
    }
    with pg.sessions.begin() as db:
        order, refund = payments_service.query_refund(db, item.principal, item.order_id, refund_id)
        assert order.status == "REFUNDING" and order.refunded_cents == 0
        assert refund.status == "UNKNOWN"
    with pytest.raises(HTTPException), pg.sessions.begin() as db:
        payments_service.prepare_refund(db, item.principal, item.order_id, "cannot-over-reserve")
    assert [kind for kind, _fields in pg.calls] == ["refund_query"]


@pytest.mark.parametrize("field,value", [
    ("total_amount", "999.99"), ("app_id", "2099000000000002"),
    ("seller_id", "2088000000000002"), ("sign", "invalid-synthetic-signature"),
])
def test_pg_invalid_notification_never_settles_or_queues(payment_pg, field, value):
    pg = payment_pg
    item = order_for_course(pg)
    receipt = dict(receipt_for(pg, item), **{field: value})
    with pytest.raises(HTTPException), pg.sessions.begin() as db:
        payments_service.notify(db, receipt)
    with pg.sessions() as db:
        order = db.get(PaymentOrder, item.order_id)
        assert order.status == "PENDING" and not order.trade_no and not order.paper_id
        assert not db.scalar(select(PracticePaper.id).where(PracticePaper.quote_id == item.quote_id))
        assert not db.scalar(select(PaymentNotification.id).where(
            PaymentNotification.order_id == item.order_id))


def test_pg_wrong_refund_amount_does_not_change_money_state(payment_pg):
    pg = payment_pg
    item = refundable_order(pg)
    with pg.sessions.begin() as db:
        _order, refund = payments_service.prepare_refund(
            db, item.principal, item.order_id, "refund-amount-validation")
        refund_id, request_no = refund.id, refund.out_request_no
    with pytest.raises(HTTPException), pg.sessions.begin() as db:
        order = payments_service.owned_order(db, item.principal, item.order_id, write=True)
        refund = db.get(PaymentRefund, refund_id)
        payments_service._settle_refund(db, order, refund, {
            "refund_status": "REFUND_SUCCESS", "out_trade_no": item.out_trade_no,
            "out_request_no": request_no,
            "refund_amount": payments_service.amount_text(item.amount + 1),
        })
    with pg.sessions() as db:
        order = db.get(PaymentOrder, item.order_id)
        assert order.refunded_cents == 0 and order.status == "REFUNDING"
        assert db.get(PaymentRefund, refund_id).status == "PENDING"
