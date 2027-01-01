"""年终总结：日期窗口、群/个人统计与文本输出。"""

from datetime import date, datetime

import pytest
from tortoise import Tortoise, connections

from ATRI.utils.datetime import TIMEZONE


@pytest.fixture
async def statistics_db(tmp_path):
    """每个用例一套独立的统计库，避免读写真实 data/sql。"""
    from ATRI.bot.statistics import model as statistics_model

    models = (
        statistics_model.MessageStatistics,
        statistics_model.ServiceStatistics,
    )
    saved = {
        model: (model._meta.app, model._meta.default_connection) for model in models
    }
    if connections._db_config:
        await connections.close_all(discard=True)
    await Tortoise._reset_apps()
    Tortoise._inited = False
    for model in models:
        model._meta.app = None
        model._meta.default_connection = None

    await Tortoise.init(
        db_url=f"sqlite://{(tmp_path / 'statistics.sqlite3').as_posix()}",
        modules={"models": [statistics_model]},
        timezone="Asia/Shanghai",
    )
    await Tortoise.generate_schemas()
    try:
        yield statistics_model
    finally:
        await connections.close_all(discard=True)
        await Tortoise._reset_apps()
        Tortoise._inited = False
        for model, (app, conn) in saved.items():
            model._meta.app = app
            model._meta.default_connection = conn


def _at(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, 12, 0, 0, tzinfo=TIMEZONE)


async def _seed(statistics_model):
    message_model = statistics_model.MessageStatistics
    service_model = statistics_model.ServiceStatistics

    messages = [
        # 群 g1
        ("u1", "g1", _at(2024, 2, 1)),
        ("u2", "g1", _at(2024, 12, 31)),
        ("u1", "g1", _at(2025, 1, 15)),
        ("u2", "g1", _at(2025, 1, 15)),
        ("u1", "g1", _at(2025, 1, 20)),
        ("u3", "g1", _at(2025, 2, 15)),
        ("u1", "g1", _at(2025, 4, 10)),
        # 群 g2
        ("u2", "g2", _at(2025, 5, 1)),
        ("u2", "g2", _at(2025, 6, 1)),
        ("u3", "g2", _at(2025, 12, 31)),
        # 私聊
        ("u1", None, _at(2025, 3, 1)),
    ]
    for user_id, group_id, created_at in messages:
        await message_model.create(
            bot_id="bot1",
            user_id=user_id,
            group_id=group_id,
            message_type="message",
            content="hi",
            created_at=created_at,
        )

    services = [
        ("g1", "group", "聊天", _at(2024, 3, 1)),
        ("g1", "group", "聊天", _at(2025, 2, 1)),
        ("g2", "group", "帮助", _at(2025, 5, 1)),
        ("u1", "private", "聊天", _at(2025, 6, 1)),
    ]
    for target_id, target_type, service_id, created_at in services:
        await service_model.create(
            bot_id="bot1",
            service_id=service_id,
            call_type="message",
            target_id=target_id,
            target_type=target_type,
            created_at=created_at,
        )


# ------------------------------------------------------------ 日期窗口


def test_parse_target_date_accepts_common_formats():
    from ATRI.system.year_summary.data_source import parse_target_date

    assert parse_target_date("2025-12-31") == date(2025, 12, 31)
    assert parse_target_date("2025/1/5") == date(2025, 1, 5)
    assert parse_target_date("2025.2.3") == date(2025, 2, 3)
    assert parse_target_date("2025") == date(2025, 12, 31)


def test_parse_target_date_defaults_to_today():
    from ATRI.system.year_summary.data_source import parse_target_date

    today = date(2026, 11, 11)
    assert parse_target_date("", today) == today
    assert parse_target_date("   ", today) == today


@pytest.mark.parametrize("text", ["abc", "2025-13-01", "2025-02-30", "2025/1"])
def test_parse_target_date_rejects_invalid(text):
    from ATRI.system.year_summary.data_source import parse_target_date

    with pytest.raises(ValueError):
        parse_target_date(text)


def test_window_includes_last_year_in_first_three_months():
    from ATRI.system.year_summary.data_source import resolve_window

    window = resolve_window(date(2025, 3, 31))
    assert window.includes_last_year is True
    assert window.start == datetime(2024, 1, 1, tzinfo=TIMEZONE)
    assert window.end == datetime(2025, 3, 31, 23, 59, 59, 999999, tzinfo=TIMEZONE)


def test_window_uses_current_year_after_march():
    from ATRI.system.year_summary.data_source import resolve_window

    window = resolve_window(date(2025, 4, 1))
    assert window.includes_last_year is False
    assert window.start == datetime(2025, 1, 1, tzinfo=TIMEZONE)


# ------------------------------------------------------------ 群/全局统计


async def test_group_summary_includes_last_year(statistics_db):
    from ATRI.system.year_summary.data_source import (
        collect_scope_summary,
        resolve_window,
    )

    await _seed(statistics_db)
    report = await collect_scope_summary(
        bot_id="bot1",
        window=resolve_window(date(2025, 2, 15)),
        group_id="g1",
    )

    assert report.window.includes_last_year is True
    assert report.scope_kind == "group"
    assert report.message_total == 6
    assert report.user_total == 3
    assert report.service_total == 2
    assert report.active_days == 5
    assert [(entry.name, entry.count) for entry in report.top_users] == [
        ("u1", 3),
        ("u2", 2),
        ("u3", 1),
    ]
    assert [(entry.name, entry.count) for entry in report.top_services] == [("聊天", 2)]
    assert report.busiest_month is not None
    assert (report.busiest_month.name, report.busiest_month.count) == ("1 月", 3)
    assert [(entry.name, entry.count) for entry in report.hot_words] == [("hi", 6)]
    assert [(entry.name, entry.count) for entry in report.hot_sentences] == [("hi", 6)]


async def test_group_summary_after_march_excludes_last_year(statistics_db):
    from ATRI.system.year_summary.data_source import (
        collect_scope_summary,
        resolve_window,
    )

    await _seed(statistics_db)
    report = await collect_scope_summary(
        bot_id="bot1",
        window=resolve_window(date(2025, 4, 10)),
        group_id="g1",
    )

    assert report.window.includes_last_year is False
    assert report.message_total == 5
    assert report.user_total == 3
    assert report.service_total == 1
    assert report.active_days == 4
    assert report.top_services[0].name == "聊天"
    assert report.busiest_month is not None
    assert (report.busiest_month.name, report.busiest_month.count) == ("1 月", 3)


async def test_global_summary_counts_all_scopes(statistics_db):
    from ATRI.system.year_summary.data_source import (
        collect_scope_summary,
        resolve_window,
    )

    await _seed(statistics_db)
    report = await collect_scope_summary(
        bot_id="bot1",
        window=resolve_window(date(2025, 12, 31)),
        global_scope=True,
    )

    assert report.scope_kind == "global"
    assert report.message_total == 9
    assert report.user_total == 3
    assert report.group_total == 2
    assert report.service_total == 3
    assert report.active_days == 8
    assert [(entry.name, entry.count) for entry in report.top_groups] == [
        ("g1", 5),
        ("g2", 3),
    ]
    assert [(entry.name, entry.count) for entry in report.top_users] == [
        ("u1", 4),
        ("u2", 3),
        ("u3", 2),
    ]
    assert [(entry.name, entry.count) for entry in report.top_services] == [
        ("聊天", 2),
        ("帮助", 1),
    ]
    assert report.busiest_month is not None
    assert (report.busiest_month.name, report.busiest_month.count) == ("1 月", 3)
    assert [(entry.name, entry.count) for entry in report.hot_words] == [("hi", 9)]
    assert [(entry.name, entry.count) for entry in report.hot_sentences] == [("hi", 9)]


# ------------------------------------------------------------ 个人统计


async def test_personal_summary_in_group(statistics_db):
    from ATRI.system.year_summary.data_source import (
        collect_personal_summary,
        resolve_window,
    )

    await _seed(statistics_db)
    report = await collect_personal_summary(
        bot_id="bot1",
        window=resolve_window(date(2025, 2, 15)),
        user_id="u2",
        group_id="g1",
        scope_total=6,
    )

    assert report.scope_kind == "group"
    assert report.message_total == 2
    assert report.share == pytest.approx(2 / 6)
    assert report.rank == 2
    assert report.active_days == 2
    assert report.busiest_month is not None
    assert (report.busiest_month.name, report.busiest_month.count) == ("1 月", 1)
    assert report.first_message == date(2024, 12, 31)
    assert report.last_message == date(2025, 1, 15)
    assert [(entry.name, entry.count) for entry in report.hot_words] == [("hi", 2)]
    assert [(entry.name, entry.count) for entry in report.hot_sentences] == [("hi", 2)]


async def test_personal_summary_overall(statistics_db):
    from ATRI.system.year_summary.data_source import (
        collect_personal_summary,
        resolve_window,
    )

    await _seed(statistics_db)
    report = await collect_personal_summary(
        bot_id="bot1",
        window=resolve_window(date(2025, 12, 31)),
        user_id="u1",
    )

    assert report.scope_kind == "all"
    assert report.message_total == 4
    assert report.share == pytest.approx(4 / 9)
    assert report.rank == 1
    assert report.active_days == 4
    assert report.busiest_month is not None
    assert (report.busiest_month.name, report.busiest_month.count) == ("1 月", 2)
    assert report.first_message == date(2025, 1, 15)
    assert report.last_message == date(2025, 4, 10)
    assert [(entry.name, entry.count) for entry in report.hot_words] == [("hi", 4)]
    assert [(entry.name, entry.count) for entry in report.hot_sentences] == [("hi", 4)]


async def test_personal_summary_without_messages(statistics_db):
    from ATRI.system.year_summary.data_source import (
        collect_personal_summary,
        resolve_window,
    )

    await _seed(statistics_db)
    report = await collect_personal_summary(
        bot_id="bot1",
        window=resolve_window(date(2025, 12, 31)),
        user_id="nobody",
    )

    assert report.message_total == 0
    assert report.share == 0
    assert report.rank is None
    assert report.active_days == 0
    assert report.busiest_month is None
    assert report.first_message is None
    assert report.last_message is None


# ------------------------------------------------------------ 热词热句


def test_analyze_hot_texts_counts_words_and_sentences():
    from ATRI.system.year_summary.data_source import analyze_hot_texts

    report = analyze_hot_texts(
        [
            "早上好呀，今天也要加油！",
            "早上好呀",
            "晚安晚安",
            "笑死我了",
            "笑死我了",
            "/菜单",
            "https://example.com",
        ]
    )

    words = {entry.name: entry.count for entry in report.words}
    sentences = {entry.name: entry.count for entry in report.sentences}

    assert words["早上好"] == 2
    assert words["晚安"] == 2
    assert "菜单" not in words
    assert "example" not in words
    assert sentences["早上好呀"] == 2
    assert sentences["笑死我了"] == 2


def test_analyze_hot_texts_ignores_one_off_sentences():
    from ATRI.system.year_summary.data_source import analyze_hot_texts

    report = analyze_hot_texts(["只出现一次的一句话", "另一句话"])

    assert report.sentences == []


def test_analyze_hot_texts_strips_qq_rich_media_tags():
    from ATRI.system.year_summary.data_source import analyze_hot_texts

    report = analyze_hot_texts(
        [
            "<le>[reply:id=1]</le><le>[at:qq=123456]</le> 早上好",
            "<le>[reply:id=1]</le><le>[at:qq=123456]</le> 早上好",
            "<le>[image:summary=[动画表情],file=x.png,url=https://x]</le>",
            "<le>[face:id=264,raw={'faceIndex': 264}]</le>",
            "晚安 <le>[image:summary=,file=y.jpg,url=https://y]</le>",
            "晚安 <le>[image:summary=,file=y.jpg,url=https://y]</le>",
            "<le>[at:qq=123456]</le>",
            "[at:qq=123456]",
        ]
    )

    words = {entry.name: entry.count for entry in report.words}
    sentences = {entry.name: entry.count for entry in report.sentences}

    assert words["早上好"] == 2
    assert words["晚安"] == 2
    assert not {"at", "qq", "123456", "le", "image", "face"} & words.keys()
    assert sentences["早上好"] == 2
    assert sentences["晚安"] == 2


def test_analyze_hot_texts_ignores_event_artifacts():
    from ATRI.system.year_summary.data_source import analyze_hot_texts

    report = analyze_hot_texts(
        [
            "2000000005 poke 2000000006 from 100000001",
            "2000000005 poke 2000000006 from 100000001",
            "faceIndex': 264, 'faceText': '/捂脸', 'faceType': 2, 'packId",
            "self_id': 3000000001, 'user_id': 2000000007, 'time",
            "早上好",
            "早上好",
        ]
    )

    words = {entry.name: entry.count for entry in report.words}
    sentences = {entry.name: entry.count for entry in report.sentences}

    assert set(words) == {"早上好"}
    assert sentences == {"早上好": 2}


def test_analyze_hot_texts_ignores_attachment_artifacts():
    from ATRI.system.year_summary.data_source import analyze_hot_texts

    report = analyze_hot_texts(
        [
            "attachmentIndex=0",
            "attachmentIndex=0",
            'attachmentType="image/png',
            'attachmentType="image/png',
            "attachmentIndex: 0",
            "attachmentIndex: 0",
            "早上好",
            "早上好",
        ]
    )

    words = {entry.name: entry.count for entry in report.words}
    sentences = {entry.name: entry.count for entry in report.sentences}

    assert set(words) == {"早上好"}
    assert sentences == {"早上好": 2}


def test_analyze_hot_texts_ignores_markdown_cards_and_buttons():
    from ATRI.system.year_summary.data_source import analyze_hot_texts

    card = (
        "[](%7B%22version%22%3A2%7D)\n[@小明](mqqapi://markdown/mention?at_type=1)\n"
        "# 签到成功\n- 经验: 1 / 10"
    )
    button_card = (
        "## 战斗\n[普攻](mqqapi://aio/inlinecmd?command=%2F%E5%AE%A0)\n轮到你了："
    )
    le_card = "<le>[markdown:content=[](%7B%22version%22%3A2%7D)]</le>今日运势为：大吉"
    report = analyze_hot_texts(
        [
            card,
            card,
            button_card,
            button_card,
            le_card,
            le_card,
            "早上好",
            "早上好",
        ]
    )

    words = {entry.name: entry.count for entry in report.words}
    sentences = {entry.name: entry.count for entry in report.sentences}

    assert set(words) == {"早上好"}
    assert sentences == {"早上好": 2}


def test_analyze_hot_texts_ignores_button_payload_fragments():
    from ATRI.system.year_summary.data_source import analyze_hot_texts

    fragment = (
        "buttons': [{'id': 'btn_fortune', 'label': '今日运势', "
        "'visited_label': '', 'action': 'cmd'}]"
    )
    report = analyze_hot_texts([fragment, fragment, "早上好", "早上好"])

    words = {entry.name: entry.count for entry in report.words}
    sentences = {entry.name: entry.count for entry in report.sentences}

    assert set(words) == {"早上好"}
    assert sentences == {"早上好": 2}


def test_clean_text_drops_truncated_markdown_links():
    from ATRI.system.year_summary.data_source import _clean_text

    cleaned = _clean_text(
        "正常内容 [祝福（魔6）](mqqapi://aio/inlinecmd?command=%2F%E5%AE%A0"
    )

    assert cleaned == "正常内容"
    assert _clean_text("前缀 [链接](https://example.com/abc") == "前缀"


def test_analyze_hot_texts_ignores_slash_commands():
    from ATRI.system.year_summary.data_source import analyze_hot_texts

    report = analyze_hot_texts(
        [
            "/菜单",
            "  /签到",
            "／帮助",
            "<le>[at:qq=123456]</le>/年终总结",
            "早上好/晚上好",
            "早上好/晚上好",
        ]
    )

    words = {entry.name: entry.count for entry in report.words}

    assert not {"菜单", "签到", "帮助", "年终总结"} & words.keys()
    # 不以 / 开头的普通消息仍然参与统计
    assert words["早上好"] == 2


def test_analyze_hot_texts_ignores_dollar_commands_and_cards():
    from ATRI.system.year_summary.data_source import analyze_hot_texts

    report = analyze_hot_texts(
        [
            "$签到",
            "$签到",
            "$服务列表",
            "<le>[markdown:content=[](%7B%22version%22%3A2%7D)]</le>"
            "您的今日运势为：大吉",
            "<le>[markdown:content=[](%7B%22version%22%3A2%7D)]</le>"
            "您的今日运势为：大吉",
            "早上好",
            "早上好",
        ]
    )

    words = {entry.name: entry.count for entry in report.words}
    sentences = {entry.name: entry.count for entry in report.sentences}

    assert set(words) == {"早上好"}
    assert sentences == {"早上好": 2}


def test_analyze_hot_texts_normalizes_escaped_newlines():
    from ATRI.system.year_summary.data_source import analyze_hot_texts

    report = analyze_hot_texts(["第一行\\n第二行", "第一行\\n第二行"])

    words = {entry.name: entry.count for entry in report.words}
    sentences = {entry.name: entry.count for entry in report.sentences}

    assert words["第一行"] == 2
    assert words["第二行"] == 2
    assert all("\\n" not in sentence for sentence in sentences)


# ------------------------------------------------------------ 文本输出


def test_format_scope_report_group():
    from ATRI.system.year_summary.data_source import (
        ScopeReport,
        TopEntry,
        format_scope_report,
        resolve_window,
    )

    report = ScopeReport(
        window=resolve_window(date(2025, 2, 15)),
        scope_kind="group",
        scope_label="群「测试群」",
        message_total=6,
        user_total=3,
        group_total=1,
        service_total=2,
        active_days=5,
        top_users=[TopEntry("u1", 3), TopEntry("u2", 2), TopEntry("u3", 1)],
        top_services=[TopEntry("聊天", 2)],
        busiest_month=TopEntry("1 月", 3),
        hot_words=[TopEntry("哈哈", 4), TopEntry("晚安", 2)],
        hot_sentences=[TopEntry("早上好", 3)],
    )

    text = format_scope_report(report)

    assert "# 📊 2025 年度总结（含 2024 年）" in text
    assert "**群「测试群」**" in text
    assert "统计范围：2024-01-01 ~ 2025-02-15（含去年）" in text
    assert "- 💬 消息总数：**6** 条" in text
    assert "- 👥 活跃成员：**3** 人 · 人均 **2** 条" in text
    assert "- 📅 活跃天数：**5** 天" in text
    assert "- 🔥 最热闹：**1 月**（3 条）" in text
    assert "## 🏆 群活跃榜" in text
    assert "1. **u1** — 3 条" in text
    assert "## 🔧 最常用服务" in text
    assert "## 🔥 年度热词" in text
    assert "`哈哈` × 4 · `晚安` × 2" in text
    assert "## 💬 年度热句" in text
    assert "- 早上好 × 3" in text


def test_format_scope_report_global():
    from ATRI.system.year_summary.data_source import (
        ScopeReport,
        TopEntry,
        format_scope_report,
        resolve_window,
    )

    report = ScopeReport(
        window=resolve_window(date(2025, 12, 31)),
        scope_kind="global",
        scope_label="全局",
        message_total=9,
        user_total=3,
        group_total=2,
        service_total=3,
        active_days=8,
        top_groups=[TopEntry("g1", 5)],
        top_users=[TopEntry("u1", 4)],
        top_services=[TopEntry("聊天", 2)],
        busiest_month=TopEntry("1 月", 3),
    )

    text = format_scope_report(report)

    assert "# 📊 2025 年度总结" in text
    assert "**全局**" in text
    assert "- 👥 活跃用户：**3** 人 · 活跃群聊：**2** 个" in text
    assert "## 👑 最活跃的用户" in text
    assert "## 🏠 最活跃的群" in text
    assert "群活跃榜" not in text


def test_format_scope_report_handles_empty_data():
    from ATRI.system.year_summary.data_source import (
        ScopeReport,
        format_scope_report,
        resolve_window,
    )

    report = ScopeReport(
        window=resolve_window(date(2025, 4, 1)),
        scope_kind="group",
        scope_label="群 g1",
        message_total=0,
        user_total=0,
        group_total=0,
        service_total=0,
        active_days=0,
    )

    assert "还没有统计数据" in format_scope_report(report)


def test_format_personal_report_in_group():
    from ATRI.system.year_summary.data_source import (
        PersonalReport,
        TopEntry,
        format_personal_report,
        resolve_window,
    )

    report = PersonalReport(
        window=resolve_window(date(2025, 2, 15)),
        scope_kind="group",
        scope_label="群「测试群」",
        user_id="u2",
        message_total=2,
        share=2 / 6,
        rank=2,
        active_days=2,
        busiest_month=TopEntry("1 月", 1),
        first_message=date(2024, 12, 31),
        last_message=date(2025, 1, 15),
        hot_words=[TopEntry("晚安", 2)],
        hot_sentences=[TopEntry("笑死我了", 2)],
    )

    text = format_personal_report(report)

    assert "# 👤 你的 2025 年度报告（含 2024 年）" in text
    assert "**群「测试群」**" in text
    assert "- 💬 你发了 **2** 条消息，占全群 **33.3%**" in text
    assert "- 🏅 群内排名：**第 2 名** · 话题中心" in text
    assert "- 📅 活跃天数：**2** 天" in text
    assert "- 🔥 最热闹：**1 月**（1 条）" in text
    assert "- 🕐 首次发言：2024-12-31 · 最近发言：2025-01-15" in text
    assert "## 🔥 你的年度热词" in text
    assert "`晚安` × 2" in text
    assert "## 💬 你的口头禅" in text
    assert "- 笑死我了 × 2" in text


def test_format_personal_report_overall():
    from ATRI.system.year_summary.data_source import (
        PersonalReport,
        format_personal_report,
        resolve_window,
    )

    report = PersonalReport(
        window=resolve_window(date(2025, 12, 31)),
        scope_kind="all",
        scope_label="全部聊天",
        user_id="u1",
        message_total=4,
        share=4 / 9,
        rank=1,
        active_days=4,
        first_message=date(2025, 1, 15),
        last_message=date(2025, 4, 10),
    )

    text = format_personal_report(report)

    assert "# 👤 你的 2025 年度报告" in text
    assert "**全部聊天**" in text
    assert "占全部消息 **44.4%**" in text
    assert "- 🏅 全 bot 排名：**第 1 名** · 全站榜首" in text


def test_format_personal_report_handles_empty_data():
    from ATRI.system.year_summary.data_source import (
        PersonalReport,
        format_personal_report,
        resolve_window,
    )

    report = PersonalReport(
        window=resolve_window(date(2025, 12, 31)),
        scope_kind="group",
        scope_label="群 g1",
        user_id="u1",
        message_total=0,
        share=0,
        rank=None,
        active_days=0,
    )

    assert "潜水观察员" in format_personal_report(report)


# ------------------------------------------------------------ 图片模板上下文


def test_scope_report_context_group():
    from ATRI.system.year_summary.data_source import (
        ScopeReport,
        TopEntry,
        resolve_window,
        scope_report_context,
    )

    report = ScopeReport(
        window=resolve_window(date(2025, 2, 15)),
        scope_kind="group",
        scope_label="群「测试群」",
        message_total=6,
        user_total=3,
        group_total=1,
        service_total=2,
        active_days=5,
        top_users=[TopEntry("u1", 3)],
        top_services=[TopEntry("聊天", 2)],
        busiest_month=TopEntry("1 月", 3),
        hot_words=[TopEntry("哈哈", 4)],
        hot_sentences=[TopEntry("早上好", 3)],
    )

    context = scope_report_context(report)

    assert context["title"] == "2025 年度总结（含 2024 年）"
    assert context["subtitle"] == "群「测试群」 · 2024-01-01 ~ 2025-02-15（含去年）"
    assert context["empty_text"] == ""
    stats = {stat["label"]: stat for stat in context["stats"]}
    assert stats["消息总数"]["value"] == "6"
    assert stats["活跃成员"]["extra"] == "人 · 人均 2 条"
    assert stats["最热闹"]["value"] == "1 月"
    assert [section["title"] for section in context["sections"]] == [
        "群活跃榜",
        "最常用服务",
        "年度热词",
        "年度热句",
    ]
    assert context["sections"][0]["entries"][0] == {"name": "u1", "value": "3 条"}
    assert context["sections"][2]["kind"] == "words"


def test_scope_report_context_handles_empty_data():
    from ATRI.system.year_summary.data_source import (
        ScopeReport,
        resolve_window,
        scope_report_context,
    )

    report = ScopeReport(
        window=resolve_window(date(2025, 4, 1)),
        scope_kind="global",
        scope_label="全局",
        message_total=0,
        user_total=0,
        group_total=0,
        service_total=0,
        active_days=0,
    )

    context = scope_report_context(report)

    assert "还没有统计数据" in context["empty_text"]
    assert context["stats"] == []


def test_personal_report_context_in_group():
    from ATRI.system.year_summary.data_source import (
        PersonalReport,
        TopEntry,
        personal_report_context,
        resolve_window,
    )

    report = PersonalReport(
        window=resolve_window(date(2025, 2, 15)),
        scope_kind="group",
        scope_label="群「测试群」",
        user_id="u2",
        message_total=2,
        share=2 / 6,
        rank=2,
        active_days=2,
        busiest_month=TopEntry("1 月", 1),
        first_message=date(2024, 12, 31),
        last_message=date(2025, 1, 15),
        hot_words=[TopEntry("晚安", 2)],
        hot_sentences=[TopEntry("笑死我了", 2)],
    )

    context = personal_report_context(report)

    assert context["title"] == "你的 2025 年度报告（含 2024 年）"
    assert context["badge"] == "第 2 名 · 话题中心"
    stats = {stat["label"]: stat for stat in context["stats"]}
    assert stats["消息总数"]["extra"] == "条 · 占全群 33.3%"
    assert stats["首次发言"]["value"] == "2024-12-31"
    assert stats["最近发言"]["value"] == "2025-01-15"
    assert [section["title"] for section in context["sections"]] == [
        "你的年度热词",
        "你的口头禅",
    ]


def test_personal_report_context_escapes_html():
    from ATRI.system.year_summary.data_source import (
        PersonalReport,
        TopEntry,
        personal_report_context,
        resolve_window,
    )

    report = PersonalReport(
        window=resolve_window(date(2025, 12, 31)),
        scope_kind="all",
        scope_label="<b>全部聊天</b>",
        user_id="u1",
        message_total=3,
        share=3 / 9,
        rank=None,
        active_days=2,
        first_message=date(2025, 1, 5),
        last_message=date(2025, 1, 5),
        hot_sentences=[TopEntry("<script>alert(1)</script>", 2)],
    )

    context = personal_report_context(report)

    assert "&lt;b&gt;全部聊天&lt;/b&gt;" in context["subtitle"]
    assert context["sections"][0]["entries"][0]["name"].startswith("&lt;script&gt;")
    stats = {stat["label"]: stat for stat in context["stats"]}
    assert stats["发言日期"]["value"] == "2025-01-05"
    assert "首次发言" not in stats


# ------------------------------------------------------------ 昵称解析


async def test_resolve_user_display_name_prefers_lk_account(monkeypatch):
    from ATRI.system.lkapi.bot import util as lk_util
    from ATRI.system.year_summary.data_source import resolve_user_display_name

    monkeypatch.setattr(lk_util, "get_name", lambda _uid: "LK账号昵称")

    class FakeBot:
        async def get_stranger_info(self, **kwargs):
            raise AssertionError("明明有 LK 账号，不应该再去查 QQ 昵称")

    assert await resolve_user_display_name("123456", bot=FakeBot()) == "LK账号昵称"


async def test_resolve_user_display_name_falls_back_to_qq_nickname(monkeypatch):
    from ATRI.system.lkapi.bot import util as lk_util
    from ATRI.system.year_summary.data_source import resolve_user_display_name

    monkeypatch.setattr(lk_util, "get_name", lambda _uid: None)

    class FakeBot:
        async def get_stranger_info(self, user_id):
            assert user_id == 123456
            return {"nickname": "QQ昵称"}

    assert await resolve_user_display_name("123456", bot=FakeBot()) == "QQ昵称"


async def test_resolve_user_display_name_uses_group_member_nickname(monkeypatch):
    from ATRI.system.lkapi.bot import util as lk_util
    from ATRI.system.year_summary.data_source import resolve_user_display_name

    monkeypatch.setattr(lk_util, "get_name", lambda _uid: None)

    class FakeBot:
        async def get_group_member_info(self, group_id, user_id):
            assert (group_id, user_id) == (999, 123456)
            return {"nickname": "群昵称", "card": "群名片"}

        async def get_stranger_info(self, **kwargs):
            raise AssertionError("群成员信息已经足够，不应该再查陌生人信息")

    assert (
        await resolve_user_display_name("123456", bot=FakeBot(), group_id="999")
        == "群昵称"
    )


async def test_resolve_user_display_name_falls_back_to_raw_id(monkeypatch):
    from ATRI.system.lkapi.bot import util as lk_util
    from ATRI.system.year_summary.data_source import resolve_user_display_name

    monkeypatch.setattr(lk_util, "get_name", lambda _uid: None)

    class FakeBot:
        async def get_stranger_info(self, **kwargs):
            raise RuntimeError("接口失败")

    assert await resolve_user_display_name("123456", bot=FakeBot()) == "123456"


async def test_resolve_group_name_supports_group_info_and_group_list():
    from ATRI.system.year_summary.data_source import resolve_group_name

    class InfoBot:
        async def get_group_info(self, group_id):
            assert group_id == 111
            return {"group_name": "测试群"}

        async def get_group_list(self):
            raise AssertionError("已经取到群名，不需要遍历群列表")

    class ListBot:
        async def get_group_info(self, **kwargs):
            raise RuntimeError("接口失败")

        async def get_group_list(self):
            return [{"group_id": 222, "group_name": "列表群"}]

    assert await resolve_group_name("111", bot=InfoBot()) == "测试群"
    assert await resolve_group_name("222", bot=ListBot()) == "列表群"
    assert await resolve_group_name("333", bot=ListBot()) is None
    assert await resolve_group_name("111") is None


async def test_resolve_scope_display_names_replaces_user_and_group_ids(monkeypatch):
    from ATRI.system.lkapi.bot import util as lk_util
    from ATRI.system.year_summary.data_source import (
        ScopeReport,
        TopEntry,
        resolve_scope_display_names,
        resolve_window,
    )

    lk_names = {"u1": "阿一"}
    monkeypatch.setattr(lk_util, "get_name", lambda uid: lk_names.get(uid))

    class FakeBot:
        async def get_group_member_info(self, group_id, user_id):
            assert (group_id, user_id) == (999, 123456)
            return {"nickname": "群友二", "card": ""}

        async def get_group_info(self, group_id):
            assert group_id == 888
            return {"group_name": "测试群"}

    report = ScopeReport(
        window=resolve_window(date(2025, 12, 31)),
        scope_kind="global",
        scope_label="全局",
        message_total=9,
        user_total=2,
        group_total=1,
        service_total=0,
        active_days=2,
        top_users=[TopEntry("u1", 3), TopEntry("123456", 2)],
        top_groups=[TopEntry("888", 5)],
    )
    resolved = await resolve_scope_display_names(report, bot=FakeBot(), group_id="999")

    assert [(entry.name, entry.count) for entry in resolved.top_users] == [
        ("阿一", 3),
        ("群友二", 2),
    ]
    assert [(entry.name, entry.count) for entry in resolved.top_groups] == [
        ("测试群", 5)
    ]
    assert [(entry.name, entry.count) for entry in report.top_users] == [
        ("u1", 3),
        ("123456", 2),
    ]


# ------------------------------------------------------------ 服务注册


def test_registered_as_system_service():
    from ATRI.service import ServiceTools
    from ATRI.system import year_summary

    info = year_summary.plugin.get_info()

    assert info.service == "年终总结"
    assert info.type == "系统服务"
    assert "年终总结" in ServiceTools.builtin_plugins
    assert ServiceTools.service_list["年终总结"] is year_summary.plugin
