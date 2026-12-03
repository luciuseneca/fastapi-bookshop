import re
from dataclasses import dataclass

from app.support.dto.customer_chat import OrderSupportTopic
from app.support.services.chat.faq import normalize_support_text


@dataclass(frozen=True)
class OrderHelp:
    topic: OrderSupportTopic
    content: str
    description: str

    def action(self) -> dict[str, str]:
        return {
            "type": "choose_order",
            "topic": self.topic.value,
            "description": self.description,
        }


_ORDER_HELP = (
    OrderHelp(
        OrderSupportTopic.RETURN,
        "Выберите заказ, чтобы оформить обращение о возврате.",
        "Хочу вернуть книгу из заказа.",
    ),
    OrderHelp(
        OrderSupportTopic.CANCEL,
        "Выберите заказ, чтобы оформить обращение об отмене.",
        "Прошу отменить заказ.",
    ),
    OrderHelp(
        OrderSupportTopic.PAYMENT,
        "Выберите заказ и опишите, что произошло при оплате.",
        "Нужна помощь с оплатой заказа.",
    ),
    OrderHelp(
        OrderSupportTopic.DEFECT,
        "Выберите заказ и опишите, какой дефект вы обнаружили.",
        "В заказе бракованная книга.",
    ),
)
_HELP_BY_TOPIC = {guidance.topic: guidance for guidance in _ORDER_HELP}
_HELP_BY_CONTENT = {guidance.content: guidance for guidance in _ORDER_HELP}

_REQUEST_VERB = r"(?<!\bне )(?:хочу|хотел(?:а)? бы|нужно|надо|прошу|можете|можешь|можно мне)"
_INFORMATIONAL_OPENING = re.compile(
    r"^(?:подскажи(?:те)? )?(?:как|како\w+|каки\w+|каков\w*|сколько|где|"
    r"когда|можно ли|если|что делать|что будет)\b"
)
_ORDER_INTENTS = (
    (
        OrderSupportTopic.RETURN,
        re.compile(
            rf"\b(?:{_REQUEST_VERB} (?:оформить возврат|вернуть|возврат)|"
            r"^(?:оформить возврат|вернуть)|"
            r"(?<!\bне )верни(?:те)?|(?<!\bне )оформи(?:те)? возврат)\b"
        ),
        re.compile(r"\b(?:книг\w*|заказ\w*|товар\w*|деньг\w*|денег|средств\w*|возврат\w*)\b"),
    ),
    (
        OrderSupportTopic.CANCEL,
        re.compile(rf"\b(?:{_REQUEST_VERB} отменить|^отменить|(?<!\bне )отмени(?:те)?)\b"),
        re.compile(r"\b(?:заказ\w*|покупк\w*)\b"),
    ),
    (
        OrderSupportTopic.PAYMENT,
        re.compile(
            r"\b(?:не (?:удается|получается|могу|смог(?:ла)?) (?:оплатить|провести оплату)|"
            r"(?:оплат\w*|платеж\w*) не (?:прош\w+|проход\w+|отраз\w+)|"
            r"(?:деньги|оплату) списали (?:дважды|два раза)|"
            r"нужна помощь с оплатой)\b"
        ),
        None,
    ),
    (
        OrderSupportTopic.DEFECT,
        re.compile(
            r"\b(?:(?:получил(?:а)?|пришла) (?:бракованн\w*|поврежденн\w*) книг\w*|"
            r"(?:бракованн\w*|поврежденн\w*) книг\w* (?:в заказе|пришла)|"
            r"в заказе (?:бракованн\w*|поврежденн\w*) книг\w*)\b"
        ),
        None,
    ),
)


def detect_order_help(text: str) -> OrderHelp | None:
    normalized = normalize_support_text(text)

    if _INFORMATIONAL_OPENING.match(normalized):
        return None

    for topic, intent, order_context in _ORDER_INTENTS:
        if intent.search(normalized) and (order_context is None or order_context.search(normalized)):
            return _HELP_BY_TOPIC[topic]

    return None


def restore_order_help(content: str) -> OrderHelp | None:
    return _HELP_BY_CONTENT.get(content)
