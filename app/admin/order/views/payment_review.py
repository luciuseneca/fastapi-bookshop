from datetime import datetime

from sqladmin import ModelView, expose
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse

from app.admin.column_type_formatters import datetime_format
from app.admin.order.operator import operator_details_context, read_operator_action
from app.order.db.models.order import StripePaymentReviewModel
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.usecase.order.operator import InvalidOperatorReason, OperatorActionConflict, OperatorTargetNotFound
from app.order.usecase.order.payment_review import acknowledge_payment_review
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction


class StripePaymentReviewAdmin(ModelView, model=StripePaymentReviewModel):
    name = "Stripe Payment Review"
    name_plural = "Stripe Payment Reviews"
    icon = "fa-solid fa-list-check"
    can_create = False
    can_edit = False
    can_delete = False
    can_export = False
    details_template = "sqladmin/order_operator_details.html"

    column_list = [
        StripePaymentReviewModel.event_id,
        StripePaymentReviewModel.event_type,
        StripePaymentReviewModel.object_id,
        StripePaymentReviewModel.payment_intent_id,
        StripePaymentReviewModel.provider_status,
        StripePaymentReviewModel.amount_minor,
        StripePaymentReviewModel.currency,
        StripePaymentReviewModel.event_at,
        StripePaymentReviewModel.reviewed_at,
    ]
    column_details_list = column_list + [
        StripePaymentReviewModel.charge_id,
        StripePaymentReviewModel.reviewed_by,
        StripePaymentReviewModel.reviewed_reason,
    ]
    column_searchable_list = [StripePaymentReviewModel.object_id, StripePaymentReviewModel.payment_intent_id]
    column_type_formatters = {datetime: datetime_format}
    column_labels = {
        StripePaymentReviewModel.amount_minor: "Amount in minor units",
        StripePaymentReviewModel.reviewed_by: "Reviewed by",
        StripePaymentReviewModel.reviewed_reason: "Review reason",
    }
    column_default_sort = [(StripePaymentReviewModel.reviewed_at, True), (StripePaymentReviewModel.event_at, False)]

    async def details_context(self, request: Request) -> dict:
        return operator_details_context(request)

    def operator_action(self, request: Request, review: StripePaymentReviewModel) -> tuple[str, str] | None:
        if review.reviewed_at is not None:
            return None
        return str(request.url_for(
            f"admin:view-{self.identity}-acknowledge", event_id=review.event_id,
        )), "Mark reviewed"

    @expose("/acknowledge/{event_id}", methods=["POST"])
    async def acknowledge(self, request: Request) -> RedirectResponse:
        event_id = request.path_params["event_id"]
        author_id, reason = await read_operator_action(request)
        async with self.session_maker() as session:
            try:
                await acknowledge_payment_review(
                    SQLAlchemyTransaction(session), OrderSQLAlchemyRepository(session), event_id,
                    author_id=author_id, reason=reason,
                )
            except InvalidOperatorReason as exc:
                raise HTTPException(400, str(exc)) from exc
            except OperatorTargetNotFound as exc:
                raise HTTPException(404, str(exc)) from exc
            except OperatorActionConflict as exc:
                raise HTTPException(409, str(exc)) from exc
        return RedirectResponse(
            request.url_for("admin:details", identity=self.identity, pk=event_id), status_code=303,
        )
