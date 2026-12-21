from ..utils import log, request
from .contents import LLMContents, LLMMessages
from .model import LLMModel, LLMResponse, ModelRequestError
from .registry import ProviderSpec, register_provider
from .token import TokenUsage


async def call_func(
    model: LLMModel, content: str | LLMContents | LLMMessages
) -> LLMResponse:
    if isinstance(content, LLMContents):
        _content = []
        for part in content.contents:
            if part.type == "text":
                _content.append({"text": part.content})
        contents = [{"parts": _content}]
    elif isinstance(content, str):
        contents = [{"parts": [{"text": content}]}]
    elif isinstance(content, LLMMessages):
        contents = []
        for msg in content.messages:
            _parts = []
            for part in msg.content.contents:
                if part.type == "text":
                    _parts.append({"text": part.content})
            contents.append({"role": msg.role, "parts": _parts})
    else:
        raise TypeError
    g_c: dict = {
        "responseMimeType": "text/plain",
    }
    if model.model.startswith("gemini"):
        g_c["thinkingConfig"] = {"thinkingBudget": 0}
    elif model.model.startswith("gemma"):
        g_c["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
    response = await request.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model.model}:generateContent",
        headers={"x-goog-api-key": model.api_key, "Content-Type": "application/json"},
        json={"contents": contents, "generationConfig": g_c},
    )
    if response.status_code == 200:
        data = response.json()
        usage_dict = data["usageMetadata"]
        usage = TokenUsage(
            prompt_tokens=usage_dict["promptTokenCount"],
            output_tokens=usage_dict["candidatesTokenCount"],
            cache_hit_tokens=usage_dict.get("cachedContentTokenCount", 0),
        )
        candidate = data["candidates"][0]
        reason = str(candidate.get("finishReason") or "").lower()
        finish_reason = "length" if reason == "max_tokens" else (reason or None)
        return LLMResponse(
            content=candidate["content"]["parts"][0]["text"],
            usage=usage,
            finish_reason=finish_reason,
        )
    log.warning(f"请求失败了:{response.status_code}\n{response.text}")
    raise ModelRequestError(
        f"请求失败了:{response.status_code}\n具体信息请查看后台警告",
        status_code=response.status_code,
    )


def create_gemini_model(
    name,
    model,
    endpoint,
    api_key,
    temperature,
    data=None,
    **kwargs,
):
    return LLMModel(
        name=name,
        model=model,
        endpoint=endpoint,
        api_key=api_key,
        temperature=temperature,
        data=data,
        call_func=call_func,
        **kwargs,
    )


register_provider(
    ProviderSpec(
        key="gemini",
        label="Gemini",
        factory=create_gemini_model,
    )
)
