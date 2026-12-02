from dishka import Provider, Scope, provide
from app.core.config.base import Settings
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway
from app.order.usecase.order.reconcile import ReconcileOrderCheckout


class OrderProvider(Provider):
    scope = Scope.REQUEST

    order_repository = provide(OrderSQLAlchemyRepository)
    cart_repository = provide(CartSQLAlchemyRepository)
    reconciliation = provide(ReconcileOrderCheckout)

    @provide(scope=Scope.APP)
    def stripe_checkout_gateway(self, settings: Settings) -> StripeCheckoutGateway:
        return StripeCheckoutGateway(settings.stripe.secret_key)
