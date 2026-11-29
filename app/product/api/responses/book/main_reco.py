from pydantic import BaseModel

from app.product.api.responses.book.preview import BooksPreviewRESP
from app.product.dto.book.main_reco import BookRecommendationDTO, RecommendationReason

REASON_TEXT: dict[RecommendationReason, str] = {
    "new_read_category": "Новинка в категории, которую вы читаете",
    "new_selected_category": "Новинка в выбранной категории",
    "new": "Новинка в каталоге",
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


class BooksMainRecoRESP(BaseModel):
    books: list[BookMainRecoItemRESP]
    next_cursor: str | None
 
    @classmethod
    def from_page(
        cls,
        books: list[BookRecommendationDTO],
        next_cursor: str | None,
    ) -> "BooksMainRecoRESP":
        return cls(
            books=[
                BookMainRecoItemRESP(
                    **BooksPreviewRESP.from_model(item.book).model_dump(),
                    reason=BookRecoReasonRESP(code=item.reason, text=REASON_TEXT[item.reason]),
                )
                for item in books
            ],
            next_cursor=next_cursor,
        )
