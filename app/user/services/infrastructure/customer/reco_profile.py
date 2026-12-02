import json
import logging
import math
import numpy as np
from collections import defaultdict
from dataclasses import asdict, replace
from datetime import datetime, timezone
from heapq import nlargest
from qdrant_client.common.client_exceptions import QdrantException
from qdrant_client.http.exceptions import ApiException

from app.user.db.postgres.models import CustomerEventENUM
from app.user.db.postgres.repositories.sqlalchemy.customer_event import (
    CustomerEventSQLAlchemyREPO,
)
from app.user.db.qdrant.repositories.customer.reco_profile import CustomerRecoProfileQdrantREPO
from app.user.dto.customer.reco_profile import CustomerRecoProfileDTO
from app.user.dto.customer.qdrant_reco_profile_payload import CustomerRecoProfileQdrantPayloadDTO
from app.user.services.infrastructure.taskiq.schedules.customer.base import ICustomerSchedulesPublisher
from app.core.config.user.customer.personal_book_reco import (
    MAX_INTERACTED_BOOKS_FOR_VECTOR,
    RECO_PROFILE_VERSION,
    VECTOR_FLAG_TTL,
    VECTOR_LOCK_TTL,
)
from app.product.db.postgres.repositories.sqlalchemy.author import (
    BookAuthorSQLAlchemyREPO,
)
from app.product.db.postgres.repositories.sqlalchemy.book import (
    BookSQLAlchemyREPO,
)
from app.product.db.postgres.repositories.sqlalchemy.category import (
    BookCategorySQLAlchemyREPO,
)
from app.product.db.qdrant.repositories.books import BooksQdrantREPO
from app.shared.dto.qdrant_point import QdrantPointDTO
from app.shared.service.infrastructure.base import json_to_dict
from app.shared.service.infrastructure.ollama.embedder import OllamaEmbedder
from app.shared.service.infrastructure.redis.clients import RedisClient

logger = logging.getLogger(__name__)

PROFILE_TTL = 3600

DECAY_DAYS = 30
TOP_CATEGORIES_LIMIT = 5
TOP_AUTHORS_LIMIT = 5
SEARCH_HISTORY_LIMIT = 10
NEGATIVE_RATING_BOOKS_LIMIT = 10
MAX_NEGATIVE_RATING_WEIGHT = 1.5

VECTOR_WEIGHT_BOOKS = 0.7
VECTOR_WEIGHT_PROFILE = 0.3


class CustomerRecoKeys:
    @staticmethod
    def pending(user_id: int) -> str:
        return f"user_reco:{user_id}:pending"

    @staticmethod
    def lock(user_id: int) -> str:
        return f"user_reco:{user_id}:lock"

    @staticmethod
    def version(user_id: int) -> str:
        return f"user_reco:{user_id}:version"


class CustomerRecoProfileEmbeddingTextBuilder:
    def execute(self, profile: CustomerRecoProfileQdrantPayloadDTO) -> str:
        parts = []

        if profile.top_authors:
            parts.append("Авторы: " + ", ".join(profile.top_authors))

        if profile.top_categories:
            parts.append("Категории: " + ", ".join(profile.top_categories))

        if profile.recent_searches:
            parts.append("Поиски: " + ", ".join(profile.recent_searches))

        if profile.descriptions:
            parts.append("Темы книг: " + " | ".join(profile.descriptions))

        return ". ".join(parts)


class CustomerProfileUpdateProcess:
    def __init__(
        self,
        redis: RedisClient,
    ):
        self._redis = redis

    async def acquire_lock(
        self,
        user_id: int,
    ) -> bool:
        return await self._redis.string.add(
            CustomerRecoKeys.lock(user_id),
            1,
            ex=VECTOR_LOCK_TTL,
            nx=True,
        )

    async def release_lock(
        self,
        user_id: int,
    ) -> None:
        await self._redis.key.remove(
            CustomerRecoKeys.lock(user_id)
        )

    async def has_pending(
        self,
        user_id: int,
    ) -> bool:
        return await self._redis.key.exists(
            CustomerRecoKeys.pending(user_id)
        )

    async def create_pending(
        self,
        user_id: int,
    ) -> bool:
        return await self._redis.string.add(
            CustomerRecoKeys.pending(user_id),
            1,
            ex=VECTOR_FLAG_TTL,
            nx=True,
        )

    async def remove_pending(
        self,
        user_id: int,
    ) -> None:
        await self._redis.key.remove(
            CustomerRecoKeys.pending(user_id)
        )

    async def get_version(
        self,
        user_id: int,
    ) -> int:
        value = await self._redis.string.get(
            CustomerRecoKeys.version(user_id)
        )

        return int(value or 0)

    async def increment_version(
        self,
        user_id: int,
    ) -> int:
        return await self._redis.string.incr(
            CustomerRecoKeys.version(user_id)
        )


class CustomerPersonalBooksRecoProfileCache:
    def __init__(self, redis: RedisClient):
        self._redis = redis

    @staticmethod
    def _profile_key(user_id: int) -> str:
        return f"user_reco_profile:v{RECO_PROFILE_VERSION}:{user_id}"

    @staticmethod
    def _vector_key(user_id: int) -> str:
        return f"user_reco_vector:v{RECO_PROFILE_VERSION}:{user_id}"

    async def get_profile(
        self,
        user_id: int,
    ) -> dict | None:
        raw = await self._redis.string.get(
            self._profile_key(user_id)
        )

        return json_to_dict(raw) if raw else None

    async def set_profile(
        self,
        user_id: int,
        profile: dict,
    ) -> None:
        await self._redis.string.add(
            self._profile_key(user_id),
            profile,
            ex=PROFILE_TTL,
        )

    async def get_vector(
        self,
        user_id: int,
    ) -> list[float] | None:
        raw = await self._redis.string.get(
            self._vector_key(user_id)
        )

        if not raw:
            return None

        return json.loads(raw)

    async def set_vector(
        self,
        user_id: int,
        vector: list[float],
    ) -> None:
        await self._redis.string.add(
            self._vector_key(user_id),
            json.dumps(vector),
            ex=PROFILE_TTL,
        )

    async def invalidate(
        self,
        user_id: int,
    ) -> None:
        await self._redis.key.remove(
            self._profile_key(user_id),
            self._vector_key(user_id),
        )

    async def remove_vector(self, user_id: int) -> None:
        await self._redis.key.remove(self._vector_key(user_id))


class CustomerPersonalBooksRecoProfile:
    def __init__(
        self,
        embedder: OllamaEmbedder,
        user_profile_cache: CustomerPersonalBooksRecoProfileCache,
        user_event_repository: CustomerEventSQLAlchemyREPO,
        book_repository: BookSQLAlchemyREPO,
        book_author_repository: BookAuthorSQLAlchemyREPO,
        book_category_repository: BookCategorySQLAlchemyREPO,
        schedule_publisher: ICustomerSchedulesPublisher,
        user_reco_profile_qdrant_repo: CustomerRecoProfileQdrantREPO,
        books_qdrant_repo: BooksQdrantREPO,
        user_profile_update_process: CustomerProfileUpdateProcess,
        user_reco_embed_text: CustomerRecoProfileEmbeddingTextBuilder,
    ):
        self._embedder = embedder
        self._schedule_publisher = schedule_publisher
        self.user_reco_embed_text = user_reco_embed_text
        self.user_profile_cache = user_profile_cache
        self.user_event_repository = user_event_repository
        self.book_repository = book_repository
        self.book_author_repository = book_author_repository
        self.book_category_repository = book_category_repository
        self.user_reco_profile_qdrant_repo = user_reco_profile_qdrant_repo
        self.books_qdrant_repo = books_qdrant_repo
        self.user_profile_update_process = user_profile_update_process

    async def get(self, user_id: int) -> CustomerRecoProfileDTO:
        profile = await self._get_profile(user_id)
        if not profile.positive_book_weights:
            return profile

        vector = await self.user_profile_cache.get_vector(user_id)
        if vector is not None:
            return replace(profile, vector=vector)

        try:
            points = await self.user_reco_profile_qdrant_repo.get(
                point_ids=[user_id],
                with_vectors=True,
            )
        except (ApiException, QdrantException, json.JSONDecodeError) as error:
            logger.warning(
                "Could not read recommendation vector from Qdrant (%s). Using profile without vector",
                type(error).__name__,
            )
            return profile

        if not points:
            return profile

        point = points[0]
        if (point.payload or {}).get("profile_version") != RECO_PROFILE_VERSION:
            if await self.user_profile_update_process.create_pending(user_id):
                try:
                    await self._schedule_publisher.update_customer_reco_profile(user_id)
                except Exception:
                    await self.user_profile_update_process.remove_pending(user_id)
                    logger.exception("Failed to schedule recommendation vector rebuild")
            return profile

        if point.vector:
            await self.user_profile_cache.set_vector(user_id, point.vector)

        return replace(profile, vector=point.vector)

    async def _get_profile(self, user_id: int, *, use_cache: bool = True) -> CustomerRecoProfileDTO:
        cached_profile = await self.user_profile_cache.get_profile(user_id) if use_cache else None
        if cached_profile:
            for field in (
                "category_scores", "author_scores", "positive_book_weights", "negative_rating_scores",
            ):
                cached_profile[field] = {
                    int(key): score for key, score in cached_profile[field].items()
                }
            return CustomerRecoProfileDTO(**cached_profile)

        user_events = await self.user_event_repository.get_list_by_customer_id_by_new(
            user_id=user_id,
        )
        interacted_books = list(dict.fromkeys(
            event.book_id for event in user_events if event.book_id is not None
        ))

        book_weights = []
        if interacted_books:
            book_weights = await self.user_event_repository.get_weights_by_book(
                user_id=user_id, book_ids=interacted_books,
            )
        positive_book_weights = {
            row.book_id: min(float(row.total_weight), 3.0)
            for row in book_weights
            if row.total_weight > 0
        }

        category_scores: dict[int, float] = defaultdict(float)
        author_scores: dict[int, float] = defaultdict(float)
        negative_rating_scores: dict[int, float] = {}
        recent_searches: list[str] = []
        now = datetime.now(timezone.utc)

        for event in user_events:
            age_days = max((now - event.created_at).days, 0)
            decay = math.exp(-age_days / DECAY_DAYS)
            weighted_score = event.weight * decay
            book_id = event.book_id

            if event.event_type == CustomerEventENUM.SEARCH:
                query = event.metada.get("query")
                if query and query not in recent_searches:
                    recent_searches.append(query)

            if (
                event.event_type == CustomerEventENUM.RATING
                and event.weight < 0
                and book_id is not None
                and (book_id in negative_rating_scores or len(negative_rating_scores) < NEGATIVE_RATING_BOOKS_LIMIT)
            ):
                severity = min(-event.weight / MAX_NEGATIVE_RATING_WEIGHT, 1.0) * decay
                negative_rating_scores[book_id] = max(
                    negative_rating_scores.get(book_id, 0.0), severity,
                )

            if weighted_score <= 0 or (book_id is not None and book_id not in positive_book_weights):
                continue
            if event.category_id is not None:
                category_scores[event.category_id] += weighted_score
            if event.author_id is not None:
                author_scores[event.author_id] += weighted_score

        profile = CustomerRecoProfileDTO(
            user_id=user_id,
            top_categories=nlargest(TOP_CATEGORIES_LIMIT, category_scores, key=category_scores.get),
            top_authors=nlargest(TOP_AUTHORS_LIMIT, author_scores, key=author_scores.get),
            category_scores=dict(category_scores),
            author_scores=dict(author_scores),
            recent_searches=recent_searches[:SEARCH_HISTORY_LIMIT],
            interacted_books=interacted_books,
            positive_book_weights=positive_book_weights,
            negative_rating_scores=negative_rating_scores,
        )
        await self.user_profile_cache.set_profile(user_id, asdict(profile))
        return profile

    async def _update_profile(self, user_id: int, *, use_cache: bool = True) -> None:
        profile = await self._get_profile(user_id, use_cache=use_cache)
        weights_map = profile.positive_book_weights
        positive_book_ids = [
            book_id for book_id in profile.interacted_books if book_id in weights_map
        ][:MAX_INTERACTED_BOOKS_FOR_VECTOR]

        vectors = []
        weights = []

        if positive_book_ids:
            book_points = await self.books_qdrant_repo.get(
                point_ids=positive_book_ids,
                with_vectors=True,
            )
            for point in book_points:
                if point.vector:
                    vectors.append(point.vector)
                    weights.append(weights_map[point.id])

        if not vectors:
            await self.user_reco_profile_qdrant_repo.remove(user_id)
            await self.user_profile_cache.remove_vector(user_id)
            return

        vectors_np = np.array(vectors, dtype=np.float32)
        weights_np = np.array(weights, dtype=np.float32)

        avg_vector = np.average(
            vectors_np,
            axis=0,
            weights=weights_np,
        )

        authors = await self.book_author_repository.get_by_ids(
            author_ids=profile.top_authors
        )

        author_names = {
            row.id: row.name
            for row in authors
        }

        categories = await self.book_category_repository.get_by_ids(
            category_ids=profile.top_categories
        )

        category_names = {
            category.id: category.title
            for category in categories
        }

        book_db_descriptions = (
            await self.book_repository.get_descriptions_by_ids(
                book_ids=positive_book_ids,
                limit=5,
            )
        )

        books_descriptions = [
            desc[:300]
            for desc in book_db_descriptions
            if desc
        ]

        user_recot_profile_payload = CustomerRecoProfileQdrantPayloadDTO(
            top_authors=[
                author_names.get(a, str(a))
                for a in profile.top_authors
            ],
            top_categories=[
                category_names.get(c, str(c))
                for c in profile.top_categories
            ],
            recent_searches=profile.recent_searches,
            descriptions=books_descriptions,
        )

        text_vector = await self._embedder.embed(
            self.user_reco_embed_text.execute(
                user_recot_profile_payload
            )
        )

        text_vector_np = np.array(text_vector, dtype=np.float32)

        final_vector = (
            avg_vector * VECTOR_WEIGHT_BOOKS
            + text_vector_np * VECTOR_WEIGHT_PROFILE
        )

        norm = np.linalg.norm(final_vector)

        if norm > 0:
            final_vector /= norm

        final_vector_list = final_vector.tolist()

        await self.user_reco_profile_qdrant_repo.save(
            QdrantPointDTO(
                id=user_id,
                vector=final_vector_list,
                payload={
                    "profile_version": RECO_PROFILE_VERSION,
                    "top_categories": profile.top_categories,
                    "top_authors": profile.top_authors,
                },
            )
        )
        await self.user_profile_cache.set_vector(user_id, final_vector_list)

    async def _rebuild(
        self,
        start_version: int,
        end_version: int,
        user_id: int,
    ) -> None:
        logger.info(
            "New events arrived during vector update",
            extra={
                "user_id": user_id,
                "start_version": start_version,
                "end_version": end_version,
            },
        )

        pending_created = (
            await self.user_profile_update_process.create_pending(
                user_id=user_id,
            )
        )

        if pending_created:
            await self._schedule_publisher.update_customer_reco_profile(
                user_id=user_id,
            )

    async def rebuild_after_purchase(self, user_id: int) -> bool:
        # The payment job itself owns retries and can rebuild without a Redis pending flag.
        process = self.user_profile_update_process
        if not await process.acquire_lock(user_id):
            return False

        try:
            start_version = await process.get_version(user_id)
            await self.user_profile_cache.invalidate(user_id)
            await self._update_profile(user_id, use_cache=False)
            # A scheduled build may have skipped this user while we held the lock.
            await process.remove_pending(user_id)
        finally:
            await process.release_lock(user_id)

        return await process.get_version(user_id) == start_version

    async def build(
        self,
        user_id: int,
    ) -> None:
        is_locked = (
            await self.user_profile_update_process.acquire_lock(
                user_id=user_id,
            )
        )

        if not is_locked:
            logger.info(
                "Vector update already running",
                extra={"user_id": user_id},
            )
            return

        try:
            pending_exists = (
                await self.user_profile_update_process.has_pending(
                    user_id=user_id,
                )
            )

            if not pending_exists:
                logger.info(
                    "Pending flag not found",
                    extra={"user_id": user_id},
                )
                return

            start_version = (
                await self.user_profile_update_process.get_version(
                    user_id=user_id,
                )
            )

            await self._update_profile(user_id=user_id)

            end_version = (
                await self.user_profile_update_process.get_version(
                    user_id=user_id,
                )
            )

            await self.user_profile_update_process.remove_pending(
                user_id=user_id,
            )

            if end_version != start_version:
                await self._rebuild(
                    start_version=start_version,
                    end_version=end_version,
                    user_id=user_id,
                )

            logger.info(
                "user reco vector update is done",
                extra={"user_id": user_id},
            )

        except Exception:
            logger.exception(
                "Failed to update vector",
                extra={"user_id": user_id},
            )
            raise

        finally:
            await self.user_profile_update_process.release_lock(
                user_id=user_id,
            )
