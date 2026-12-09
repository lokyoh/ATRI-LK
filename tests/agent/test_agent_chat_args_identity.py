"""``ChatArgs`` 不解析账号 ID：传进来什么，就用什么。

曾经在构造时统一调 ``resolve_user_id``，本意是「让记忆跟着主账号走」。但记忆
与用户档案在 ``get_user_info`` / ``save_user_info`` **内部**已经各自解析了，
这里再解析一次是多余的一层，代价是把「平台上到底是谁」弄丢：

- QQ 官方是 openid（``ROBOT1.0_...``），解析后成了数字账号。拿它去 @ 人，
  平台找不到这个用户；拿它去查群昵称，也查不出来。
- OneBot 里绑定了小号的人，解析后是主账号，而群里坐着的是小号，
  ``get_group_member_list`` 里没有那个主账号。

所以这一层被删掉了。身份归一化只留在真正需要它的地方（记忆/档案的读写）。
"""


def _model():
    from ATRI.system.agent.agent import model

    return model


class FakeBot:
    self_id = "300000002"


UID = "ROBOT1.0_JJcUcNrCWCa0Rvu-II6x7KKwaR9Oc75ZzUT-GFT.cQyCUn2D"


# ------------------------------------------------------ 原样保留


def test_qq_openid_is_kept_verbatim():
    """QQ 官方的 openid 不能被解析成数字。"""
    args = _model().ChatArgs(FakeBot(), "100000001", UID, False, True)

    assert args.user_id == UID


def test_onebot_number_is_kept():
    args = _model().ChatArgs(FakeBot(), "100000001", "2000000001", False, True)

    assert args.user_id == "2000000001"


def test_id_is_normalised_to_str():
    """上游可能传 int，统一成字符串，但内容不变。"""
    args = _model().ChatArgs(FakeBot(), "100000001", 2000000001, False, True)

    assert args.user_id == "2000000001"
    assert isinstance(args.user_id, str)


def test_resolved_identity_is_gone():
    """那层解析函数已删除，不能留着让人再调一次。"""
    assert not hasattr(_model(), "resolve_identity")


def test_no_raw_user_id_duplicate():
    """user_id 本身就是原始值，不该再维护一份 raw_user_id。"""
    args = _model().ChatArgs(FakeBot(), "100000001", UID, False, True)

    assert not hasattr(args, "raw_user_id")


def test_chat_args_no_longer_imports_the_user_system():
    """构造参数不该依赖 lkbot 用户表——QQ 端未必有那个账号。"""
    import inspect

    source = inspect.getsource(_model())

    assert "resolve_user_id" not in source
    assert "user_manager" not in source


# ------------------------------------------- 归一化只发生在记忆/档案层


def test_memory_layer_still_resolves(monkeypatch):
    """反面对照：记忆读写**必须**继续按主账号归一，否则两端记忆会分裂。"""
    from ATRI.system.agent.agent import user as user_mod

    seen = []

    monkeypatch.setattr(
        user_mod.user_manager,
        "resolve_user_id",
        lambda uid: seen.append(uid) or "main-account",
    )

    class FakeTable:
        def select(self, *args, **kwargs):
            return [('{"love": 50, "familiarity": 0.0}',)]

    monkeypatch.setattr(user_mod, "user_table", FakeTable())

    user_mod.get_user_info("secondary-account")

    assert seen == ["secondary-account"], "解析在记忆层发生，而不是 ChatArgs"
