from itsdangerous import TimestampSigner

from app.product.dto.book.exploration_impression import BookExplorationImpressionDTO
from app.product.dto.book.main_reco import FeedSlot
from app.product.dto.book.reco_impression import BookRecoImpressionDTO


def test_exploration_impression_token_expires(monkeypatch):
    issued_at = 100_000
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: issued_at)
    impression = BookExplorationImpressionDTO(1, "feed-session", 2, "control", "random")
    token = impression.encode()
    assert BookExplorationImpressionDTO.decode(token) == impression

    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: issued_at + 30 * 60 + 1)
    assert BookExplorationImpressionDTO.decode(token) is None


def test_recommendation_impression_token_expires(monkeypatch):
    issued_at = 100_000
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: issued_at)
    impression = BookRecoImpressionDTO(1, "feed-session", 2, 1, 3, FeedSlot.POPULAR)
    token = impression.encode()
    assert BookRecoImpressionDTO.decode(token) == impression
    assert BookExplorationImpressionDTO.decode(token) is None

    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: issued_at + 30 * 60 + 1)
    assert BookRecoImpressionDTO.decode(token) is None
