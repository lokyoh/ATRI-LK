class LLMContent:
    def __init__(self, _type, content):
        self.type = _type
        self.content = content

    def get_content(self, max_len: int = 0) -> str:
        if self.type == "text":
            if max_len and max_len > 0:
                return self.content[:max_len]
            else:
                return self.content
        else:
            if max_len and max_len > 0:
                return f"[{self.type}:'{self.content[:max_len]}']"
            else:
                return f"[{self.type}:'{self.content}']"


class LLMContents:
    def __init__(self):
        self.contents: list[LLMContent] = []

    def add_content(self, content: LLMContent):
        self.contents.append(content)
        return self

    def text(self, text: str):
        self.add_content(LLMContent("text", text))
        return self

    def image(self, image_base64: str):
        self.add_content(LLMContent("image", image_base64))
        return self

    def audio(self, audio_base64: str):
        self.add_content(LLMContent("audio", audio_base64))
        return self

    def get_contents(self) -> list:
        _content = []
        for part in self.contents:
            if part.type == "text":
                _content.append({"type": "text", "text": part.content})
            elif part.type == "image":
                _content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": part.content, "detail": "high"},
                    }
                )
            elif part.type == "audio":
                _content.append(
                    {"type": "audio_url", "audio_url": {"url": part.content}}
                )
        return _content

    def get_shorten_content(self, text_len: int = 0, other_len: int = 20) -> str:
        _shorten_content = ""
        for part in self.contents:
            if part.type == "text":
                _shorten_content += part.get_content(text_len)
            else:
                _shorten_content += part.get_content(other_len)
        return _shorten_content


#: 一条消息除正文外的角色 / 格式开销（估算 token）。
_MESSAGE_OVERHEAD_TOKENS = 4
#: 非文本内容（图片 / 音频）按固定估算，避免把 base64 当文本计数。
_NON_TEXT_TOKENS = 256
#: 单条消息被裁到预算内时附在末尾的提示。
TRUNCATED_MARK = "…（内容过长，已截断）"


def _estimate_text(text: str) -> int:
    from .model import estimate_text_tokens

    return estimate_text_tokens(text)


def _content_tokens(content: LLMContents) -> int:
    total = 0
    for part in content.contents:
        if part.type == "text":
            total += _estimate_text(str(part.content))
        else:
            total += _NON_TEXT_TOKENS
    return total


def _fit_text(text: str, max_tokens: int) -> str:
    if max_tokens <= 0:
        return ""
    if _estimate_text(text) <= max_tokens:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        candidate = text[:middle] + TRUNCATED_MARK
        if _estimate_text(candidate) <= max_tokens:
            low = middle
        else:
            high = middle - 1
    if low <= 0:
        return ""
    return text[:low] + TRUNCATED_MARK


class LLMMessage:
    def __init__(self, role: str, content: LLMContents):
        self.role = role
        self.content = content

    def token_estimate(self) -> int:
        return _content_tokens(self.content) + _MESSAGE_OVERHEAD_TOKENS

    def fit_to(self, max_tokens: int) -> "LLMMessage":
        """返回压在 ``max_tokens`` 内的新消息；超长的文本部分截断并加提示。"""
        if self.token_estimate() <= max_tokens:
            return self
        budget = max(0, max_tokens - _MESSAGE_OVERHEAD_TOKENS)
        content = LLMContents()
        for part in self.content.contents:
            if part.type != "text":
                if budget >= _NON_TEXT_TOKENS:
                    content.add_content(LLMContent(part.type, part.content))
                    budget -= _NON_TEXT_TOKENS
                continue
            text = _fit_text(str(part.content), budget)
            if text:
                content.add_content(LLMContent("text", text))
                budget = max(0, budget - _estimate_text(text))
        return LLMMessage(self.role, content)

    def get_shorten_content(self, text_len: int = 0, other_len: int = 20) -> str:
        return f"Role: {self.role}, Content: {self.content.get_shorten_content(text_len, other_len)}"


class LLMMessages:
    """带预算裁剪的消息列表。

    保留第一条（思考提示词），其余只留最近的消息：条数上限与 token 预算
    双重约束，单条超预算时截断正文并在末尾提示，避免多轮思考时上下文
    线性膨胀直到撞模型上限。
    """

    def __init__(
        self,
        budget_tokens: int = 8000,
        max_messages: int = 32,
    ):
        self.messages: list[LLMMessage] = []
        self.budget_tokens = int(budget_tokens or 0)
        self.max_messages = int(max_messages or 0)

    def add_message(self, msg: LLMMessage):
        self.messages.append(msg)
        self._trim()
        return self

    def add_response(self, msg: LLMMessage):
        return self.add_message(msg)

    def _trim(self):
        if not self.messages:
            return
        if self.max_messages > 0 and len(self.messages) > self.max_messages:
            first = self.messages[0]
            self.messages = [first, *self.messages[-(self.max_messages - 1) :]]
        if len(self.messages) <= 1 or self.budget_tokens <= 0:
            return
        first = self.messages[0]
        remaining = self.budget_tokens - first.token_estimate()
        if remaining <= 0:
            # 首条提示词本身已超预算：仍然保留它，并给最新消息留一点空间。
            remaining = min(256, max(32, self.budget_tokens // 4))
        kept: list[LLMMessage] = []
        used = 0
        for msg in reversed(self.messages[1:]):
            if not kept:
                if msg.token_estimate() > remaining:
                    msg = msg.fit_to(remaining)
                kept.append(msg)
                used += msg.token_estimate()
                continue
            cost = msg.token_estimate()
            if used + cost > remaining:
                break
            kept.append(msg)
            used += cost
        self.messages = [first, *reversed(kept)]

    def get_shorten_content(self, text_len: int = 0, other_len: int = 20) -> str:
        _shorten_content = ""
        for msg in self.messages:
            _shorten_content += msg.get_shorten_content(text_len, other_len) + "\n"
        return _shorten_content


class Sys1Question:
    def __init__(
        self,
        type: str,
        instructions: str,
        criteria: dict[str, str] | list[str] | None = None,
    ):
        self.type = type
        self.instructions = instructions
        self.criteria = criteria


class Sys1Content:
    def __init__(
        self,
        state: str | list[str] | dict[str, str],
        questions: dict[str, Sys1Question],
        model: str = "auto",
    ):
        self.state = state
        self.questions = questions
        self.model = model

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "questions": {
                key: {
                    "type": q.type,
                    "instructions": q.instructions,
                    **({"criteria": q.criteria} if q.criteria is not None else {}),
                }
                for key, q in self.questions.items()
            },
            "model": self.model,
        }

    def get_shorten_content(self) -> str:
        _shorten_content = f"State: {self.state}\n"
        for key, question in self.questions.items():
            _shorten_content += f"Question {key}: {question.type}, Instructions: {question.instructions}\n"
            if question.criteria:
                _shorten_content += f"Criteria: {question.criteria}\n"
        return _shorten_content
