from itsdangerous import TimestampSigner

from app.product.dto.book.exploration_impression import BookExplorationImpressionDTO


def test_exploration_impression_token_expires(monkeypatch):
    issued_at = 100_000
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: issued_at)
    impression = BookExplorationImpressionDTO(1, "feed-session", 2, "control", "random")
    token = impression.encode()
    assert BookExplorationImpressionDTO.decode(token) == impression

    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: issued_at + 30 * 60 + 1)
    assert BookExplorationImpressionDTO.decode(token) is None
