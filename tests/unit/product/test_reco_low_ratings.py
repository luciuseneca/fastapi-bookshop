from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from qdrant_client.models import ScoredPoint

from app.product.dto.book.main_reco import BookMainRecoCursorDTO
from app.product.service.infrastructure.query_handlers.book import main_reco
from app.user.dto.customer.reco_profile import CustomerRecoProfileDTO


def _point(book_id: int, score: float, vector: list[float]) -> ScoredPoint:
    return ScoredPoint(
        id=book_id,
        version=0,
        score=score,
        payload={"category_id": 1, "author_id": book_id},
        vector=vector,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["vector", "collaborative"])
async def test_low_rating_reduces_similar_book_weight_without_excluding_its_category(mode):
    profile = CustomerRecoProfileDTO(
        user_id=42,
        top_categories=[],
        top_authors=[],
        category_scores={},
        author_scores={},
        recent_searches=[],
        interacted_books=[9],
        vector=[1.0, 1.0],
        negative_rating_scores={9: 1.0},
    )
    cursor = replace(BookMainRecoCursorDTO.initial(seed=1, session_id="s"), personalized_mode=mode)
    book_repo = Mock(
        get=AsyncMock(return_value=[SimpleNamespace(id=9, vector=[1.0, 0.0])]),
        recommendations_for_customer_profile=AsyncMock(return_value=[
            _point(1, 0.90, [1.0, 0.0]),
            _point(2, 0.85, [0.0, 1.0]),
        ]),
    )
    reco = main_reco.BookPersonalizedReco(
        db_helper=Mock(),
        books_qdrant_repo=book_repo,
        user_reco_profile_qdrant_repo=Mock(
            find_similar_customers=AsyncMock(return_value=[
                SimpleNamespace(top_categories=[1], score=1.0),
            ]),
        ),
        cold_candidates=Mock(),
    )

    with patch.object(main_reco, "_weighted_sample", wraps=main_reco._weighted_sample) as sample:
        ids, _ = await reco.get(
            user_id=42, limit=2, cursor=cursor, profile=profile, excluded_ids=[],
        )

    item_weights = {
        point.id: weight
        for point, weight in zip(sample.call_args.kwargs["items"], sample.call_args.kwargs["weights"])
    }
    assert set(ids) == {1, 2}
    assert item_weights == pytest.approx({1: 0.90 * 0.75, 2: 0.85})
    assert book_repo.recommendations_for_customer_profile.await_args.kwargs["with_vectors"]
