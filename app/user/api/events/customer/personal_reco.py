from datetime import datetime

from app.product.api.events.book.personal_reco import BookPersonalRecoEVENT


class CustomerPersonalRecoEVENT(BookPersonalRecoEVENT):
    user_id: int
    occurred_at: datetime | None = None
