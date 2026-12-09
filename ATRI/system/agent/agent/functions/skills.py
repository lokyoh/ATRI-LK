"""技能：列技能、取技能正文。"""

from typing import ClassVar

from ..function_calling import (
    FunctionCalling,
    FunctionCallingArg,
    FunctionCallingData,
)
from ..function_permission import FunctionScope
from ..telemetry import telemetry


class ListSkillsFunctionCalling(FunctionCalling):
    function_name = "skills"
    aliases = ("list_skills",)
    scope = FunctionScope.CHAT
    prompt_hidden = True
    description = (
        "列出你当前可查阅的全部技能与说明。技能目录通常已经写在你的提示词里；"
        "只有提示词说「还有 N 个技能未列出」时才调用本功能查完整清单。"
    )
    args: ClassVar[list[FunctionCallingArg]] = []

    @staticmethod
    async def call(data: FunctionCallingData):
        from ..skills import skill_manager

        skills = skill_manager.list_queryable()
        if not skills:
            return "当前没有可查询的技能"
        return "\n".join(
            f"{s.name}: [{s.source_label}] {s.description or '无说明'}"
            + (f"\n  何时读：{s.when_to_use}" if s.when_to_use else "")
            for s in sorted(
                skills, key=lambda item: (-int(item.priority or 0), item.name)
            )
        )


class GetSkillContentFunctionCalling(FunctionCalling):
    function_name = "skill"
    aliases = ("get_skill_content",)
    scope = FunctionScope.CHAT
    description = (
        "读取指定技能的正文。技能名来自提示词里的技能目录或 skills()。\n"
        "长技能优先用 section 按章节读；不要凭印象编造玩法。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(
            name="name", _type="str", description="技能名，来自技能目录"
        ),
        FunctionCallingArg(
            name="section",
            _type="str",
            description="(可选)章节标题或片段，如「指令列表」；只看某一节时填",
        ),
        FunctionCallingArg(
            name="offset",
            _type="int",
            description="(可选)从第几个字符开始读，默认0",
        ),
        FunctionCallingArg(
            name="limit",
            _type="int",
            description="(可选)最多读多少字，默认4000",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from ..skills import skill_manager

        name = str(data.data.get("name", "")).strip()
        if not name:
            return "请提供技能名"
        skill = skill_manager.get(name)
        if skill is None:
            available = (
                "、".join(s.name for s in skill_manager.list_queryable()) or "无"
            )
            return f"技能 {name} 不存在；当前可用技能：{available}"
        if not skill.enabled:
            return f"技能 {name} 已被停用"
        if skill.embedded:
            return f"技能 {name} 已直接写入你的提示词，无需读取"
        section = str(data.data.get("section") or "").strip()
        offset = data.data.get("offset") or 0
        limit = data.data.get("limit") or 0
        try:
            offset = int(offset)
        except (TypeError, ValueError):
            offset = 0
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 0
        text = skill_manager.read(skill, section=section, offset=offset, limit=limit)
        telemetry.record(
            "skill_read",
            name=skill.name,
            section=section or None,
            offset=offset,
            chars=len(text),
        )
        return text
