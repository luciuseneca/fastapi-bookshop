import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import pytest_asyncio
import stripe
from dishka import Provider, Scope, from_context, make_async_container
from sqlalchemy import Text, cast, delete, literal_column, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import container as app_container
from app.core.db.postgres import DatabaseHelper
from app.order.db.models.cart import CartItemModel, CartModel
from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentMethodENUM,
    PaymentModel,
    PaymentStatusENUM,
    StripeWebhookEventModel,
)
from app.order.db.models.payment_job import PaymentJobKind, PaymentJobModel
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.payment_job import PaymentJobSQLAlchemyRepository
from app.order.dto.order.stripe_checkout import StripeCheckout, StripeCheckoutWebhook
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway
from app.order.service.infrastructure.taskiq.tasks.order import cancel_expired
from app.order.service.infrastructure.taskiq.tasks.order.process_payment_jobs import process_jobs
from app.order.usecase.order.buy_cart import BuyCart
from app.order.usecase.order.process_payment_jobs import ProcessPaymentJobs
from app.order.usecase.order.reconcile import ReconcileOrderCheckout, ReconciliationOutcome
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.product.db.postgres.models.book import BookPopularityStatsModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO, popularity_window_subquery
from app.product.service.infrastructure.taskiq.tasks.book import update_popular_books
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.db.postgres.models import CustomerEventENUM, CustomerEventModel, UserModel
from app.user.db.postgres.repositories.sqlalchemy.customer_event import CustomerEventSQLAlchemyREPO
from app.user.services.infrastructure.customer.reco_profile import CustomerPersonalBooksRecoProfile
from tests.integration.order.test_checkout_intent import buy_books, create_order_data, delete_test_orders


async def add_shop(db_session):
    reader = UserModel(email="buy-books@example.org", username="buy-books")
    author = AuthorModel(slug="purchase-author", name="Автор")
    category = BookCategoryModel(slug="purchase-category", title="Категория")
    books = [
        BookModel(
            title=f"Книга {index}",
            slug=f"purchase-book-{index}",
            price=Decimal("10"),
            author=author,
            category=category,
        )
        for index in range(3)
    ]
    db_session.add_all([reader, *books])
    await db_session.flush()
    return reader.id, books


@pytest_asyncio.fixture
async def shop(db_session):
    return await add_shop(db_session)


def new_order(user_id, books, *, created_at=None):
    order = OrderModel(
        user_id=user_id,
        total_amount=Decimal("10") * sum(quantity for _, quantity in books),
        items=[
            OrderItemModel(book_id=book.id, quantity=quantity, price=book.price, created_at=created_at)
            for book, quantity in books
        ],
    )
    order.payment = PaymentModel(amount=order.total_amount, method=PaymentMethodENUM.CARD)
    return order


def set_source_cart_items(order, cart):
    cart_items = {item.book_id: item for item in cart.items}
    for line in order.items:
        item = cart_items[line.book_id]
        line.source_cart_item_id = item.id
        line.source_cart_item_version = item.version


def reconcile_usecase(db_session):
    return ReconcileOrderCheckout(
        transaction=SQLAlchemyTransaction(db_session),
        order_repository=OrderSQLAlchemyRepository(db_session),
        book_repository=BookSQLAlchemyREPO(db_session),
        payment_jobs=PaymentJobSQLAlchemyRepository(db_session),
    )


async def run_payment_jobs(db_session, *, cart_repository=None, profile=None):
    if profile is None:
        profile = AsyncMock(spec=CustomerPersonalBooksRecoProfile)
        profile.rebuild_after_purchase.return_value = True
    processor = ProcessPaymentJobs(
        transaction=SQLAlchemyTransaction(db_session),
        payment_jobs=PaymentJobSQLAlchemyRepository(db_session),
        cart_repository=cart_repository or CartSQLAlchemyRepository(db_session),
        order_repository=OrderSQLAlchemyRepository(db_session),
        event_repository=CustomerEventSQLAlchemyREPO(db_session),
    )

    class WorkerProvider(Provider):
        jobs = from_context(ProcessPaymentJobs, scope=Scope.APP)
        reco_profile = from_context(CustomerPersonalBooksRecoProfile, scope=Scope.APP)

    container = make_async_container(
        WorkerProvider(),
        context={ProcessPaymentJobs: processor, CustomerPersonalBooksRecoProfile: profile},
    )
    try:
        await process_jobs(container)
    finally:
        await container.close()
    return profile


def paid_checkout(order_id, payment_id, amount_total, *, paid_at=None):
    return StripeCheckout(
        session_id=f"cs_purchase_{payment_id}",
        order_id=order_id,
        payment_id=payment_id,
        status="complete",
        payment_status="paid",
        amount_total=amount_total,
        currency="USD",
        paid_at=paid_at,
    )


@pytest.mark.asyncio
async def test_payment_saves_one_event_per_line_and_ignores_duplicate_webhooks(db_session, shop):
    user_id, (first, second, not_bought) = shop
    order = new_order(user_id, [(first, 3), (second, 1)])
    other_order = new_order(user_id, [(first, 1)])
    cart = CartModel(
        user_id=user_id,
        items=[
            CartItemModel(book_id=book.id, quantity=quantity)
            for book, quantity in ((first, 3), (second, 1), (not_bought, 1))
        ],
    )
    db_session.add_all([cart, order, other_order])
    await db_session.flush()
    set_source_cart_items(order, cart)
    order.payment.transaction_id = f"cs_purchase_{order.payment.id}"
    await db_session.commit()
    paid_at = datetime(2026, 12, 1, 23, 55, tzinfo=timezone.utc)
    reconcile = reconcile_usecase(db_session)

    await reconcile.apply(paid_checkout(order.id, other_order.payment.id, 4000, paid_at=paid_at))
    assert order.status == OrderStatusENUM.PENDING
    assert other_order.payment.status == PaymentStatusENUM.PENDING
    async with db_session.begin():
        assert not (await db_session.scalars(select(CustomerEventModel))).all()

    await reconcile.apply(paid_checkout(order.id, order.payment.id, 4000, paid_at=paid_at))
    await reconcile.apply(paid_checkout(order.id, order.payment.id, 4000, paid_at=paid_at + timedelta(days=1)))

    assert order.status == OrderStatusENUM.PAID
    assert order.payment.status == PaymentStatusENUM.SUCCESS
    assert order.payment.paid_at == paid_at
    async with db_session.begin():
        assert not (await db_session.scalars(select(CustomerEventModel))).all()
        assert len((await db_session.scalars(select(CartItemModel))).all()) == 3
        assert set((await db_session.scalars(select(PaymentJobModel.kind))).all()) == {
            PaymentJobKind.CART, PaymentJobKind.RECOMMENDATIONS,
        }

    refresh = await run_payment_jobs(db_session)
    await run_payment_jobs(db_session, profile=refresh)
    signals = (
        await db_session.scalars(select(CustomerEventModel).order_by(CustomerEventModel.book_id))
    ).all()
    assert [
        (signal.book_id, signal.event_type, signal.weight, signal.created_at, signal.metada)
        for signal in signals
    ] == [
        (item.book_id, CustomerEventENUM.PURCHASE, 3.0, paid_at, {"order_item_id": item.id})
        for item in order.items
    ]
    assert all(signal.user_id == user_id for signal in signals)
    assert [(signal.category_id, signal.author_id) for signal in signals] == [
        (first.category_id, first.author_id),
        (second.category_id, second.author_id),
    ]
    assert (await db_session.scalars(select(CartItemModel.book_id))).all() == [not_bought.id]
    refresh.rebuild_after_purchase.assert_awaited_once_with(user_id)


@pytest.mark.asyncio
async def test_cart_cleanup_failure_does_not_undo_payment_and_can_be_retried(db_session, shop, monkeypatch):
    user_id, books = shop
    order = new_order(user_id, [(books[0], 1)])
    cart = CartModel(user_id=user_id, items=[CartItemModel(book_id=books[0].id)])
    db_session.add_all([order, cart])
    await db_session.flush()
    set_source_cart_items(order, cart)
    order_id, payment_id = order.id, order.payment.id
    order.payment.transaction_id = f"cs_purchase_{payment_id}"
    await db_session.commit()
    reconcile = reconcile_usecase(db_session)
    checkout = paid_checkout(order_id, payment_id, 1000)
    assert await reconcile.apply(checkout) == ReconciliationOutcome.PAID

    carts = CartSQLAlchemyRepository(db_session)
    original_remove = carts.remove_unchanged_items

    async def delete_then_fail(user_id, snapshot):
        await original_remove(user_id, snapshot)
        raise RuntimeError("cart write failed")

    with monkeypatch.context() as faults:
        faults.setattr(carts, "remove_unchanged_items", delete_then_fail)
        refresh = await run_payment_jobs(db_session, cart_repository=carts)
    refresh.rebuild_after_purchase.assert_awaited_once_with(user_id)

    async with db_session.begin():
        payment = await db_session.get(PaymentModel, payment_id)
        stored_order = await db_session.get(OrderModel, order_id)
        assert payment.status == PaymentStatusENUM.SUCCESS
        assert payment.paid_at is not None
        assert stored_order.status == OrderStatusENUM.PAID
        assert len((await db_session.scalars(select(CustomerEventModel))).all()) == 1
        assert len((await db_session.scalars(select(CartItemModel))).all()) == 1
        job = (await db_session.scalars(select(PaymentJobModel))).one()
        assert job.kind == PaymentJobKind.CART
        assert job.attempts == 1
        assert job.available_at > datetime.now(timezone.utc)
        job.available_at = datetime.now(timezone.utc)

    assert await reconcile.apply(checkout) == ReconciliationOutcome.UNCHANGED
    await run_payment_jobs(db_session, profile=refresh)
    assert not (await db_session.scalars(select(CartItemModel))).all()
    assert not (await db_session.scalars(select(PaymentJobModel))).all()
    refresh.rebuild_after_purchase.assert_awaited_once_with(user_id)


@pytest.mark.asyncio
async def test_cart_job_preserves_updated_and_recreated_items(db_session, shop):
    user_id, books = shop
    order = new_order(user_id, [(book, 1) for book in books])
    updated, recreated, unchanged = (CartItemModel(book_id=book.id) for book in books)
    cart = CartModel(user_id=user_id, items=[updated, recreated, unchanged])
    db_session.add_all([order, cart])
    await db_session.flush()
    set_source_cart_items(order, cart)
    checkout = paid_checkout(order.id, order.payment.id, 3000)
    order.payment.transaction_id = checkout.session_id
    await db_session.commit()
    assert await reconcile_usecase(db_session).apply(checkout) == ReconciliationOutcome.PAID

    async with db_session.begin():
        updated.quantity = 2
        await db_session.delete(recreated)
        await db_session.flush()
        db_session.add(CartItemModel(cart_id=cart.id, book_id=books[1].id))

    async with db_session.begin():
        # Returning to the original quantity still represents a changed line.
        updated.quantity = 1

    await run_payment_jobs(db_session)
    assert dict((await db_session.execute(select(CartItemModel.book_id, CartItemModel.quantity))).all()) == {
        books[0].id: 1,
        books[1].id: 1,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("from_cart", [False, True])
async def test_only_unchanged_lines_from_cart_checkout_are_removed(db_session, shop, monkeypatch, from_cart):
    user_id, books = shop
    for book in books:
        book.quantity = 10
    db_session.add(CartModel(
        user_id=user_id, items=[CartItemModel(book_id=book.id) for book in books],
    ))
    await db_session.commit()
    monkeypatch.setattr(StripeCheckoutGateway, "create", AsyncMock(return_value=None))
    purchase = buy_books(db_session)
    if from_cart:
        result = await BuyCart(CartSQLAlchemyRepository(db_session), purchase).buy(
            user_id, idempotency_key="cart-snapshot",
        )
    else:
        result = await purchase.buy(
            user_id, create_order_data(books[0].id, 1), idempotency_key="direct-purchase",
        )

    async with db_session.begin():
        payment = await db_session.get(PaymentModel, result.payment_id)
        checkout = replace(
            paid_checkout(result.order_id, result.payment_id, 3000 if from_cart else 1000),
            attempt_id=payment.stripe_checkout_attempt_id,
        )
        if from_cart:
            original = (await db_session.scalars(
                select(CartItemModel).order_by(CartItemModel.book_id)
            )).all()
            original[0].quantity = 2
            recreated_cart_id = original[1].cart_id
            await db_session.delete(original[1])
            await db_session.flush()
            db_session.add(CartItemModel(cart_id=recreated_cart_id, book_id=books[1].id))

    assert await reconcile_usecase(db_session).apply(checkout) == ReconciliationOutcome.PAID
    if not from_cart:
        async with db_session.begin():
            assert (await db_session.scalars(select(PaymentJobModel.kind))).all() == [
                PaymentJobKind.RECOMMENDATIONS,
            ]
            # An old worker may have persisted a cart job even though this is a direct purchase.
            item_id, xmin = (await db_session.execute(
                select(CartItemModel.id, cast(literal_column("cart_items.xmin"), Text))
                .where(CartItemModel.book_id == books[0].id)
            )).one()
            db_session.add(PaymentJobModel(
                order_id=result.order_id,
                kind=PaymentJobKind.CART,
                cart_snapshot={str(item_id): xmin},
            ))
    await run_payment_jobs(db_session)
    assert not (await db_session.scalars(select(PaymentJobModel))).all()
    remaining = dict((await db_session.execute(
        select(CartItemModel.book_id, CartItemModel.quantity)
    )).all())
    if from_cart:
        assert remaining == {books[0].id: 2, books[1].id: 1}
    else:
        assert remaining == {book.id: 1 for book in books}


@pytest.mark.asyncio
async def test_recommendations_are_retried_without_rewriting_purchase_events(db_session, shop):
    user_id, (book, *_) = shop
    order = new_order(user_id, [(book, 1)])
    db_session.add(order)
    await db_session.flush()
    checkout = paid_checkout(order.id, order.payment.id, 1000)
    order.payment.transaction_id = checkout.session_id
    await db_session.commit()
    webhook = StripeCheckoutWebhook("evt_retry_recommendations", "checkout.session.completed",
                                     checkout.session_id, checkout)
    reconcile = reconcile_usecase(db_session)
    assert await reconcile.process_webhook(webhook) == ReconciliationOutcome.PAID

    refresh = AsyncMock(spec=CustomerPersonalBooksRecoProfile)
    refresh.rebuild_after_purchase.side_effect = [RuntimeError("Redis unavailable"), False, True]
    for attempts in (1, 2):
        await run_payment_jobs(db_session, profile=refresh)
        assert await reconcile.process_webhook(webhook) == ReconciliationOutcome.UNCHANGED
        async with db_session.begin():
            job = (await db_session.scalars(select(PaymentJobModel))).one()
            assert job.kind == PaymentJobKind.RECOMMENDATIONS
            assert job.attempts == attempts
            assert job.events_saved
            assert len((await db_session.scalars(select(CustomerEventModel))).all()) == 1
            job.available_at = datetime.now(timezone.utc)

    await run_payment_jobs(db_session, profile=refresh)
    assert not (await db_session.scalars(select(PaymentJobModel))).all()
    assert len((await db_session.scalars(select(CustomerEventModel))).all()) == 1
    assert refresh.rebuild_after_purchase.await_count == 3
    assert all(call.args == (user_id,) for call in refresh.rebuild_after_purchase.await_args_list)


@pytest.mark.asyncio
async def test_payment_reconciliation_checks_matching_session_currency_and_amount(db_session, shop):
    user_id, (book, *_) = shop
    order = new_order(user_id, [(book, 1)])
    order.payment.transaction_id = "cs_purchase_expected"
    order.payment.currency = "USD"
    db_session.add(order)
    await db_session.commit()

    reconcile = reconcile_usecase(db_session)
    checkout = paid_checkout(order.id, order.payment.id, 1000)
    assert await reconcile.apply(checkout) == ReconciliationOutcome.UNCHANGED
    checkout = replace(checkout, session_id=order.payment.transaction_id)
    assert await reconcile.apply(replace(checkout, currency="EUR")) == ReconciliationOutcome.UNCHANGED
    assert await reconcile.apply(replace(checkout, amount_total=500)) == ReconciliationOutcome.UNCHANGED
    assert order.status == OrderStatusENUM.PENDING


@pytest.mark.asyncio
async def test_complete_zero_amount_checkout_fulfils_without_payment_intent(db_session, shop):
    user_id, (book, *_) = shop
    order = new_order(user_id, [(book, 1)])
    order.total_amount = order.payment.amount = order.items[0].price = Decimal("0")
    db_session.add(order)
    await db_session.flush()

    reconcile = reconcile_usecase(db_session)
    checkout = replace(paid_checkout(order.id, order.payment.id, 0), payment_status="no_payment_required")
    order.payment.transaction_id = checkout.session_id
    await db_session.commit()
    assert await reconcile.apply(replace(checkout, status="open")) == ReconciliationOutcome.UNCHANGED
    assert await reconcile.apply(checkout) == ReconciliationOutcome.PAID
    assert order.payment.payment_intent_id is None
    assert await db_session.get(PaymentJobModel, (order.id, PaymentJobKind.RECOMMENDATIONS)) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining", [1, 2])
async def test_late_payment_rereserves_all_books_or_marks_refund_required(db_session, shop, remaining):
    user_id, (first, second, _) = shop
    first.quantity = 5
    second.quantity = remaining
    first.is_available = second.is_available = True
    order = new_order(user_id, [(first, 1), (second, 2)])
    order.status = OrderStatusENUM.CANCELED
    order.payment.status = PaymentStatusENUM.FAILED
    db_session.add(order)
    await db_session.flush()

    checkout = paid_checkout(order.id, order.payment.id, 3000)
    order.payment.transaction_id = checkout.session_id
    await db_session.commit()
    checkout = replace(checkout, payment_intent_id="pi_purchase_late")
    reconcile = reconcile_usecase(db_session)
    outcome = await reconcile.apply(checkout)
    assert await reconcile.apply(checkout) == ReconciliationOutcome.UNCHANGED
    assert order.payment.status == PaymentStatusENUM.SUCCESS
    assert order.payment.payment_intent_id == "pi_purchase_late"
    assert order.payment.paid_at is not None
    purchased_ids = await BookSQLAlchemyREPO(db_session).get_purchased_ids_for_customer(user_id)

    if remaining == 1:
        assert outcome == ReconciliationOutcome.REFUND_REQUIRED
        assert order.status == OrderStatusENUM.REFUND_REQUIRED
        assert (first.quantity, second.quantity) == (5, 1)
        assert not purchased_ids
        assert await db_session.get(PaymentJobModel, (order.id, PaymentJobKind.RECOMMENDATIONS)) is None
    else:
        assert outcome == ReconciliationOutcome.PAID
        assert order.status == OrderStatusENUM.PAID
        assert (first.quantity, second.quantity) == (4, 0)
        assert purchased_ids == {first.id, second.id}
        assert await db_session.get(PaymentJobModel, (order.id, PaymentJobKind.RECOMMENDATIONS)) is not None


@pytest.mark.asyncio
async def test_scheduled_reconciliation_requires_stripe_final_state(db_session, shop, monkeypatch):
    user_id, (book, *_) = shop
    book.quantity = 5
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    cases = ("paid", "expired", "open", "unreachable", "lost_session", "recovered_open", "unknown", "future")
    orders = {name: new_order(user_id, [(book, 1)]) for name in cases}
    for name, order in orders.items():
        order.created_at = old
        order.payment.currency = "USD"
        if name not in {"lost_session", "recovered_open", "unknown"}:
            order.payment.transaction_id = f"cs_worker_{name}"
    now = datetime.now(timezone.utc)
    orders["expired"].created_at = now - timedelta(minutes=15)
    orders["expired"].payment.stripe_checkout_expires_at = now - timedelta(minutes=1)
    orders["future"].payment.stripe_checkout_expires_at = now + timedelta(hours=1)
    db_session.add_all(orders.values())
    await db_session.flush()
    lost = orders["lost_session"]
    lost.payment.stripe_checkout_request = {"metadata": {"order_id": str(lost.id), "payment_id": str(lost.payment.id)}}
    opened = orders["recovered_open"]
    opened.payment.stripe_checkout_attempt_id = str(uuid4())

    paid_at = old + timedelta(minutes=10)
    snapshots = {
        f"cs_worker_{name}": StripeCheckout(
            session_id=f"cs_worker_{name}", order_id=orders[name].id, payment_id=orders[name].payment.id,
            status=session_status, payment_status=payment_status, amount_total=1000, currency="USD",
            paid_at=paid_at if payment_status == "paid" else None,
            attempt_id=orders[name].payment.stripe_checkout_attempt_id,
            url="https://checkout.stripe.test/found" if name == "recovered_open" else None,
        )
        for name, session_status, payment_status in (
            ("paid", "complete", "paid"), ("expired", "expired", "unpaid"),
            ("open", "open", "unpaid"), ("lost_session", "expired", "unpaid"),
            ("recovered_open", "open", "unpaid"),
        )
    }

    async def retrieve(session_id):
        if session_id == "cs_worker_unreachable":
            raise stripe.APIConnectionError("Stripe unavailable")
        return snapshots[session_id]

    async def find_session_id(**search):
        if search["order_id"] == orders["lost_session"].id:
            return "cs_worker_lost_session"
        if search["order_id"] == opened.id:
            assert search["attempt_id"] == opened.payment.stripe_checkout_attempt_id
            return "cs_worker_recovered_open"
        return None

    gateway = Mock(
        spec=StripeCheckoutGateway,
        retrieve=AsyncMock(side_effect=retrieve),
        find_session_id=AsyncMock(side_effect=find_session_id),
    )
    reconcile = reconcile_usecase(db_session)

    @asynccontextmanager
    async def session_factory():
        yield db_session

    database = Mock(spec=DatabaseHelper, session_factory=session_factory, dispose=AsyncMock())

    class WorkerTestProvider(Provider):
        db_helper = from_context(DatabaseHelper, scope=Scope.APP)
        stripe_checkout = from_context(StripeCheckoutGateway, scope=Scope.APP)
        reconciliation = from_context(ReconcileOrderCheckout, scope=Scope.APP)

    def create_container():
        return make_async_container(
            WorkerTestProvider(),
            context={DatabaseHelper: database, StripeCheckoutGateway: gateway, ReconcileOrderCheckout: reconcile},
        )

    monkeypatch.setattr(app_container, "create_dishka_container", create_container)
    # This fixture deliberately shares its savepoint session across the worker's scopes.
    monkeypatch.setattr(cancel_expired, "RECONCILIATION_BATCH_SIZE", 1)
    await db_session.commit()
    for _ in range(2):
        await cancel_expired.cancel_expired_pending_orders()

    assert orders["paid"].status == OrderStatusENUM.PAID
    assert orders["paid"].payment.paid_at == paid_at
    assert orders["expired"].status == OrderStatusENUM.CANCELED
    assert orders["lost_session"].status == OrderStatusENUM.CANCELED
    assert orders["lost_session"].payment.transaction_id == "cs_worker_lost_session"
    assert opened.payment.transaction_id == "cs_worker_recovered_open"
    assert opened.payment.stripe_checkout_url == "https://checkout.stripe.test/found"
    assert orders["open"].status == orders["unreachable"].status == orders["unknown"].status == OrderStatusENUM.PENDING
    assert orders["future"].status == OrderStatusENUM.PENDING
    assert book.quantity == 7
    assert await db_session.get(PaymentJobModel, (orders["paid"].id, PaymentJobKind.RECOMMENDATIONS)) is not None
    assert gateway.retrieve.await_count == 6
    assert gateway.find_session_id.await_count == 3

    row = (
        await db_session.execute(
            select(
                PaymentModel.stripe_reconciliation_attempts,
                PaymentModel.stripe_reconciliation_next_at,
                PaymentModel.stripe_reconciliation_token,
            ).where(PaymentModel.id == orders["unreachable"].payment.id),
        )
    ).one()
    assert row.stripe_reconciliation_attempts == 1
    assert row.stripe_reconciliation_next_at > now
    assert row.stripe_reconciliation_token is None


@pytest.mark.asyncio
async def test_reconciliation_claim_uses_leases_and_skips_locked_orders(engine, setup_db):
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid4().hex
    old = datetime(2000, 1, 1, tzinfo=timezone.utc)
    async with sessions.begin() as writer:
        reader = UserModel(email=f"claim-{suffix}@example.org", username=f"claim-{suffix}")
        writer.add(reader)
        await writer.flush()
        orders = (new_order(reader.id, []), new_order(reader.id, []))
        for order in orders:
            order.created_at = order.payment.created_at = old
        writer.add_all(orders)
        await writer.flush()
        first_id, second_id = (order.payment.id for order in orders)

    lease = timedelta(minutes=3)
    first_token, second_token = uuid4(), uuid4()
    async with sessions.begin() as first:
        one = await OrderSQLAlchemyRepository(first).claim_checkout_reconciliation_batch(
            token=first_token, lease=lease, limit=1,
        )
        assert [candidate.payment_id for candidate in one] == [first_id]
        # A second worker can claim the next order even before the first transaction commits.
        async with asyncio.timeout(3), sessions.begin() as second:
            two = await OrderSQLAlchemyRepository(second).claim_checkout_reconciliation_batch(
                token=second_token, lease=lease, limit=1,
            )
            assert [candidate.payment_id for candidate in two] == [second_id]

    async with sessions.begin() as fresh:
        repository = OrderSQLAlchemyRepository(fresh)
        assert await repository.oldest_unreconciled_checkout_age() > timedelta(days=365).total_seconds()
        assert await repository.checkout_reconciliation_claim_active(first_id, first_token)
        more = await repository.claim_checkout_reconciliation_batch(token=uuid4(), lease=lease, limit=10)
        assert not {candidate.payment_id for candidate in more} & {first_id, second_id}
        # Simulate the first worker dying after committing its claim.
        await fresh.execute(
            update(PaymentModel)
            .where(PaymentModel.id == first_id)
            .values(stripe_reconciliation_lease_until=old),
        )
        assert not await repository.checkout_reconciliation_claim_active(first_id, first_token)

    replacement = uuid4()
    async with sessions.begin() as fresh:
        repository = OrderSQLAlchemyRepository(fresh)
        recovered = await repository.claim_checkout_reconciliation_batch(token=replacement, lease=lease, limit=1)
        assert [candidate.payment_id for candidate in recovered] == [first_id]
        for token, expected in ((first_token, False), (replacement, True)):
            assert await repository.finish_checkout_reconciliation(
                payment_id=first_id, token=token, attempts=1, retry_after=lease,
            ) == expected

    async with sessions.begin() as fresh:
        deferred = await OrderSQLAlchemyRepository(fresh).claim_checkout_reconciliation_batch(
            token=uuid4(), lease=lease, limit=10,
        )
        assert first_id not in {candidate.payment_id for candidate in deferred}


@pytest.mark.asyncio
async def test_payment_jobs_skip_locked_rows_and_recover_an_expired_lease(engine, setup_db):
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid4().hex
    async with sessions.begin() as writer:
        reader = UserModel(email=f"job-{suffix}@example.org", username=f"job-{suffix}")
        writer.add(reader)
        await writer.flush()
        user_id = reader.id
        order = new_order(user_id, [])
        writer.add(order)
        await writer.flush()
        order_id = order.id
        PaymentJobSQLAlchemyRepository(writer).enqueue(order_id, clear_cart=True)

    lease = timedelta(minutes=3)
    try:
        async with sessions.begin() as first:
            cart_claim = await PaymentJobSQLAlchemyRepository(first).claim(lease)
            assert cart_claim.kind == PaymentJobKind.CART
            async with asyncio.timeout(3), sessions.begin() as second:
                reco_claim = await PaymentJobSQLAlchemyRepository(second).claim(lease)
                assert reco_claim.kind == PaymentJobKind.RECOMMENDATIONS

        async with sessions.begin() as writer:
            repository = PaymentJobSQLAlchemyRepository(writer)
            assert await repository.claim(lease) is None
            orphaned = await repository.get_claimed(cart_claim)
            orphaned.available_at = datetime.now(timezone.utc) - lease

        async with sessions.begin() as worker:
            repository = PaymentJobSQLAlchemyRepository(worker)
            assert await repository.get_claimed(cart_claim) is None
            recovered = await repository.claim(lease)
            assert recovered.kind == cart_claim.kind
            assert recovered.order_id == cart_claim.order_id
            assert recovered.attempts == 2
            assert recovered.token != cart_claim.token

        async with sessions.begin() as writer:
            repository = PaymentJobSQLAlchemyRepository(writer)
            assert await repository.get_claimed(cart_claim) is None
            assert await repository.get_claimed(recovered) is not None
    finally:
        async with sessions.begin() as writer:
            await delete_test_orders(writer, user_id)
            await writer.execute(delete(UserModel).where(UserModel.id == user_id))


@pytest.mark.asyncio
@pytest.mark.parametrize("same_event", [False, True])
async def test_parallel_payment_webhooks_save_each_order_line_once(engine, setup_db, same_event):
    async with AsyncSession(engine, expire_on_commit=False) as session:
        user_id, books = await add_shop(session)
        order = new_order(user_id, [(books[0], 1), (books[1], 1)])
        session.add(order)
        await session.flush()
        order.payment.transaction_id = f"cs_purchase_{order.payment.id}"
        await session.commit()
        order_id, payment_id = order.id, order.payment.id
        book_ids = [book.id for book in books]
        category_id, author_id = books[0].category_id, books[0].author_id

    start = asyncio.Barrier(2)

    async def deliver_webhook(delivery):
        async with AsyncSession(engine, expire_on_commit=False) as session:
            reconcile = reconcile_usecase(session)
            await start.wait()
            checkout = paid_checkout(order_id, payment_id, 2000)
            event_id = f"evt_parallel_{order_id}_{0 if same_event else delivery}"
            return await reconcile.process_webhook(StripeCheckoutWebhook(
                event_id, "checkout.session.completed", checkout.session_id, checkout,
            ))

    try:
        outcomes = await asyncio.wait_for(
            asyncio.gather(deliver_webhook(0), deliver_webhook(1)), timeout=5
        )
        assert sorted(outcomes) == [ReconciliationOutcome.PAID, ReconciliationOutcome.UNCHANGED]

        async with AsyncSession(engine, expire_on_commit=False) as session:
            async with session.begin():
                job = (await session.scalars(
                    select(PaymentJobModel).where(PaymentJobModel.order_id == order_id)
                )).one()
                assert job.kind == PaymentJobKind.RECOMMENDATIONS
            await run_payment_jobs(session)
            purchased = (await session.scalars(
                select(CustomerEventModel.book_id)
                .where(CustomerEventModel.user_id == user_id)
                .order_by(CustomerEventModel.book_id)
            )).all()
            assert purchased == sorted(book_ids[:2])
            receipts = (await session.scalars(select(StripeWebhookEventModel.outcome).where(
                StripeWebhookEventModel.session_id == f"cs_purchase_{payment_id}",
            ))).all()
            assert sorted(receipts) == (["paid"] if same_event else ["paid", "unchanged"])
    finally:
        async with AsyncSession(engine) as session, session.begin():
            await delete_test_orders(session, user_id)
            await session.execute(delete(UserModel).where(UserModel.id == user_id))
            await session.execute(delete(BookModel).where(BookModel.id.in_(book_ids)))
            await session.execute(delete(BookCategoryModel).where(BookCategoryModel.id == category_id))
            await session.execute(delete(AuthorModel).where(AuthorModel.id == author_id))


@pytest.mark.asyncio
async def test_popularity_uses_payment_day_and_preserves_other_signals(db_session, shop, monkeypatch):
    user_id, (paid, abandoned, late_paid) = shop
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday = today - timedelta(days=1)
    earlier = today - timedelta(days=2)
    paid_order = new_order(user_id, [(paid, 2)], created_at=earlier)
    unpaid_order = new_order(user_id, [(abandoned, 1)], created_at=yesterday)
    late_order = new_order(user_id, [(late_paid, 1)], created_at=earlier)
    paid_order.payment.status = PaymentStatusENUM.SUCCESS
    paid_order.payment.paid_at = yesterday
    # Старые срезы начислили продажи неоплаченному заказу и завысили другую книгу.
    db_session.add_all([
        paid_order,
        unpaid_order,
        late_order,
        BookPopularityStatsModel(
            book_id=abandoned.id,
            stat_date=yesterday.date(),
            sales=1,
            popularity_score=Decimal("0.60"),
        ),
        BookPopularityStatsModel(
            book_id=late_paid.id,
            stat_date=earlier.date(),
            sales=2,
            wishlist_adds=1,
            popularity_score=Decimal("1.50"),
        ),
    ])
    await db_session.flush()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    monkeypatch.setattr(update_popular_books.db_helper, "session_factory", session_factory)
    await update_popular_books.update_books_popularity()
    window = popularity_window_subquery()
    scores = dict((await db_session.execute(select(window))).all())
    assert scores == {paid.id: Decimal("0.60"), late_paid.id: Decimal("0.30")}

    # Оплата дошла позднее суточного расчёта и должна попасть в предыдущий срез.
    late_order.payment.status = PaymentStatusENUM.SUCCESS
    late_order.payment.paid_at = earlier + timedelta(hours=12)
    await db_session.flush()
    for _ in range(2):
        await update_popular_books.update_books_popularity()

    rows = (await db_session.scalars(
        select(BookPopularityStatsModel).where(BookPopularityStatsModel.sales_by_payment_date)
    )).all()
    assert {
        row.book_id: (row.stat_date, row.sales, row.wishlist_adds, row.popularity_score)
        for row in rows
    } == {
        paid.id: (yesterday.date(), 1, 0, Decimal("0.60")),
        late_paid.id: (earlier.date(), 1, 1, Decimal("0.90")),
    }
