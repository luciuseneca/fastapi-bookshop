from pydantic import BaseModel

from app.product.api.responses.book.preview import BooksPreviewRESP
from app.product.dto.book.exploration_impression import BookExplorationImpressionDTO
from app.product.dto.book.main_reco import BookRecommendationsDTO, RecommendationReason
from app.product.dto.book.reco_impression import BookRecoImpressionDTO

REASON_TEXT: dict[RecommendationReason, str] = {
    "new_read_category": "Новое издание в категории, которую вы читаете",
    "new_selected_category": "Новое издание в выбранной категории",
    "new": "Новое издание",
    "popular": "Популярно в магазине",
    "personalized": "По вашим интересам",
    "exploration": "Для разнообразия",
    "store_selection": "Подборка магазина",
}


class BookRecoReasonRESP(BaseModel):
    code: RecommendationReason
    text: str


class BookMainRecoItemRESP(BooksPreviewRESP):
    reason: BookRecoReasonRESP
    exploration_impression_token: str | None = None
    impression_token: str | None = None


class BooksMainRecoRESP(BaseModel):
    books: list[BookMainRecoItemRESP]
    next_cursor: str | None

    @classmethod
    def from_page(
        cls,
        page: BookRecommendationsDTO,
        user_id: int,
    ) -> "BooksMainRecoRESP":
        books = []
        for position, item in enumerate(page.books, start=1):
            token = None
            exploration_token = None
            if page.session_id:
                token = BookRecoImpressionDTO(
                    user_id=user_id,
                    session_id=page.session_id,
                    book_id=item.book.id,
                    page=page.page,
                    position=position,
                    source=item.source,
                    exploration_variant=page.exploration_variant if item.exploration_kind else None,
                    exploration_kind=item.exploration_kind,
                ).encode()
                if page.exploration_variant and item.exploration_kind:
                    exploration_token = BookExplorationImpressionDTO(
                        user_id=user_id,
                        session_id=page.session_id,
                        book_id=item.book.id,
                        variant=page.exploration_variant,
                        kind=item.exploration_kind,
                    ).encode()
            books.append(BookMainRecoItemRESP(
                **BooksPreviewRESP.from_model(item.book).model_dump(),
                reason=BookRecoReasonRESP(code=item.reason, text=REASON_TEXT[item.reason]),
                exploration_impression_token=exploration_token,
                impression_token=token,
            ))
        return cls(books=books, next_cursor=page.next_cursor)
