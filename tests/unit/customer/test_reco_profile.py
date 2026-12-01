import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.config.user.customer.personal_book_reco import RECO_PROFILE_VERSION
from app.user.db.postgres.models import CustomerEventENUM
from app.user.services.infrastructure.customer.reco_profile import (
    CustomerPersonalBooksRecoProfile,
    CustomerRecoProfileEmbeddingTextBuilder,
)


def _event(book_id: int, weight: float, event_type: CustomerEventENUM):
    return SimpleNamespace(
        book_id=book_id,
        category_id=book_id + 10,
        author_id=book_id + 20,
        weight=weight,
        created_at=datetime.now(timezone.utc),
        event_type=event_type,
    )


def _service(events, weights):
    return CustomerPersonalBooksRecoProfile(
        embedder=Mock(embed=AsyncMock(return_value=[1.0, 0.0])),
        user_profile_cache=Mock(
            get_profile=AsyncMock(return_value=None),
            get_vector=AsyncMock(return_value=None),
            set_profile=AsyncMock(),
            set_vector=AsyncMock(),
            remove_vector=AsyncMock(),
        ),
        user_event_repository=Mock(
            get_list_by_customer_id_by_new=AsyncMock(return_value=events),
            get_weights_by_book=AsyncMock(return_value=[
                SimpleNamespace(book_id=book_id, total_weight=weight)
                for book_id, weight in weights.items()
            ]),
        ),
        book_repository=Mock(
            get_descriptions_by_ids=AsyncMock(return_value=["Положительное описание"]),
        ),
        book_author_repository=Mock(get_by_ids=AsyncMock(return_value=[])),
        book_category_repository=Mock(get_by_ids=AsyncMock(return_value=[])),
        schedule_publisher=Mock(update_customer_reco_profile=AsyncMock()),
        user_reco_profile_qdrant_repo=Mock(
            get=AsyncMock(return_value=[]),
            save=AsyncMock(),
            remove=AsyncMock(),
        ),
        books_qdrant_repo=Mock(get=AsyncMock(return_value=[
            SimpleNamespace(id=1, vector=[1.0, 0.0]),
        ])),
        user_profile_update_process=Mock(create_pending=AsyncMock(return_value=True)),
        user_reco_embed_text=CustomerRecoProfileEmbeddingTextBuilder(),
    )


@pytest.mark.asyncio
async def test_profile_splits_low_ratings_and_keeps_only_positive_books_in_embedding():
    service = _service(
        events=[
            _event(1, -0.75, CustomerEventENUM.RATING),
            _event(1, 3.0, CustomerEventENUM.PURCHASE),
            _event(2, 0.5, CustomerEventENUM.VIEW),
            _event(2, -1.5, CustomerEventENUM.RATING),
            _event(3, 0.0, CustomerEventENUM.RATING),
        ],
        weights={1: 2.25, 2: -1.0, 3: 0.0},
    )

    await service._update_profile(user_id=42)

    _, cached = service.user_profile_cache.set_profile.await_args.args
    assert cached["positive_book_weights"] == {1: 2.25}
    assert cached["negative_rating_scores"] == {1: 0.5, 2: 1.0}
    assert cached["top_categories"] == [11]
    assert cached["top_authors"] == [21]
    service.books_qdrant_repo.get.assert_awaited_once_with(point_ids=[1], with_vectors=True)
    service.book_repository.get_descriptions_by_ids.assert_awaited_once_with(book_ids=[1], limit=5)

    (point,) = service.user_reco_profile_qdrant_repo.save.await_args.args
    assert point.vector == pytest.approx([1.0, 0.0])
    assert point.payload["profile_version"] == RECO_PROFILE_VERSION

    service.user_profile_cache.get_profile.return_value = json.loads(json.dumps(cached))
    service.user_profile_cache.get_vector.return_value = point.vector
    cached_profile = await service.get(user_id=42)
    assert cached_profile.negative_rating_scores == {1: 0.5, 2: 1.0}
    assert cached_profile.positive_book_weights == {1: 2.25}
    assert cached_profile.vector == point.vector


@pytest.mark.asyncio
async def test_profile_with_only_low_ratings_discards_existing_vector():
    service = _service(
        events=[_event(2, -1.5, CustomerEventENUM.RATING)],
        weights={2: -1.5},
    )
    service.user_profile_cache.get_vector.return_value = [0.0, 1.0]

    profile = await service.get(user_id=42)
    await service._update_profile(user_id=42)

    assert profile.vector is None
    assert profile.top_categories == []
    assert profile.negative_rating_scores == {2: 1.0}
    service.user_profile_cache.get_vector.assert_not_awaited()
    service.books_qdrant_repo.get.assert_not_awaited()
    service._embedder.embed.assert_not_awaited()
    service.user_reco_profile_qdrant_repo.remove.assert_awaited_once_with(42)
    service.user_profile_cache.remove_vector.assert_awaited_once_with(42)


@pytest.mark.asyncio
async def test_profile_rebuilds_legacy_qdrant_vector_on_demand():
    service = _service(
        events=[_event(1, 3.0, CustomerEventENUM.PURCHASE)],
        weights={1: 3.0},
    )
    service.user_reco_profile_qdrant_repo.get.return_value = [
        SimpleNamespace(vector=[0.0, 1.0], payload={"top_categories": [11]}),
    ]

    profile = await service.get(user_id=42)

    assert profile.vector is None
    service._schedule_publisher.update_customer_reco_profile.assert_awaited_once_with(42)
    service.user_profile_cache.set_vector.assert_not_awaited()
