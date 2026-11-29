from dataclasses import dataclass

from app.product.db.postgres.models.book import BookModel


@dataclass(frozen=True, slots=True)
class BookRecoFeedbackDTO:
    hidden_ids: frozenset[int] = frozenset()
    author_ids: frozenset[int] = frozenset()
    category_ids: frozenset[int] = frozenset()

    def weight(self, author_id: int | None, category_id: int | None) -> float:
        author_weight = 0.75 if author_id in self.author_ids else 1.0
        category_weight = 0.90 if category_id in self.category_ids else 1.0
        return author_weight * category_weight


@dataclass(slots=True)
class HiddenBooksPageDTO:
    books: list[BookModel]
    next: int | None
