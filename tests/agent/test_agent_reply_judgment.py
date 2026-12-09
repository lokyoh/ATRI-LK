"""插话判断：状态要新鲜，输出要容错。

真实数据里 75 次判断有 6 次没按两行格式写——模型把整段分析当答案，
结论只在最后一句。按 ``startswith`` 判定会把它们一律当成「不回复」，
而埋点里看不出这是解析失败。
"""


def _jmod():
    from ATRI.system.agent.brain import reply_judgment

    return reply_judgment


def test_two_line_output_is_read_as_is():
    mod = _jmod()
    body = "回复\n原因:这是昨天答应她的事。 标签:延续"

    assert mod._parse_verdict(body) is True
    assert mod._parse_tag(body) == "延续"


def test_negative_verdict():
    mod = _jmod()

    assert mod._parse_verdict("不回复\n原因:别人在聊私事。 标签:不宜打扰") is False
    assert mod._parse_tag("不回复\n原因:别人在聊私事。 标签:不宜打扰") == "不宜打扰"


def test_leading_analysis_before_verdict_still_parses():
    """模型把分析写在前面是真实存在的：17:33:54 那条就多了一整段。"""
    mod = _jmod()
    body = (
        "根据对话历史分析，当前对话没有提及到目标角色，插话会很突兀。\n\n"
        "不回复\n"
        "原因:话题与她没有关系。 标签:不宜打扰"
    )

    assert mod._parse_verdict(body) is False


def test_pure_prose_with_trailing_conclusion_parses():
    """通篇推理、末行才落结论：能把那句读出来。"""
    mod = _jmod()
    body = "我认为应该判断为\n不回复\n理由如上"

    assert mod._parse_verdict(body) is False


def test_prose_without_conclusion_is_not_guessed():
    """整段里出现「是否需要回复」是设问，不是结论——不要替模型把话说完。

    真实数据里 11-14 11:39:26 那条就是这样：通篇推理，最后没有结论。
    旧代码按 ``startswith`` 判成 False；把它读成 True 等于凭空插一句。
    """
    mod = _jmod()
    body = (
        "我需要根据聊天历史判断目标角色（亚托莉）是否需要回复当前的聊天内容。\n"
        "让我分析一下上下文：话题涉及原神。\n"
        "但是，我需要考虑是否应该回复。"
    )

    assert mod._parse_verdict(body) is None


def test_unparseable_output_returns_none():
    """解析不出来要能区分出来，不能悄悄算成「不回复」。"""
    mod = _jmod()

    assert mod._parse_verdict("我不确定，需要更多信息") is None
    assert mod._parse_verdict("") is None


def test_negative_word_wins_over_embedded_positive():
    """「不需要回复」里含有「需要回复」，不能被当成肯定。"""
    mod = _jmod()

    assert mod._parse_verdict("不需要回复") is False


def test_negated_positive_inside_prose_is_read_as_negative():
    mod = _jmod()

    assert mod._parse_verdict("我判断他不值得回复，因为话题与她无关。") is False
    assert mod._parse_verdict("无需回复，她正在睡觉。") is False


def test_judge_prompt_uses_live_state():
    """判断层与思考层读同一份状态——否则会出现「注入空闲 / 理由说她在睡觉」。"""
    mod = _jmod()

    assert mod.state_prompt is not None
    calls = []
    mod.state_prompt = lambda: calls.append(1) or "你此刻正在空闲。"
    try:
        import asyncio

        from ATRI.system.agent.agent.telemetry import telemetry

        events = []
        original = telemetry.record
        telemetry.record = lambda event, **fields: events.append((event, fields))

        async def fake_call(*args, **kwargs):
            class Resp:
                content = "不回复\n原因:别人在聊。 标签:不宜打扰"

            return Resp()

        class FakeLLM:
            @staticmethod
            def has_slot(slot):
                return True

            @staticmethod
            async def call_agent(*args, **kwargs):
                return await fake_call()

        class Msg:
            chat_id = "100000001"

            @staticmethod
            async def get_message(bot):
                return "随便一条消息"

        class ChatMessage:
            history = []  # noqa: RUF012
            fallback_history = []  # noqa: RUF012
            image_history = ""

        mod.llm_manager = FakeLLM
        result = asyncio.run(mod.JudgmentModel.analyze(None, Msg(), [], ChatMessage()))
        assert result is False
        assert calls, "判断前必须先同步状态"
        judge = [f for e, f in events if e == "judge"]
        assert judge and judge[0]["parsed"] is True
    finally:
        telemetry.record = original
