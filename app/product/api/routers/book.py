from typing import Annotated, List

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Path,
    Query,
    status,
)
from pydantic import BaseModel, Field, StringConstraints
from app.user.api.dependencies import auth_customer, auth_customer_optional
from app.user.api.events.customer.personal_reco import CustomerPersonalRecoEVENT
from app.user.api.requests.customer.auth import CustomerAuthorizedREQT
from app.user.db.postgres.models import CustomerEventENUM
from app.user.services.infrastructure.rabbitmq.producer.reco_events import (
    publish_customer_personal_books_reco_rmq,
    publish_customer_personal_books_reco_rmq_safe,
)
from app.user.services.infrastructure.customer.reco_profile import CustomerPersonalBooksRecoProfile
from app.product.api.events.book.personal_reco import BookPersonalRecoEVENT, BookSearchEventMeta
from app.product.api.requests.filter_by_category import (
    CategoryBooksByAuthorNameREQT,
    CategoryBooksByCountryREQT,
    CategoryBooksByTitleREQT,
)
from app.product.api.requests.filter_by_similar import BooksFilterSimilarREQT
from app.product.api.responses.book.main_reco import BooksMainRecoRESP
from app.product.api.responses.book.preview import (
    BooksContentSimilarRESP,
    BooksPreviewPaginationRESP,
    BooksPreviewRESP,
)
from app.product.api.responses.book.detail import BookDetailRESP
from app.product.service.infrastructure.query_handlers.book.detail import BookDetailQH
from app.product.service.infrastructure.query_handlers import CategoryBooksSearchQH
from app.product.service.infrastructure.query_handlers.book.filter import BookFilterQH
from app.product.service.infrastructure.query_handlers.book.main_reco import BooksMainRecommendationsQH
from app.product.service.infrastructure.query_handlers.book.similar import (
    BookContentSimilarQH,
    BookSimilarQH,
)
from app.product.service.infrastructure.taskiq.tasks.book.qdrant_index import qdrant_index_books_task
from app.product.service.infrastructure.taskiq.tasks.book.update_popular_books import update_books_popularity
from app.product.service.usecase.book.exploration_impression import BookExplorationImpressionUC
from app.product.service.usecase.book.reco_feedback import BookRecoFeedbackUC
from app.product.service.usecase.book.reco_impression import BookRecoImpressionUC
from app.shared.api.requests.cursor_pagintaion import (
    CursorEncodedPaginationREQT,
    CursorIDPaginationREQT,
    CursorMD5RandomPaginationREQT,
)

book_router = APIRouter(
    prefix="/books",
    tags=["📚 Книги"],
)

# home

@book_router.get(
    "/main/recommendations",
    summary="Главные Рекомендации",
    response_model=BooksMainRecoRESP,
)
@inject
async def get_main_book_recommendations(
    book_recommendations: FromDishka[BooksMainRecommendationsQH],
    user: CustomerAuthorizedREQT = Depends(auth_customer),
    encoded_cursor: str | None = Query(None, max_length=512),
) -> BooksMainRecoRESP:
    page = await book_recommendations.for_customer(
        user_id=user.sub,
        encoded_cursor=encoded_cursor,
    )

    return BooksMainRecoRESP.from_page(page, user_id=user.sub)


class BookImpressionsREQT(BaseModel):
    tokens: list[Annotated[str, StringConstraints(min_length=1, max_length=256)]] = Field(
        min_length=1, max_length=20,
    )


@book_router.post(
    "/main/recommendations/impressions",
    summary="Учесть показы рекомендаций",
    status_code=status.HTTP_204_NO_CONTENT,
)
@inject
async def record_recommendation_impressions(
    request: BookImpressionsREQT,
    impressions: FromDishka[BookRecoImpressionUC],
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> None:
    await impressions.record(user_id=user.sub, tokens=request.tokens)


class ExplorationImpressionsREQT(BookImpressionsREQT):
    pass


@book_router.post(
    "/main/recommendations/exploration/impressions",
    summary="Учесть показы книг для открытий",
    status_code=status.HTTP_204_NO_CONTENT,
)
@inject
async def record_exploration_impressions(
    request: ExplorationImpressionsREQT,
    impressions: FromDishka[BookExplorationImpressionUC],
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> None:
    await impressions.record(user_id=user.sub, tokens=request.tokens)


@book_router.get("/main/recommendations/hidden", summary="Скрытые рекомендации")
@inject
async def list_hidden_recommendations(
    feedback: FromDishka[BookRecoFeedbackUC],
    user: CustomerAuthorizedREQT = Depends(auth_customer),
    id_cursor: int | None = Query(None, ge=1, le=2**63 - 1),
) -> BooksPreviewPaginationRESP:
    page = await feedback.list_hidden(user_id=user.sub, before_id=id_cursor)
    return BooksPreviewPaginationRESP(
        books=[BooksPreviewRESP.from_model(book) for book in page.books],
        next=page.next,
        has_next=page.next is not None,
    )


@book_router.put(
    "/main/recommendations/hidden/{book_id}",
    summary="Скрыть книгу из рекомендаций",
    status_code=status.HTTP_204_NO_CONTENT,
)
@inject
async def hide_recommendation(
    feedback: FromDishka[BookRecoFeedbackUC],
    book_id: int = Path(ge=1, le=2**31 - 1),
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> None:
    await feedback.hide(user_id=user.sub, book_id=book_id)


@book_router.delete(
    "/main/recommendations/hidden/{book_id}",
    summary="Вернуть книгу в рекомендации",
    status_code=status.HTTP_204_NO_CONTENT,
)
@inject
async def restore_recommendation(
    feedback: FromDishka[BookRecoFeedbackUC],
    book_id: int = Path(ge=1, le=2**31 - 1),
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> None:
    await feedback.restore(user_id=user.sub, book_id=book_id)


@book_router.get(
    "",
    summary="Список Книг По Фильтру",
    status_code=status.HTTP_200_OK,
)
@inject
async def filter_books_router(
    books_filter: FromDishka[BookFilterQH],
    id_cursor: CursorIDPaginationREQT = Depends(),
    encoded_cursor: CursorEncodedPaginationREQT = Depends(),
    by: str = Query(None, enum=["new", "popular"]),
) -> BooksPreviewPaginationRESP:
    if by == "new" and encoded_cursor.encoded_cursor is not None:
        raise HTTPException(
            status_code=400,
            detail="encoded cursor is not allowed for 'new'"
        )

    if by == "popular" and id_cursor.id_cursor is not None:
        raise HTTPException(
            status_code=400,
            detail="id cursor is not allowed for 'popular'"
        )
    
    if by == "new":
        return await books_filter.by_new(pagination=id_cursor)

    elif by == "popular":
        return await books_filter.by_popular(pagination=encoded_cursor)

# -------
# detail

@book_router.get(
    "/{book_slug}",
    response_model=BookDetailRESP,
    summary="Получить информацию о книге",
)
@inject
async def detail_book_router(
    book_slug: str,
    book: FromDishka[BookDetailQH],
    user: CustomerAuthorizedREQT | None = Depends(auth_customer_optional),
) -> BookDetailRESP:
    book = await book.get_book(book_slug)

    if user:
        event = CustomerPersonalRecoEVENT(
            user_id=user.sub,
            type=CustomerEventENUM.VIEW,
            book_id=book.id,
        )

        await publish_customer_personal_books_reco_rmq_safe(
            routing_key="events.view",
            event=event,
            correlation_id=str(user.sub),
        )

    return book


@book_router.get(
    "/{book_slug}/similar",
    summary="Похожие Книги По Категории И Автору",
    status_code=status.HTTP_200_OK,
)
@inject
async def similar_books_by_category_and_author_router(
    books_similar: FromDishka[BookSimilarQH],
    similar: BooksFilterSimilarREQT = Depends(),
    random_pagination: CursorMD5RandomPaginationREQT = Depends(),
) -> BooksPreviewPaginationRESP:
    return await books_similar.by_category_and_author(
        similar=similar,
        random_pagination=random_pagination,
    )


@book_router.get(
    "/{book_slug}/similar/content",
    summary="Похожие книги по содержанию",
    response_model=BooksContentSimilarRESP,
    responses={
        404: {"description": "Книга не найдена"},
        503: {"description": "Подборка временно недоступна"},
    },
)
@inject
async def similar_books_by_content_router(
    book_slug: str,
    books_similar: FromDishka[BookContentSimilarQH],
) -> BooksContentSimilarRESP:
    return await books_similar.by_content(book_slug)


# -------
# books of category

@book_router.get(
    "/categories/{category_slug}",
    summary="Книги Категории", 
    status_code=status.HTTP_200_OK,
)
@inject
async def books_category_router(
    books_filter: FromDishka[BookFilterQH],
    category_slug: str,
    random_pagination: CursorMD5RandomPaginationREQT = Depends(),
) -> BooksPreviewPaginationRESP:
    return await books_filter.by_category(
        category_slug=category_slug,
        random_pagination=random_pagination,
    )


@book_router.get(
    "/categories/{category_slug}/author",
    summary="Книги Категории | Поиск По Имени Автора",
    status_code=status.HTTP_200_OK,
)
@inject
async def search_category_books_by_author_name_router(
    category_books_search: FromDishka[CategoryBooksSearchQH],
    filters: CategoryBooksByAuthorNameREQT = Depends(),
    pagination: CursorEncodedPaginationREQT = Depends(),
    user: CustomerAuthorizedREQT | None = Depends(auth_customer_optional),
) -> BooksPreviewPaginationRESP:
    result = await category_books_search.by_author(
        filters=filters,
        pagination=pagination,
    )

    # Событие только на первой странице: листание — не новый поиск
    if user and pagination.encoded_cursor is None:
        event = CustomerPersonalRecoEVENT(
            user_id=user.sub,
            type=CustomerEventENUM.SEARCH,
            metadata=BookSearchEventMeta(
                query=filters.name,
                results_count=len(result.books),
            ).model_dump(),
        )

        await publish_customer_personal_books_reco_rmq_safe(
            routing_key="events.search",
            event=event,
            correlation_id=str(user.sub),
        )

    return result


@book_router.get(
    "/categories/{category_slug}/title",
    summary="Книги Категории | Поиск По Названию Книги",
    status_code=status.HTTP_200_OK,
)
@inject
async def search_category_books_by_title_router(
    category_books_search: FromDishka[CategoryBooksSearchQH],
    filters: CategoryBooksByTitleREQT = Depends(),
    pagination: CursorEncodedPaginationREQT = Depends(),
    user: CustomerAuthorizedREQT | None = Depends(auth_customer_optional),
) -> BooksPreviewPaginationRESP:
    result = await category_books_search.by_title(
        filters=filters,
        pagination=pagination,
    )

    # Событие только на первой странице: листание — не новый поиск
    if user and pagination.encoded_cursor is None:
        event = CustomerPersonalRecoEVENT(
            user_id=user.sub,
            type=CustomerEventENUM.SEARCH,
            metadata=BookSearchEventMeta(
                query=filters.title,
                results_count=len(result.books),
            ).model_dump(),
        )

        await publish_customer_personal_books_reco_rmq_safe(
            routing_key="events.search",
            event=event,
            correlation_id=str(user.sub),
        )

    return result


@book_router.get(
    "/categories/{category_slug}/country",
    summary="Книги Категории | Поиск По Стране Производства", 
    status_code=status.HTTP_200_OK,
)
@inject
async def search_category_books_by_country_router(
    category_books_search: FromDishka[CategoryBooksSearchQH],
    filters: CategoryBooksByCountryREQT = Depends(),
    pagination: CursorEncodedPaginationREQT = Depends(),
) -> BooksPreviewPaginationRESP:
    return await category_books_search.by_country(
        filters=filters,
        pagination=pagination,
    )


@book_router.post(
    "/update-books-popularity/23edded/dwefewfew/dqwfqwfwqf",
    status_code=status.HTTP_202_ACCEPTED,
)
async def run_update_books_popularity():
    """
    Запускает задачу пересчета популярности книг.
    Fire-and-forget вызов Taskiq.
    """

    await update_books_popularity.kiq()

    return {
        "status": "queued",
        "task": "update_books_popularity",
    }


@book_router.post(
    "/events/fdkhefkewqf/fdwowehfkwef/fwlkehfkwe",
    summary="TEST | Обработка События От Пользователя Для Персональной Рекомендации",
    status_code=status.HTTP_202_ACCEPTED,
)
async def handle_personalized_reco_event_router(
    event: BookPersonalRecoEVENT,
    user: CustomerAuthorizedREQT = Depends(auth_customer),
):
    user_event = CustomerPersonalRecoEVENT(
        user_id=user.sub,
        **event.model_dump(),
    )

    await publish_customer_personal_books_reco_rmq(
        routing_key=f"events.{event.type}",
        event=user_event,
        correlation_id=str(user.sub),
    )

    return {"status": "accepted"}


@book_router.post("/qdrant/index")
async def index_qdrant_books_collection():
    await qdrant_index_books_task.kiq()

    return {
        "status": "started"
    }
