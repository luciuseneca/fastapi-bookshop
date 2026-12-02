import logging
from datetime import datetime, timezone

from sqladmin import ModelView
from starlette.requests import Request
from wtforms import BooleanField

from app.admin.column_type_formatters import datetime_format
from app.order.db.models.order import StripePaymentReviewModel
from app.order.observability import log_order_event

logger = logging.getLogger(__name__)


class StripePaymentReviewAdmin(ModelView, model=StripePaymentReviewModel):
    name = "Stripe Payment Review"
    name_plural = "Stripe Payment Reviews"
    icon = "fa-solid fa-list-check"
    can_create = False
    can_delete = False
    can_export = False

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
    column_details_list = column_list + [StripePaymentReviewModel.charge_id, StripePaymentReviewModel.reviewed_by]
    column_searchable_list = [StripePaymentReviewModel.object_id, StripePaymentReviewModel.payment_intent_id]
    column_type_formatters = {datetime: datetime_format}
    column_labels = {StripePaymentReviewModel.amount_minor: "Amount in minor units"}
    column_default_sort = [(StripePaymentReviewModel.reviewed_at, True), (StripePaymentReviewModel.event_at, False)]
    form_columns = [StripePaymentReviewModel.reviewed_at]
    form_overrides = {"reviewed_at": BooleanField}
    form_args = {"reviewed_at": {"label": "Mark as reviewed"}}

    async def update_model(self, request: Request, pk: str, data: dict) -> StripePaymentReviewModel:
        async with self.session_maker(expire_on_commit=False) as session, session.begin():
            review = await session.get(StripePaymentReviewModel, pk, with_for_update=True)
            if review is None:
                raise ValueError("Payment review does not exist.")
            marked = review.reviewed_at is None and data["reviewed_at"] is True
            if marked:
                review.reviewed_at = datetime.now(timezone.utc)
                review.reviewed_by = int(request.session["admin_id"])

        if marked:
            log_order_event(logger, "payment_review", outcome="reviewed", event_id=pk)
        return review
