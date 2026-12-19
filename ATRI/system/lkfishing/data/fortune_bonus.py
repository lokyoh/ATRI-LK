from ATRI.system.fortune.link import (
    NEUTRAL_FISH_FORTUNE_TIER,
    fish_fortune_tier,
)

from .lucky_effect import get_fish_chance_bonus, get_fish_quality_bonus


def fortune_fish_quality_bonus(user_id: str | int | None) -> int:
    """今日运势带来的钓鱼品质修正（相对中间档计算）。"""
    tier = fish_fortune_tier(user_id)
    return get_fish_quality_bonus(tier) - get_fish_quality_bonus(
        NEUTRAL_FISH_FORTUNE_TIER
    )


def fortune_fish_chance_bonus(user_id: str | int | None) -> float:
    """今日运势带来的出鱼率修正（相对中间档计算）。"""
    tier = fish_fortune_tier(user_id)
    return get_fish_chance_bonus(tier) - get_fish_chance_bonus(
        NEUTRAL_FISH_FORTUNE_TIER
    )
