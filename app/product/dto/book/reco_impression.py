from dataclasses import astuple, dataclass

from itsdangerous import BadData, URLSafeTimedSerializer

from app.core.config.base import get_settings
from app.product.dto.book.main_reco import ExplorationKind, ExplorationVariant, FeedSlot


IMPRESSION_TOKEN_TTL_SECONDS = 30 * 60


def impression_serializer(salt: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().app.secret_key, salt=salt)


@dataclass(frozen=True, slots=True)
class BookRecoImpressionDTO:
    user_id: int
    session_id: str
    book_id: int
    page: int
    position: int
    source: FeedSlot
    exploration_variant: ExplorationVariant | None = None
    exploration_kind: ExplorationKind | None = None

    def encode(self) -> str:
        return impression_serializer("book-recommendation-impression-v1").dumps(astuple(self))

    @classmethod
    def decode(cls, token: str) -> "BookRecoImpressionDTO | None":
        try:
            data = impression_serializer("book-recommendation-impression-v1").loads(
                token, max_age=IMPRESSION_TOKEN_TTL_SECONDS,
            )
            user_id, session_id, book_id, page, position, source, variant, kind = data
            return cls(user_id, session_id, book_id, page, position, FeedSlot(source), variant, kind)
        except (BadData, ValueError, TypeError):
            return None
