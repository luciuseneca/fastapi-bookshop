import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from app.core.config.base import get_settings
from app.product.db.postgres.models.book import BookModel
from app.product.exception.book.invalid_reco_cursor import InvalidRecoCursorEXC

PersonalizedMode = Literal["vector", "collaborative"]
ExplorationVariant = Literal["control", "treatment"]
ExplorationKind = Literal["random", "new_author", "outside_interests"]
RecommendationReason = Literal[
    "new_read_category", "new_selected_category", "new",
    "popular", "personalized", "exploration", "store_selection",
]

_PERSONALIZED_MODES = ("vector", "collaborative")
_MAX_SESSION_ID_LEN = 64


def _sign(payload: bytes) -> str:
    secret = get_settings().app.secret_key.encode()
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()


@dataclass(slots=True)
class BookMainRecoCursorDTO:
    """
        Курсор фида. Приходит от клиента, поэтому:
        - подписан HMAC — подмена seed/page/offset/session_id невозможна;
        - любой битый токен -> InvalidRecoCursorEXC (400), а не 500.
    """

    session_id: str
    seed: int
    page: int

    personalized_mode: PersonalizedMode = "vector"
    personalized_offset: int = 0
    collaborative_offset: int = 0

    popular_last_score: float | None = None
    popular_last_book_id: int | None = None
    new_last: tuple[int | None, int] | None = None  # issue_year, id
    exploration_last_random_key: int | None = None

    def encode(self) -> str:
        data = {
            "sid": self.session_id,
            "s":   self.seed,
            "p":   self.page,
            "pm":  self.personalized_mode,
            "po":  self.personalized_offset,
            "co":  self.collaborative_offset,
            "ps":  self.popular_last_score,
            "pb":  self.popular_last_book_id,
            "nk":  self.new_last,
            "er":  self.exploration_last_random_key,
        }

        payload = base64.urlsafe_b64encode(
            json.dumps(data, separators=(",", ":")).encode()
        ).decode()

        return f"{payload}.{_sign(payload.encode())}"

    @classmethod
    def decode(cls, token: str) -> "BookMainRecoCursorDTO":
        payload, _, signature = token.rpartition(".")

        if not payload or not hmac.compare_digest(
            _sign(payload.encode()),
            signature,
        ):
            raise InvalidRecoCursorEXC()

        try:
            data = json.loads(base64.urlsafe_b64decode(payload.encode()))
            new_last = data.get("nk")
            cursor = cls(
                session_id=data["sid"],
                seed=data["s"],
                page=data["p"],
                personalized_mode=data.get("pm", "vector"),
                personalized_offset=data.get("po", 0),
                collaborative_offset=data.get("co", 0),
                popular_last_score=data.get("ps"),
                popular_last_book_id=data.get("pb"),
                # Старые курсоры содержат только ID: начинаем отбор новинок
                # заново с исключением книг, уже выданных в этой сессии.
                new_last=tuple(new_last) if new_last is not None else None,
                exploration_last_random_key=data.get("er"),
            )
        except (
            binascii.Error,
            json.JSONDecodeError,
            UnicodeDecodeError,
            KeyError,
            TypeError,
            ValueError,
        ):
            raise InvalidRecoCursorEXC() from None

        cursor._validate()
        return cursor

    def _validate(self) -> None:
        is_valid = (
            isinstance(self.session_id, str)
            and 0 < len(self.session_id) <= _MAX_SESSION_ID_LEN
            and isinstance(self.seed, int)
            and isinstance(self.page, int)
            and self.page >= 0
            and self.personalized_mode in _PERSONALIZED_MODES
            and isinstance(self.personalized_offset, int)
            and self.personalized_offset >= 0
            and isinstance(self.collaborative_offset, int)
            and self.collaborative_offset >= 0
            and (
                self.new_last is None
                or (
                    len(self.new_last) == 2
                    and (self.new_last[0] is None or type(self.new_last[0]) is int)
                    and type(self.new_last[1]) is int
                    and self.new_last[1] > 0
                )
            )
        )

        if not is_valid:
            raise InvalidRecoCursorEXC()

    @classmethod
    def initial(cls, seed: int, session_id: str) -> "BookMainRecoCursorDTO":
        return cls(session_id=session_id, seed=seed, page=0)


@dataclass(slots=True)
class BookPersonalizedRecoStatusDTO:
    mode: PersonalizedMode
    personalized_offset: int
    collaborative_offset: int


@dataclass
class BookBlenderSlotsDTO:
    personalized: list[int]
    popular: list[int]
    new: list[int]
    exploration: list[int]


class FeedSlot(StrEnum):
    PERSONALIZED = "personalized"
    POPULAR = "popular"
    NEW = "new"
    EXPLORATION = "exploration"


@dataclass(frozen=True, slots=True)
class BookRecoPickDTO:
    book_id: int
    source: FeedSlot


@dataclass(slots=True)
class BookRecommendationDTO:
    book: BookModel
    reason: RecommendationReason
    source: FeedSlot
    exploration_kind: ExplorationKind | None = None


@dataclass(slots=True)
class BookRecommendationsDTO:
    books: list[BookRecommendationDTO]
    next_cursor: str | None
    exploration_variant: ExplorationVariant | None = None
    session_id: str | None = None
    page: int = 1
