import re

from app.support.models import EscalationReason
from app.support.services.chat.faq import normalize_support_text

_HUMAN = r"(?:оператор\w*|менеджер\w*|человек\w*)"
_OPERATOR_ONLY = re.compile(rf"(?:пожалуйста )?(?:жив\w+ )?{_HUMAN}(?: пожалуйста)?")
_OPERATOR_CALL = re.compile(
    r"(?<!\bне )\b(?:"
    r"(?:позови(?:те)?|пригласи(?:те)?|подключи(?:те)?|соедини(?:те)?|"
    r"переведи(?:те)?|переключи(?:те)?|дай(?:те)?|попроси(?:те)?)(?: \w+){0,4}|"
    r"передай(?:те)? (?:(?:этот|мой|мое) )?(?:вопрос|сообщение)"
    rf")(?: жив\w+)? {_HUMAN}\b"
)
_OPERATOR_REQUEST = re.compile(
    r"^(?:(?:здравствуйте|привет|пожалуйста|мне|я) )*"
    r"(?:нуж(?:ен|на|но)|можно(?: мне)?|могу (?:ли )?я|хочу|хотел(?:а)? бы)"
    r"(?: (?:поговорить|пообщаться|связаться) с| (?:помощь|ответ))?"
    rf"(?: жив\w+)? {_HUMAN}\b"
)
_PROFANITY = re.compile(r"\b(?:бляд\w*|хуй\w*|сука|блять)\b")


def detect_chat_escalation(text: str) -> EscalationReason | None:
    for sentence in re.split(r"[.!?;\n]+", text):
        normalized = normalize_support_text(sentence)
        if (
            _OPERATOR_ONLY.fullmatch(normalized)
            or _OPERATOR_CALL.search(normalized)
            or _OPERATOR_REQUEST.match(normalized)
        ):
            return EscalationReason.OPERATOR_REQUEST

    if _PROFANITY.search(normalize_support_text(text)):
        return EscalationReason.PROFANITY

    return None
