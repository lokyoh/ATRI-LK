import json
import re
from pathlib import Path

import nonebot

from ATRI.auth import ban as auth_ban
from ATRI.bot.utils import BotUtils
from ATRI.service import ServiceTools

from ....config import AVA_URL, GROUP_AVA_URL
from .model import (
    FriendRequestResult,
    GroupDetail,
    GroupRequestResult,
    Plugin,
    ReqResult,
    Task,
    UpdateGroup,
    UserDetail,
)

MANAGE_DIR = Path(".") / "data" / "plugins" / "manage"
"""系统管理服务的请求存档目录，与 ATRI.system.manage 保持一致。"""

_GROUP_TARGET_RE = re.compile(r"\(目标群(\d+)\)$")


class ApiDataSource:
    @classmethod
    def _load_request_file(cls, file_name: str) -> dict:
        path = MANAGE_DIR / file_name
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        data = raw.get("data") if isinstance(raw, dict) else None
        return data if isinstance(data, dict) else {}

    @classmethod
    async def get_request_list(cls) -> ReqResult:
        """读取系统管理服务落盘的好友申请与群邀请。

        返回:
            ReqResult: 好友请求与群组请求列表
        """
        friends = []
        for flag, info in cls._load_request_file("friend_add.json").items():
            if not isinstance(info, dict):
                continue
            user_id = str(info.get("user_id") or "")
            friends.append(
                FriendRequestResult(
                    flag=str(flag),
                    user_id=user_id,
                    comment=str(info.get("comment") or ""),
                    time=str(info.get("time") or ""),
                    ava_url=AVA_URL.format(user_id) if user_id else "",
                )
            )
        groups = []
        for flag, info in cls._load_request_file("group_invite.json").items():
            if not isinstance(info, dict):
                continue
            user_id = str(info.get("user_id") or "")
            comment = str(info.get("comment") or "")
            match = _GROUP_TARGET_RE.search(comment)
            groups.append(
                GroupRequestResult(
                    flag=str(flag),
                    user_id=user_id,
                    comment=comment,
                    time=str(info.get("time") or ""),
                    ava_url=AVA_URL.format(user_id) if user_id else "",
                    target_group=match.group(1) if match else None,
                )
            )
        return ReqResult(friend=friends, group=groups)

    @classmethod
    def _group_disabled_services(cls, group_id: str) -> list[str]:
        disabled = []
        for service in sorted(ServiceTools.service_list):
            try:
                config = ServiceTools(service).load_service_config()
            except Exception:
                continue
            if group_id in config.disable_group:
                disabled.append(service)
        return disabled

    @classmethod
    def _apply_group_disabled_services(
        cls, group_id: str, close_plugins: list[str]
    ) -> list[str]:
        wanted = list(dict.fromkeys(str(name) for name in close_plugins))
        unknown = [name for name in wanted if name not in ServiceTools.service_list]
        if unknown:
            raise ValueError(f"未知服务：{', '.join(unknown)}")
        current = set(cls._group_disabled_services(group_id))
        target = set(wanted)
        for name in sorted(target - current):
            serv = ServiceTools(name)
            data = serv.load_service_config()
            if group_id not in data.disable_group:
                data.disable_group.append(group_id)
                serv.save_service_config(data)
        for name in sorted(current - target):
            serv = ServiceTools(name)
            data = serv.load_service_config()
            if group_id in data.disable_group:
                data.disable_group.remove(group_id)
                serv.save_service_config(data)
        return wanted

    @classmethod
    async def update_group(cls, group: UpdateGroup) -> dict:
        """更新群组开关、群内禁用服务与用户等级。

        参数:
            group: UpdateGroup

        返回:
            dict: 实际应用的变更
        """
        group_id = str(group.group_id).strip()
        if not group_id:
            raise ValueError("群号不能为空")
        if (
            group.enabled is None
            and group.close_plugins is None
            and group.user_levels is None
        ):
            raise ValueError("至少提供一个要更新的字段")
        result: dict = {"group_id": group_id}
        if group.enabled is not None:
            await auth_ban.set_group_enabled(group_id, group.enabled)
            result["enabled"] = group.enabled
        if group.close_plugins is not None:
            result["close_plugins"] = cls._apply_group_disabled_services(
                group_id, group.close_plugins
            )
        if group.user_levels is not None:
            levels: dict[str, int] = {}
            for user_id, level in group.user_levels.items():
                if level < 0:
                    raise ValueError(f"等级不能为负数：{user_id}")
                await auth_ban.set_user_level(group_id, str(user_id), int(level))
                levels[str(user_id)] = int(level)
            result["user_levels"] = levels
        return result

    @classmethod
    async def get_friend_detail(cls, bot_id: str, user_id: str) -> UserDetail | None:
        """获取好友详情

        参数:
            bot_id: bot id
            user_id: 用户id

        返回:
            UserDetail | None: 详情数据
        """
        bot = nonebot.get_bot(bot_id)
        friend_list = await BotUtils.get_friend_list(bot)
        fd = [x for x in friend_list if str(x.user_id) == str(user_id)]
        if not fd:
            return None
        like_plugin = {}
        user = fd[0]
        return UserDetail(
            user_id=user_id,
            ava_url=AVA_URL.format(user_id),
            nickname=user.nickname or "",
            remark=getattr(user, "remark", "") or "",
            is_ban=False,
            chat_count=0,
            call_count=0,
            like_plugin=like_plugin,
        )

    @classmethod
    async def __get_group_detail_like_plugin(cls, group_id: str) -> dict[str, int]:
        """获取群组喜爱的插件

        参数:
            group_id: 群组id

        返回:
            dict[str, int]: 插件与调用次数
        """
        like_plugin = {}
        return like_plugin

    @classmethod
    async def __get_group_detail_disable_plugin(cls, group: str) -> list[Plugin]:
        """获取群组禁用插件

        参数:
            group: 群组id

        返回:
            list[Plugin]: 禁用插件数据列表
        """
        disable_plugins: list[Plugin] = []
        for service in cls._group_disabled_services(str(group)):
            disable_plugins.append(
                Plugin(module=service, plugin_name=service, is_super_block=False)
            )
        return disable_plugins

    @classmethod
    async def __get_group_detail_task(cls, group: str) -> list[Task]:
        """获取群组被动技能状态

        参数:
            group: GroupConsole

        返回:
            list[Task]: 群组被动列表
        """
        task_list = []
        return task_list

    @classmethod
    async def _resolve_group_info(
        cls, group_id: str, bot_id: str | None = None
    ) -> tuple[str, int, int]:
        """从在线 Bot 获取群名称与人数，取不到时回退为空字段。"""
        bots = []
        if bot_id:
            try:
                bots.append(nonebot.get_bot(bot_id))
            except (ValueError, KeyError):
                return "", 0, 0
        else:
            try:
                bots.extend(nonebot.get_bots().values())
            except Exception:
                return "", 0, 0

        for bot in bots:
            try:
                info = await bot.get_group_info(group_id=int(group_id))
                if info:
                    return (
                        str(info.get("group_name") or ""),
                        int(info.get("member_count") or 0),
                        int(info.get("max_member_count") or 0),
                    )
            except Exception:
                pass
            try:
                group_list = await BotUtils.get_group_list(bot)
                for item in group_list:
                    if str(item.group_id) == str(group_id):
                        return item.group_name, item.member_count, item.max_member_count
            except Exception:
                continue
        return "", 0, 0

    @classmethod
    async def get_group_detail(
        cls, group_id: str, bot_id: str | None = None
    ) -> GroupDetail | None:
        """获取群组详情

        参数:
            group_id: 群组id
            bot_id: 可选，指定在线 Bot 以读取真实名称与人数

        返回:
            GroupDetail | None: 群组详情数据
        """
        group = group_id
        if not group:
            return None
        name, member_count, max_member_count = await cls._resolve_group_info(
            group_id, bot_id
        )
        like_plugin = await cls.__get_group_detail_like_plugin(group_id)
        disable_plugins: list[Plugin] = await cls.__get_group_detail_disable_plugin(
            group
        )
        task_list = await cls.__get_group_detail_task(group)
        return GroupDetail(
            group_id=group_id,
            ava_url=GROUP_AVA_URL.format(group_id, group_id),
            name=name,
            member_count=member_count,
            max_member_count=max_member_count,
            chat_count=0,
            call_count=0,
            like_plugin=like_plugin,
            level=0,
            status=not auth_ban.group_cache.is_enabled(str(group_id)),
            close_plugins=disable_plugins,
            task=task_list,
        )
