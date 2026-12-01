import base64
import json
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, patch

import pytest
from qdrant_client.models import ScoredPoint

from app.product.dto.book.main_reco import (
    BookBlenderSlotsDTO,
    BookMainRecoCursorDTO,
    BookPersonalizedRecoStatusDTO,
    _sign,
)
from app.product.exception.book.invalid_reco_cursor import InvalidRecoCursorEXC
from types import SimpleNamespace

from app.product.service.infrastructure.query_handlers.book.main_reco import (
    SLOT_COUNTS,
    BookColdCandidatesProvider,
    BookMainRecoBlender,
    BookPersonalizedReco,
    BooksMainRecommendationsQH,
    ColdCandidateDTO,
    FeedSlot,
    _diversified_pick,
    _recommendation_reason,
    _weighted_sample,
)
from app.product.dto.book.reco_feedback import BookRecoFeedbackDTO
from app.user.dto.customer.reco_profile import CustomerRecoProfileDTO

FAKE_SECRET = "test-secret-key"


def _settings_mock():
    settings = Mock()
    settings.app.secret_key = FAKE_SECRET
    return settings


def test_vector_recommendations_boost_current_explicit_interests():
    profile = CustomerRecoProfileDTO(
        user_id=1, top_categories=[3], top_authors=[], category_scores={},
        author_scores={}, recent_searches=[], interacted_books=[1], vector=[1.0],
    )
    points = [
        ScoredPoint(id=1, version=0, score=0.79, payload={"category_id": 1}),
        ScoredPoint(id=2, version=0, score=0.79, payload={"category_id": 2}),
        ScoredPoint(id=3, version=0, score=0.77, payload={"category_id": 3}),
    ]

    def rerank(interests):
        return BookPersonalizedReco._rerank(
            points, replace(profile, selected_category_ids=interests),
        )

    assert [point.id for point in rerank([])] == [3, 1, 2]
    assert [point.id for point in rerank([1, 4])] == [1, 3, 2]
    assert [point.id for point in rerank([2, 4])] == [2, 3, 1]
    assert rerank([1, 4])[0].score == pytest.approx(0.79 * 1.15)


@pytest.fixture(autouse=True)
def patch_settings():
    with patch(
        "app.product.dto.book.main_reco.get_settings",
        return_value=_settings_mock(),
    ):
        yield


# --- cursor ---

def _make_cursor(**overrides) -> BookMainRecoCursorDTO:
    defaults = dict(
        session_id="a" * 32,
        seed=12345,
        page=3,
        personalized_mode="collaborative",
        personalized_offset=40,
        collaborative_offset=16,
        popular_last_score=0.5,
        popular_last_book_id=77,
        new_last=(2026, 100),
        exploration_last_random_key=999,
    )
    defaults.update(overrides)
    return BookMainRecoCursorDTO(**defaults)


def test_cursor_roundtrip():
    cursor = _make_cursor()
    decoded = BookMainRecoCursorDTO.decode(cursor.encode())
    assert decoded == cursor


def test_cursor_roundtrip_with_nones():
    cursor = BookMainRecoCursorDTO.initial(seed=1, session_id="s")
    decoded = BookMainRecoCursorDTO.decode(cursor.encode())
    assert decoded == cursor


def test_cursor_roundtrip_with_unknown_publication_year():
    cursor = _make_cursor(new_last=(None, 100))
    assert BookMainRecoCursorDTO.decode(cursor.encode()) == cursor


def test_cursor_decodes_legacy_new_source_position():
    cursor = _make_cursor()
    payload, _ = cursor.encode().rsplit(".", 1)
    data = json.loads(base64.urlsafe_b64decode(payload))
    data["nl"] = data.pop("nk")[1]
    legacy_payload = base64.urlsafe_b64encode(json.dumps(data).encode()).decode()

    decoded = BookMainRecoCursorDTO.decode(f"{legacy_payload}.{_sign(legacy_payload.encode())}")
    assert decoded == replace(cursor, new_last=None)


@pytest.mark.parametrize(
    "token",
    [
        "",
        "garbage",
        "not-base64.deadbeef",
        base64.urlsafe_b64encode(b"{}").decode(),  # без подписи
    ],
)
def test_cursor_decode_garbage_raises_400(token):
    with pytest.raises(InvalidRecoCursorEXC):
        BookMainRecoCursorDTO.decode(token)


def test_cursor_decode_tampered_payload_raises():
    token = _make_cursor().encode()
    payload, signature = token.rsplit(".", 1)

    data = json.loads(base64.urlsafe_b64decode(payload.encode()))
    data["p"] = 0  # подменяем страницу
    tampered_payload = base64.urlsafe_b64encode(
        json.dumps(data, separators=(",", ":")).encode()
    ).decode()

    with pytest.raises(InvalidRecoCursorEXC):
        BookMainRecoCursorDTO.decode(f"{tampered_payload}.{signature}")


def test_cursor_decode_invalid_fields_raises():
    cursor = _make_cursor(page=-1)
    with pytest.raises(InvalidRecoCursorEXC):
        BookMainRecoCursorDTO.decode(cursor.encode())


# --- _weighted_sample ---

def test_weighted_sample_deterministic_and_unique():
    items = list(range(100))
    weights = [float(i + 1) for i in items]

    first = _weighted_sample(items, weights, limit=10, seed=42, key_fn=lambda x: x)
    second = _weighted_sample(items, weights, limit=10, seed=42, key_fn=lambda x: x)

    assert first == second
    assert len(first) == 10
    assert len(set(first)) == 10


def test_weighted_sample_pool_exhausted_falls_back_to_order():
    items = [1, 2, 3]
    result = _weighted_sample(
        items, [1.0, 1.0, 1.0], limit=10, seed=1, key_fn=lambda x: x
    )
    assert sorted(result) == items


def test_weighted_sample_zero_weights():
    items = [1, 2, 3, 4]
    result = _weighted_sample(
        items, [0.0] * 4, limit=2, seed=7, key_fn=lambda x: x
    )
    assert len(result) == 2


# --- cold candidates ---

def _row(id, rating=None, *, total_ratings=None, sum_ratings=None, total_sales=None, issue_year=None):
    return SimpleNamespace(
        id=id,
        category_id=1,
        author_id=1,
        rating=rating,
        total_ratings=total_ratings,
        sum_ratings=sum_ratings,
        total_sales=total_sales,
        issue_year=issue_year,
    )


def test_score_bayes_many_votes_beat_single_five_star():
    rows = [
        _row(1, rating=5.0, total_ratings=1, sum_ratings=5),
        _row(2, rating=4.8, total_ratings=100, sum_ratings=480),
        _row(3, rating=3.2, total_ratings=50, sum_ratings=160),
        _row(4, rating=3.5, total_ratings=50, sum_ratings=175),
        _row(5, rating=3.6, total_ratings=50, sum_ratings=180),
        _row(6, rating=3.9, total_ratings=50, sum_ratings=195),
    ]

    scored = {c.id: c for c in BookColdCandidatesProvider._score(rows)}

    # Среднее рейтингов равно 4.0, вес сглаживания — 10 голосов.
    single_vote_quality = (10 * 4.0 + 5.0) / 11
    many_votes_quality = (10 * 4.0 + 480.0) / 110
    assert scored[2].quality == pytest.approx(1.0)
    assert scored[1].quality == pytest.approx(single_vote_quality / many_votes_quality)


def test_score_handles_nulls_and_normalizes():
    rows = [
        _row(1),
        _row(2, rating=4.0, total_ratings=10, sum_ratings=40, total_sales=500),
    ]

    scored = BookColdCandidatesProvider._score(rows)

    for c in scored:
        assert 0.0 <= c.quality <= 1.0
        assert 0.0 <= c.sales <= 1.0
        assert 0.0 <= c.freshness <= 1.0


def test_score_freshness_uses_publication_year_and_treats_ties_equally():
    rows = [
        _row(1, issue_year=2026),
        _row(2, issue_year=2026),
        _row(100, issue_year=1985),
        _row(101),
    ]
    scored = {c.id: c for c in BookColdCandidatesProvider._score(rows)}
    assert scored[1].freshness == scored[2].freshness == 1
    assert scored[100].freshness == scored[101].freshness == 0


def test_cold_weights_do_not_collapse_to_freshness():
    """
        Каталог без рейтингов и продаж: перекос по новизне
        должен быть ограничен, иначе фид заливает последней
        добавленной категорией.
    """
    from app.product.service.infrastructure.query_handlers.book.main_reco import (
        _cold_quality_weight,
        _cold_sales_weight,
    )

    oldest = ColdCandidateDTO(
        id=1, category_id=1, author_id=1,
        quality=0.0, sales=0.0, freshness=0.0,
    )
    newest = ColdCandidateDTO(
        id=2, category_id=2, author_id=2,
        quality=0.0, sales=0.0, freshness=1.0,
    )

    for weight_fn in (_cold_quality_weight, _cold_sales_weight):
        ratio = weight_fn(newest) / weight_fn(oldest)
        assert ratio <= 2.0


def test_diversified_pick_respects_category_cap():
    candidates = [
        ColdCandidateDTO(
            id=i,
            category_id=7,  # все из одной категории
            author_id=i,
            quality=1.0,
            sales=1.0,
            freshness=0.5,
        )
        for i in range(30)
    ]
    # плюс альтернативные категории
    candidates += [
        ColdCandidateDTO(
            id=100 + i,
            category_id=8 + i,
            author_id=100 + i,
            quality=0.5,
            sales=0.5,
            freshness=0.5,
        )
        for i in range(10)
    ]

    weights = [1.0] * len(candidates)
    result = _diversified_pick(candidates, weights, limit=8, seed=1)

    by_id = {c.id: c for c in candidates}
    from_cat_7 = sum(1 for bid in result if by_id[bid].category_id == 7)

    assert len(result) == 8
    assert from_cat_7 <= 2


def test_diversified_pick_fills_when_caps_too_strict():
    # Все из одной категории/автора — капы невыполнимы, но страница заполняется
    candidates = [
        ColdCandidateDTO(
            id=i, category_id=1, author_id=1,
            quality=1.0, sales=1.0, freshness=0.5,
        )
        for i in range(20)
    ]

    result = _diversified_pick(candidates, [1.0] * 20, limit=8, seed=2)

    assert len(result) == 8
    assert len(set(result)) == 8


# --- blender ---

def test_blender_full_sources_respects_slot_counts():
    slots = BookBlenderSlotsDTO(
        personalized=list(range(100, 110)),
        popular=list(range(200, 206)),
        new=list(range(300, 306)),
        exploration=list(range(400, 402)),
    )

    result = BookMainRecoBlender().mix(slots, seed=42, page=0)

    assert len(result) == 20
    assert len({pick.book_id for pick in result}) == len(result)
    expected = {
        FeedSlot.PERSONALIZED: (100, 9),
        FeedSlot.POPULAR: (200, 4),
        FeedSlot.NEW: (300, 5),
        FeedSlot.EXPLORATION: (400, 2),
    }
    for source, (start, count) in expected.items():
        picks = [pick for pick in result if pick.source is source]
        assert len(picks) == count
        assert all(start <= pick.book_id < start + 100 for pick in picks)


def test_blender_exhausted_source_uses_fallback_chain():
    slots = BookBlenderSlotsDTO(
        personalized=[],
        popular=list(range(200, 220)),
        new=[],
        exploration=[],
    )

    result = BookMainRecoBlender().mix(slots, seed=1, page=2)

    assert len(result) == sum(SLOT_COUNTS.values())
    assert all(200 <= pick.book_id < 220 and pick.source is FeedSlot.POPULAR for pick in result)


def test_blender_dedupes_across_sources():
    slots = BookBlenderSlotsDTO(
        personalized=[1, 2, 3],
        popular=[1, 2, 3],
        new=[1, 2, 3],
        exploration=[1, 2, 3],
    )

    result = BookMainRecoBlender().mix(slots, seed=5, page=0)

    assert sorted(pick.book_id for pick in result) == [1, 2, 3]


@pytest.mark.parametrize(
    ("source", "issue_year", "category_id", "has_stats", "sales", "expected"),
    [
        (FeedSlot.NEW, 2026, 1, False, 0, "new_read_category"),
        (FeedSlot.NEW, 1985, 1, False, 0, "store_selection"),
        (FeedSlot.NEW, None, 1, False, 0, "store_selection"),
        (FeedSlot.NEW, 2027, 1, False, 0, "store_selection"),
        (FeedSlot.NEW, 2026, 2, False, 0, "new_selected_category"),
        (FeedSlot.NEW, 2026, 3, False, 0, "new"),
        (FeedSlot.POPULAR, 2026, 1, True, 0, "popular"),
        (FeedSlot.POPULAR, 2026, 1, False, 3, "popular"),
        (FeedSlot.POPULAR, 2026, 1, False, 0, "store_selection"),
        (FeedSlot.PERSONALIZED, 2026, 2, False, 0, "personalized"),
        (FeedSlot.PERSONALIZED, 2026, 3, False, 0, "store_selection"),
        (FeedSlot.EXPLORATION, 2026, 1, False, 0, "exploration"),
    ],
)
def test_reason_uses_actual_source_and_available_evidence(
    source, issue_year, category_id, has_stats, sales, expected,
):
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    book = SimpleNamespace(
        category_id=category_id, total_sales=sales, issue_year=issue_year, created_at=now,
    )
    assert _recommendation_reason(
        book,
        source,
        now=now,
        reading_categories={1},
        selected_categories={1, 2},
        has_vector=False,
        used_popularity_stats=has_stats,
    ) == expected


def test_feedback_lowers_vector_weights_and_removing_it_restores_them():
    profile = CustomerRecoProfileDTO(
        user_id=1, top_categories=[], top_authors=[], category_scores={},
        author_scores={}, recent_searches=[], interacted_books=[], vector=[1.0],
    )
    points = [
        ScoredPoint(id=1, version=0, score=0.8, payload={"author_id": 1, "category_id": 1}),
        ScoredPoint(id=2, version=0, score=0.8, payload={"author_id": 2, "category_id": 1}),
        ScoredPoint(id=3, version=0, score=0.8, payload={"author_id": 1, "category_id": 2}),
        ScoredPoint(id=4, version=0, score=0.8, payload={"author_id": 2, "category_id": 2}),
    ]
    feedback = BookRecoFeedbackDTO(frozenset({5, 6}), frozenset({1}), frozenset({1}))
    ranked = BookPersonalizedReco._rerank(points, profile, feedback=feedback)
    assert [point.id for point in ranked] == [4, 2, 3, 1]
    assert [point.score for point in ranked] == pytest.approx(
        [0.8, 0.8 * 0.9, 0.8 * 0.75, 0.8 * 0.75 * 0.9]
    )
    assert [point.score for point in BookPersonalizedReco._rerank(points, profile)] == [0.8] * 4


@pytest.mark.asyncio
@pytest.mark.parametrize("new_exclusion", ["feedback", "purchase"])
async def test_current_exclusions_apply_to_a_reused_feed_cursor(new_exclusion):
    profile = CustomerRecoProfileDTO(
        user_id=1, top_categories=[9], top_authors=[], category_scores={"9": 0.5},
        author_scores={}, recent_searches=[], interacted_books=[],
    )
    now = datetime.now(timezone.utc)
    books = {i: SimpleNamespace(id=i, category_id=9, issue_year=now.year) for i in (7, 8)}
    feedback = Mock(for_customer=AsyncMock(side_effect=[
        BookRecoFeedbackDTO(),
        BookRecoFeedbackDTO(hidden_ids=frozenset({7} if new_exclusion == "feedback" else ())),
    ]))
    repo = Mock(
        get_purchased_ids_for_customer=AsyncMock(side_effect=[
            set(), {7} if new_exclusion == "purchase" else set(),
        ]),
        get_preview_by_ids=AsyncMock(side_effect=lambda ids: [books[i] for i in ids if i in books]),
    )
    seen = Mock(
        ensure_new_session_allowed=AsyncMock(),
        new_session_id=Mock(return_value="feed-session"),
        get=AsyncMock(return_value=[9]),
        add=AsyncMock(),
    )
    personalized = Mock(get=AsyncMock(return_value=([], BookPersonalizedRecoStatusDTO("vector", 0, 0))))
    popular = Mock(get=AsyncMock(return_value=([], None, False)))
    new = Mock(get=AsyncMock(return_value=([7, 8, 10], (now.year, 10))))
    exploration = Mock(get=AsyncMock(return_value=([], None)))
    qh = BooksMainRecommendationsQH(
        user_reco_profile=Mock(get=AsyncMock(return_value=profile)),
        customer_interests=Mock(get=AsyncMock(return_value=(False, []))),
        feedback=feedback,
        book_repository=repo,
        book_reco_session=seen,
        impressions=Mock(get_recent_book_ids=AsyncMock(side_effect=[set(), {7}])),
        personalized=personalized,
        popular=popular,
        new=new,
        exploration=exploration,
        blender=BookMainRecoBlender(),
    )

    first_page = await qh.for_customer(1)
    assert {item.book.id for item in first_page.books} == {7, 8}
    assert {item.reason for item in first_page.books} == {"new_read_category"}
    assert first_page.page == 1
    assert personalized.get.await_args.args[5] == set()
    second_page = await qh.for_customer(1, first_page.next_cursor)
    assert [item.book.id for item in second_page.books] == [8]
    assert second_page.page == 2
    assert personalized.get.await_args.args[5] == {7}
    assert new.get.await_args.args[4] == {7}
    assert [call.args for call in seen.add.await_args_list] == [
        ("feed-session", [item.book.id for item in first_page.books]),
        ("feed-session", [8]),
    ]
    seen.ensure_new_session_allowed.assert_awaited_once_with(1)
    seen.get.assert_awaited_once_with("feed-session")
    assert repo.get_purchased_ids_for_customer.await_count == 2
    expected_excluded_ids = {7, 9} if new_exclusion == "purchase" else {9}
    for source, excluded_arg in ((personalized, 4), (popular, 2), (new, 3), (exploration, 2)):
        assert set(source.get.await_args.args[excluded_arg]) == expected_excluded_ids


def test_blender_deterministic_by_seed_and_page():
    slots = BookBlenderSlotsDTO(
        personalized=list(range(8)),
        popular=list(range(10, 16)),
        new=list(range(20, 24)),
        exploration=list(range(30, 32)),
    )

    blender = BookMainRecoBlender()
    assert blender.mix(slots, seed=9, page=1) == blender.mix(slots, seed=9, page=1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "percent,user_id,has_interests,variant,targeted",
    [
        (50, 1, True, "treatment", True),
        (50, 3, True, "control", False),
        (50, 1, False, None, False),
        (0, 1, True, None, False),
        (100, 3, True, None, True),
    ],
)
async def test_exploration_experiment_reserves_actual_discovery_books(
    percent, user_id, has_interests, variant, targeted,
):
    profile = CustomerRecoProfileDTO(
        user_id=user_id, top_categories=[], top_authors=[], category_scores={},
        author_scores={}, recent_searches=[], interacted_books=[],
    )
    now = datetime.now(timezone.utc)
    books = {
        i: SimpleNamespace(id=i, category_id=9, issue_year=now.year, total_sales=1)
        for i in (7, 8, 9)
    }
    discovery_kinds = {7: "new_author", 8: "outside_interests"}
    exploration = Mock(
        get=AsyncMock(return_value=([7, 8], 321)),
        get_targeted=AsyncMock(return_value=(discovery_kinds, None)),
    )
    qh = BooksMainRecommendationsQH(
        user_reco_profile=Mock(get=AsyncMock(return_value=profile)),
        customer_interests=Mock(get=AsyncMock(return_value=(False, [9] if has_interests else []))),
        feedback=Mock(for_customer=AsyncMock(return_value=BookRecoFeedbackDTO())),
        book_repository=Mock(
            get_purchased_ids_for_customer=AsyncMock(return_value=set()),
            get_preview_by_ids=AsyncMock(side_effect=lambda ids: [books[i] for i in ids]),
        ),
        book_reco_session=Mock(
            ensure_new_session_allowed=AsyncMock(),
            new_session_id=Mock(return_value="discovery-session"),
            add=AsyncMock(),
        ),
        impressions=Mock(get_recent_book_ids=AsyncMock(return_value=set())),
        personalized=Mock(get=AsyncMock(
            return_value=([7], BookPersonalizedRecoStatusDTO("vector", 0, 0)),
        )),
        popular=Mock(get=AsyncMock(return_value=([8], None, False))),
        new=Mock(get=AsyncMock(return_value=([9], (now.year, 9)))),
        exploration=exploration,
        blender=BookMainRecoBlender(),
        discovery_treatment_percent=percent,
    )

    page = await qh.for_customer(user_id)
    assert page.exploration_variant == variant
    assert page.session_id == "discovery-session"
    assert {item.book.id for item in page.books} == {7, 8, 9}
    if targeted:
        exploration.get.assert_not_awaited()
        exploration.get_targeted.assert_awaited_once()
    else:
        exploration.get.assert_awaited_once()
        exploration.get_targeted.assert_not_awaited()

    if variant or targeted:
        actual = {item.book.id: item.exploration_kind for item in page.books if item.exploration_kind}
        assert actual == (discovery_kinds if targeted else {7: "random", 8: "random"})
        assert {item.reason for item in page.books if item.exploration_kind} == {"exploration"}
        assert {item.source for item in page.books if item.exploration_kind} == {FeedSlot.EXPLORATION}
