from dataclasses import dataclass, field

@dataclass(slots=True)
class CustomerRecoProfileDTO:
    user_id: int

    top_categories: list[int]
    top_authors: list[int]

    category_scores: dict[int, float]
    author_scores: dict[int, float]

    recent_searches: list[str]
    interacted_books: list[int]

    vector: list[float] | None = None

    selected_category_ids: list[int] = field(default_factory=list)

    positive_book_weights: dict[int, float] = field(default_factory=dict)
    negative_rating_scores: dict[int, float] = field(default_factory=dict)
