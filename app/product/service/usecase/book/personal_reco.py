import logging
from app.user.api.events.customer.personal_reco import CustomerPersonalRecoEVENT
from app.user.db.postgres.repositories.sqlalchemy.customer_event import CustomerEventSQLAlchemyREPO
from app.user.services.infrastructure.customer.reco_profile_refresh import CustomerRecoProfileRefresh
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.db.postgres.models import (
    CUSTOMER_EVENT_WEIGHTS,
    CustomerEventENUM,
    CustomerEventModel,
)
from app.shared.service.infrastructure.redis.clients import RedisClient

logger = logging.getLogger(__name__)

class BookPersonalRecoForCustomerUC:
    def __init__(
        self,
        redis: RedisClient,
        profile_refresh: CustomerRecoProfileRefresh,
        transaction: SQLAlchemyTransaction,
        book_repository: BookSQLAlchemyREPO,
        user_event_repository: CustomerEventSQLAlchemyREPO,
    ):
        self._redis = redis
        self._transaction = transaction
        self._profile_refresh = profile_refresh
        self.book_repository = book_repository
        self.user_event_repository = user_event_repository
 
    async def generate(self, event: CustomerPersonalRecoEVENT) -> None:
        """Обрабатывает входящее пользовательское событие для персональных рекомендаций.

        Последовательность действий:
        1. Пропускает дубликат события просмотра (VIEW).
        2. В транзакции получает метаданные книги (category_id, author_id), вычисляет вес
            события и сохраняет событие в БД (CustomerEventModel).
        3. Логирует и пробрасывает исключения при неудаче сохранения.
        4. Выполняет пост-обработку: инвалидирует кэш профиля пользователя, чтобы
            следующий запрос профиля пересобрал его из БД с учётом нового события.
        """
        
        if await self._is_duplicate_view(event):
            logger.info("Duplicate VIEW skipped")
            return

        try:
            async with self._transaction:
                category_id, author_id = await self._book_meta(event)

                event_weight = self._calculate_event_weight(
                    event_type=event.type,
                    meta=event.metadata,
                    user_id=event.user_id,
                )

                user_db_event = CustomerEventModel(
                    user_id=event.user_id,
                    book_id=event.book_id,
                    event_type=event.type,
                    metada=event.metadata,
                    category_id=category_id,
                    author_id=author_id,
                    weight=event_weight,
                    created_at=event.occurred_at,
                )
                await self.user_event_repository.save(
                    user_db_event
                )
                
                logger.info("Event saved in CustomerEventModel")
        except Exception:
            logger.exception(
                "Failed to save event in CustomerEventModel",
                extra={
                    "user_id": event.user_id,
                    "book_id": event.book_id,
                    "event_type": event.type.value,
                },
            )
            raise

        await self._profile_refresh.after_events_saved(event.user_id)

    async def _is_duplicate_view(self, event: CustomerPersonalRecoEVENT) -> bool:
        """Проверяет, является ли событие VIEW по книге дубликатом.

        Для событий VIEW с book_id метод пытается создать ключ дедупликации в Redis,
        уникальный для пары (user_id, book_id), с коротким TTL (60 секунд). Если ключ
        уже существует, просмотр считается дубликатом и метод возвращает True.
        Для событий, отличных от VIEW, или событий без book_id метод всегда возвращает False.
        """

        if (
            event.type != CustomerEventENUM.VIEW
            or not event.book_id
        ):
            return False
        
        view_dedup_key = (
            f"event_dedup:"
            f"{event.user_id}:"
            f"{event.book_id}:view"
        )

        key_created = await self._redis.string.add(
            view_dedup_key,
            1,
            ex=60,
            nx=True,
        )

        return not key_created
    
    async def _book_meta(
        self,
        event: CustomerPersonalRecoEVENT,
    ) -> tuple[int | None, int | None]:
        """Получить meta-информацию о книге из события.

        Возвращает кортеж (category_id, author_id) для книги, указанной в event.book_id.
        Если event.book_id отсутствует или книга не найдена в репозитории,
        возвращает (None, None). В случае отсутствия книги метод также
        логирует предупреждение с идентификаторами book_id и user_id.
        """
        
        if not event.book_id:
            return None, None

        book = await self.book_repository.get_category_and_author_id_by_book_id(
            book_id=event.book_id
        )

        if not book:
            logger.warning(
                "Book not found while processing event",
                extra={
                    "book_id": event.book_id,
                    "user_id": event.user_id,
                },
            )

            return None, None
        return book.category_id, book.author_id
    
    def _calculate_event_weight(
        self,
        event_type: CustomerEventENUM,
        meta: dict,
        user_id: int | None = None,
    ) -> float:
        """
            Вычисляет вес пользовательского события.

            Параметры:
            - event_type: тип события (например, VIEW, CLICK, RATING и т.д.).
            - meta: дополнительная мета-информация события (для RATING ожидается поле "rating").
            - user_id: опциональный идентификатор пользователя для логирования.

            Поведение:
            - Для всех типов берётся базовый вес из CUSTOMER_EVENT_WEIGHTS, по умолчанию 0.5.
            - Для события типа RATING пытается извлечь значение рейтинга из meta:
                - если поле отсутствует или не может быть приведено к float — логирует предупреждение
                    и возвращает 0.0.
                - в противном случае вычисляет вес как (rating - 3.0) * 0.75.

            Возвращает вычисленное вещественное значение веса.
        """

        weight = CUSTOMER_EVENT_WEIGHTS.get(event_type, 0.5)

        if event_type == CustomerEventENUM.RATING:
            rating_value = meta.get("rating")

            if rating_value is None:
                logger.warning(
                    "RATING event missing rating field",
                    extra={"user_id": user_id},
                )
                return 0.0

            try:
                rating_value = float(rating_value)
            except (TypeError, ValueError):
                logger.warning(
                    "Invalid rating value",
                    extra={
                        "user_id": user_id,
                        "rating": rating_value,
                    },
                )
                return 0.0
            
            weight = (rating_value - 3.0) * 0.75
        return weight
