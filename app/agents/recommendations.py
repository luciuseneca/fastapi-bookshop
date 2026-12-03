import re
from decimal import Decimal
from enum import StrEnum

from app.agents.config.base import AGENT_BOOK_CARD_LIMIT
from app.agents.db.repositories.books import AgentBooksSQLAlchemyREPO
from app.agents.memory import ShownBooksState, ShownBooksTracker
from app.agents.search import BookSearch, BookSearchCriteria, book_identity, distinct_books
from app.agents.serializers import book_to_dict
from app.agents.smalltalk import normalize_message
from app.order.usecase.cart.add_item import AddBookToCart
from app.product.db.postgres.models.book import BookModel
from app.product.exceptions import BookNotFoundERR, BookUnavailableERR
from app.shared.pricing import PRICE_PRECISION, calculate_catalog_line_price

NO_BOOKS = "Подходящих новых книг не нашлось. Попробуйте изменить условия поиска."
SELECTION_EXPIRED = "Подборка недоступна. Попросите консультанта подобрать книги ещё раз."


class BookAction(StrEnum):
    COMPARE = "сравнить эти две"
    CHEAPER = "похожее но дешевле"
    OTHER_AUTHOR = "другой автор"
    MORE = "покажи еще"


_ORDINALS = {"первую": 1, "вторую": 2, "третью": 3}
_ADD_ORDINAL = re.compile(
    r"добав(?:ь|ьте)(?: пожалуйста)?(?: в корзину)? "
    r"(?:книгу )?(?:номер )?(первую|вторую|третью|[1-3])(?: книгу)?(?: в корзину)?",
)


def match_book_action(message: str) -> BookAction | int | None:
    text = normalize_message(message)
    if match := _ADD_ORDINAL.fullmatch(text):
        position = match[1]
        return int(position) if position.isdecimal() else _ORDINALS[position]
    if text in {"еще", "покажи еще книги", "покажите еще", "покажи еще варианты"}:
        return BookAction.MORE
    for action in BookAction:
        if text == action.value:
            return action
    return None


def _reason(book: BookModel, criteria: BookSearchCriteria, currency: str) -> str:
    if criteria.query and book.description:
        description = " ".join(book.description.split())
        if description:
            excerpt = description
            if len(excerpt) > 140:
                excerpt = excerpt[:140].rsplit(" ", 1)[0] + "…"
            return f"Из аннотации\u00a0«{excerpt}»"
    if criteria.author_name and book.author:
        return f"Книга выбранного автора, {book.author.name}."
    if criteria.rating_min is not None:
        return f"Рейтинг читателей {book.rating}/5."
    if criteria.category_name and book.category:
        return f"Входит в раздел «{book.category.title}»."
    if criteria.price_max is not None and criteria.price_min is not None:
        return f"Входит в ценовой диапазон {criteria.price_min}–{criteria.price_max} {currency}."
    if criteria.price_max is not None:
        return f"Укладывается в бюджет до {criteria.price_max} {currency}."
    if criteria.price_min is not None:
        return f"Соответствует минимальной цене {criteria.price_min} {currency}."
    if book.category:
        return f"Входит в раздел «{book.category.title}»."
    return f"Рейтинг читателей {book.rating}/5."


def _compare(books: list[BookModel]) -> str:
    if len(books) != 2:
        return "Для сравнения нужны две доступные книги из подборки."

    descriptions = []
    prices = []
    for position, book in enumerate(books, start=1):
        price = calculate_catalog_line_price(book.price, book.discount_percent)
        details = [f"{price.unit_price} {price.currency}"]
        if book.author:
            details.append(book.author.name)
        if book.pages:
            details.append(f"{book.pages} стр.")
        if book.rating:
            details.append(f"рейтинг {book.rating}/5")
        descriptions.append(f"{position}. «{book.title}» — {', '.join(details)}.")
        prices.append(price.unit_price)

    if prices[0] == prices[1]:
        comparison = "Обе книги стоят одинаково."
    else:
        cheaper = books[0] if prices[0] < prices[1] else books[1]
        comparison = f"«{cheaper.title}» дешевле на {abs(prices[0] - prices[1])} {price.currency}."
    return "\n".join([*descriptions, comparison])


class BookRecommendations:
    def __init__(
        self,
        search: BookSearch,
        repository: AgentBooksSQLAlchemyREPO,
        tracker: ShownBooksTracker | None,
        add_to_cart: AddBookToCart,
    ):
        self._search = search
        self._repository = repository
        self._tracker = tracker
        self._add_to_cart = add_to_cart

    async def present(
        self,
        user_id: int,
        state: ShownBooksState,
        books: list[BookModel],
        criteria: BookSearchCriteria,
        excluded_author_ids: list[int] | None = None,
    ) -> dict:
        books = distinct_books(books)[:AGENT_BOOK_CARD_LIMIT]
        if not books:
            return {"answer": NO_BOOKS}

        cards = []
        for book in books:
            data = book_to_dict(book)
            cards.append({
                **{key: data[key] for key in ("id", "title", "author", "unit_price", "currency")},
                "slug": book.slug,
                "reason": _reason(book, criteria, data["currency"]),
            })
        result = {"answer": "Вот что нашлось в каталоге.", "books": cards}
        if self._tracker is not None:
            result["book_selection_id"] = await self._tracker.record(
                user_id, state, {book.id: book_identity(book) for book in books},
                list(dict.fromkeys(book.author_id for book in books)),
                criteria, excluded_author_ids or [],
            )
        return result

    async def follow_up(
        self,
        user_id: int,
        state: ShownBooksState,
        action: BookAction | int,
        selection_id: str | None,
    ) -> dict:
        selection = state.latest
        if selection is None or (selection_id is not None and selection.id != selection_id):
            return {"answer": SELECTION_EXPIRED}

        if isinstance(action, int):
            if not 1 <= action <= len(selection.book_ids):
                return {"answer": "В подборке нет книги с таким номером."}
            book_id = selection.book_ids[action - 1]
            try:
                title = await self._add_to_cart.add(
                    user_id=user_id, book_id=book_id, require_in_stock=True,
                )
            except (BookNotFoundERR, BookUnavailableERR):
                return {"answer": "Эта книга сейчас недоступна."}
            return {"answer": f"«{title}» добавлена в корзину."}

        if action == BookAction.COMPARE:
            books = await self._repository.get_by_ids(selection.book_ids[:2])
            return {"answer": _compare(books)}

        criteria = selection.criteria
        excluded_authors = selection.excluded_author_ids
        if action != BookAction.MORE:
            books = await self._repository.get_by_ids(selection.book_ids[:1])
            if not books:
                return {"answer": "Первая книга из подборки сейчас недоступна."}
            anchor = books[0]
            changes = {"title": None, "category_name": criteria.category_name or anchor.category.slug}
            if action == BookAction.CHEAPER:
                price = calculate_catalog_line_price(anchor.price, anchor.discount_percent).unit_price
                if price <= 0:
                    return {"answer": "Первая книга бесплатная. Более дешёвых вариантов нет."}
                cheaper = price - Decimal(1).scaleb(-PRICE_PRECISION)
                changes["price_max"] = cheaper if criteria.price_max is None else min(cheaper, criteria.price_max)
            else:
                changes["author_name"] = None
                excluded_authors = sorted({*excluded_authors, *selection.author_ids})
            criteria = criteria.model_copy(update=changes)

        books = await self._search.find(criteria, shown=state.seen, exclude_author_ids=excluded_authors)
        return await self.present(user_id, state, books, criteria, excluded_authors)
