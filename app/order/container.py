from collections.abc import AsyncIterator

from dishka import Provider, Scope, provide
from app.core.config.base import Settings
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.payment_job import PaymentJobSQLAlchemyRepository
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway
from app.order.usecase.order.buy_cart import BuyCart
from app.order.usecase.order.create_checkout import CreateOrderCheckout
from app.order.usecase.order.customer_checkout import CustomerOrderCheckout
from app.order.usecase.order.process_payment_jobs import ProcessPaymentJobs
from app.order.usecase.order.purchase import BuyBooks
from app.order.usecase.order.reconcile import ReconcileOrderCheckout


class OrderProvider(Provider):
    scope = Scope.REQUEST

    order_repository = provide(OrderSQLAlchemyRepository)
    cart_repository = provide(CartSQLAlchemyRepository)
    payment_jobs = provide(PaymentJobSQLAlchemyRepository)
    process_payment_jobs = provide(ProcessPaymentJobs)
    reconciliation = provide(ReconcileOrderCheckout)
    create_checkout = provide(CreateOrderCheckout)
    customer_checkout = provide(CustomerOrderCheckout)
    buy_books = provide(BuyBooks)
    buy_cart = provide(BuyCart)

    @provide(scope=Scope.APP)
    async def stripe_checkout_gateway(self, settings: Settings) -> AsyncIterator[StripeCheckoutGateway]:
        gateway = StripeCheckoutGateway(settings.stripe.secret_key)
        try:
            yield gateway
        finally:
            await gateway.close()
