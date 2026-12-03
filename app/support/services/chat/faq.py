import re

from app.core.config.support.llm.faq import FAQ_DATA


def normalize_support_text(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))


_FAQ_ANSWERS = {
    normalize_support_text(question): article["answer"]
    for article in FAQ_DATA
    for question in (article["question"], *article.get("aliases", ()))
}


def find_faq_answer(question: str) -> str | None:
    return _FAQ_ANSWERS.get(normalize_support_text(question))
