from dataclasses import dataclass

from itsdangerous import BadData

from app.product.dto.book.main_reco import ExplorationKind, ExplorationVariant
from app.product.dto.book.reco_impression import IMPRESSION_TOKEN_TTL_SECONDS, impression_serializer


_TOKEN_SALT = "book-exploration-impression-v1"


@dataclass(frozen=True, slots=True)
class BookExplorationImpressionDTO:
    user_id: int
    session_id: str
    book_id: int
    variant: ExplorationVariant
    kind: ExplorationKind

    def encode(self) -> str:
        return impression_serializer(_TOKEN_SALT).dumps(
            [self.user_id, self.session_id, self.book_id, self.variant, self.kind]
        )

    @classmethod
    def decode(cls, token: str) -> "BookExplorationImpressionDTO | None":
        try:
            data = impression_serializer(_TOKEN_SALT).loads(
                token, max_age=IMPRESSION_TOKEN_TTL_SECONDS,
            )
        except BadData:
            return None
        return cls(*data)
