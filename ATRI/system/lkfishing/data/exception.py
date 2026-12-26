class FishingException(Exception):  # noqa: N818
    def __init__(self, message):
        self.message = message


class NoFishingRod(FishingException):
    def __init__(self):
        super().__init__(
            "未装备鱼竿，请发送 /钓鱼.装备 <鱼竿名> 或 /钓鱼.自动装备"
            "（可在 /商店列表 查看渔具商店）"
        )


class NoBait(FishingException):
    def __init__(self):
        super().__init__(
            "未装备鱼饵，请发送 /钓鱼.装备 <鱼饵名> 或 /钓鱼.自动装备"
            "（可在 /商店列表 查看渔具商店）"
        )
