from dataclasses import dataclass

from itsdangerous import BadData, URLSafeTimedSerializer

from app.core.config.base import get_settings
from app.product.dto.book.main_reco import ExplorationKind, ExplorationVariant


_TOKEN_TTL_SECONDS = 30 * 60


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(
        get_settings().app.secret_key,
        salt="book-exploration-impression-v1",
    )


@dataclass(frozen=True, slots=True)
class BookExplorationImpressionDTO:
    user_id: int
    session_id: str
    book_id: int
    variant: ExplorationVariant
    kind: ExplorationKind

    def encode(self) -> str:
        return _serializer().dumps(
            [self.user_id, self.session_id, self.book_id, self.variant, self.kind]
        )

    @classmethod
    def decode(cls, token: str) -> "BookExplorationImpressionDTO | None":
        try:
            data = _serializer().loads(token, max_age=_TOKEN_TTL_SECONDS)
        except BadData:
            return None
        return cls(*data)
