from asyncio import Lock

from langchain_core.tools import BaseTool, tool

from app.agents.config.base import AGENT_FILTER_SEARCH_LIMIT
from app.agents.search import (
    BookSearch,
    BookSearchCriteria,
    BookSearchResult,
    BooksFilterArgs,
    BooksSemanticSearchArgs,
)
from app.agents.serializers import book_to_dict, to_tool_json


def build_book_tools(
    search: BookSearch, *, shown: dict[int, str] | None = None,
) -> list[BaseTool]:
    # ToolNode may run calls from one model response concurrently.
    lock = Lock()

    async def find(criteria: BookSearchCriteria) -> tuple[str, BookSearchResult]:
        async with lock:
            books = await search.find(criteria, shown=shown)
        if shown is not None:
            content = to_tool_json({"matches": len(books)})
        else:
            content = to_tool_json({
                "books": [book_to_dict(book) for book in books[:AGENT_FILTER_SEARCH_LIMIT]],
            })
        return content, BookSearchResult(criteria, [book.id for book in books])

    @tool(args_schema=BooksSemanticSearchArgs, response_format="content_and_artifact")
    async def semantic_search_books(**kwargs) -> tuple[str, BookSearchResult]:
        """Find books by theme, mood or plot, with optional exact catalog filters."""
        return await find(BookSearchCriteria(**kwargs))

    @tool(args_schema=BooksFilterArgs, response_format="content_and_artifact")
    async def filter_books(**kwargs) -> tuple[str, BookSearchResult]:
        """Find books by title, author, category, discounted price range or rating."""
        return await find(BookSearchCriteria(**kwargs))

    return [semantic_search_books, filter_books]
