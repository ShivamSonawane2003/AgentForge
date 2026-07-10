class TokenAccumulator:
    def __init__(self):
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0

    def add(self, prompt_tokens: int, completion_tokens: int):
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens
        self.total_tokens += (prompt_tokens + completion_tokens)

    def snapshot(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }



def count_tokens_fallback(
    input_text: str,
    output_text: str | None,
    model_name: str
) -> dict:
    import tiktoken

    try:
        encoding = tiktoken.encoding_for_model(model_name)
    except KeyError:
        encoding = tiktoken.get_encoding("cl100k_base")

    if not isinstance(input_text, str):
        input_text = str(input_text)
    if output_text and not isinstance(output_text, str):
        output_text = str(output_text)

    input_tokens = len(encoding.encode(input_text))
    output_tokens = len(encoding.encode(output_text)) if output_text else 0

    return {
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }


from langchain_core.language_models import BaseChatModel

class TokenTrackingLLM(BaseChatModel):
    def __init__(self, llm: BaseChatModel, accumulator: TokenAccumulator, model_name: str):
        self._llm = llm
        self._acc = accumulator
        self._model_name = model_name

    async def ainvoke(self, input, **kwargs):
        result = await self._llm.ainvoke(input, **kwargs)
        self._track_tokens(input, result)
        return result

    def invoke(self, input, **kwargs):
        result = self._llm.invoke(input, **kwargs)
        self._track_tokens(input, result)
        return result

    def _track_tokens(self, prompt, result):
        usage = getattr(result, "llm_output", {}).get("token_usage")

        # ✅ Preferred path — provider usage
        if usage:
            self._acc.add(
                usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0)
            )
            return

        # 🔁 Fallback path — tiktoken
        output_text = getattr(result, "content", None)
        manual = count_tokens_fallback(
            input_text=prompt,
            output_text=output_text,
            model_name=self._model_name
        )
        self._acc.add(
            manual["prompt_tokens"],
            manual["completion_tokens"]
        )

