"""S15：插件静态校验脚本。"""

from pathlib import Path

from scripts import check_plugin as cp

GOOD_META = """\
name: Demo
version: 1.0.0
requires: "0.25"
"""


def _make_plugin(root: Path, init: str, meta: str | None = GOOD_META) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "__init__.py").write_text(init, encoding="utf-8")
    if meta is not None:
        (root / "meta.yml").write_text(meta, encoding="utf-8")
    return root


def _codes(issues):
    return [issue.code for issue in issues]


def test_check_plugin_accepts_clean_template(tmp_path):
    plugin = _make_plugin(
        tmp_path / "demo",
        "from ATRI.service import Service\n"
        "plugin = Service('Demo')\n"
        "hello = plugin.on_command('hello', 'say hi')\n"
        "\n"
        "@hello.handle()\n"
        "async def _():\n"
        "    await hello.send('hi')\n",
    )
    assert cp.check_plugin(plugin, check_conflicts=False) == []


def test_check_plugin_allows_direct_atri_imports(tmp_path):
    plugin = _make_plugin(
        tmp_path / "demo",
        "import ATRI\n"
        "import ATRI.log\n"
        "from ATRI.system.lkbot import user\n"
        "from ATRI.utils import now\n"
        "from ATRI.service import Service\n"
        "from ATRI.service import NotExported\n"
        "plugin = Service('Demo')\n"
        "hello = plugin.on_command('hello', 'say hi')\n",
    )
    assert cp.check_plugin(plugin, check_conflicts=False) == []
    analysis = cp.analyze_plugin(plugin)
    assert [claim.name for claim in analysis.commands] == ["hello"]


def test_check_plugin_meta_rules(tmp_path):
    plugin = _make_plugin(
        tmp_path / "demo",
        "from ATRI.service import Service\nplugin = Service('Demo')\n",
        meta="name: Demo\nversion: bad!\nframework: '0.25'\n",
    )
    issues = cp.check_plugin(plugin, check_conflicts=False)
    codes = _codes(issues)
    assert "meta-version" in codes
    assert "meta-requires" in codes
    assert "meta-legacy-requires" in codes

    missing = _make_plugin(
        tmp_path / "missing",
        "from ATRI.service import Service\nplugin = Service('Demo')\n",
        meta=None,
    )
    assert "meta-missing" in _codes(cp.check_plugin(missing, check_conflicts=False))

    deprecated = _make_plugin(
        tmp_path / "deprecated",
        "from ATRI.service import Service\nplugin = Service('Demo')\n",
        meta=("name: Demo\nversion: 1.0.0\nrequires: '0.25'\nrequires_lkapi: -1\n"),
    )
    issues = cp.check_plugin(deprecated, check_conflicts=False)
    assert _codes(issues).count("meta-lkapi-deprecated") == 1
    assert all(not issue.is_error for issue in issues)


def test_check_plugin_detects_command_duplicates_and_conflicts(tmp_path):
    plugin = _make_plugin(
        tmp_path / "demo",
        "from ATRI.service import Service\n"
        "a = Service('A').main_cmd('a')\n"
        "a.on_command('go', 'first')\n"
        "a.on_command('go', 'dup')\n"
        "b = Service('B')\n"
        "b.on_command('go', 'other', aliases={'g'})\n"
        "c = Service('C')\n"
        "c.on_command('g', 'alias conflict')\n",
    )
    analysis = cp.analyze_plugin(plugin)
    names = {claim.name for claim in analysis.commands}
    assert {"go", "g"} <= names
    issues = cp.check_plugin(plugin, check_conflicts=False)
    codes = _codes(issues)
    assert "command-duplicate" in codes
    assert "command-conflict" in codes
    assert any("A:go" in issue.message for issue in issues)
    assert any("'g'" in issue.message for issue in issues)


def test_check_plugin_handles_cmd_as_group_and_constants(tmp_path):
    plugin = _make_plugin(
        tmp_path / "demo",
        "from ATRI.service import Service\n"
        "CMD = ('farm', 'plant')\n"
        "farm = Service('Farm').main_cmd('farm')\n"
        "farm.cmd_as_group(CMD, 'plant')\n"
        "farm.cmd_as_group('harvest', 'harvest')\n",
    )
    analysis = cp.analyze_plugin(plugin)
    names = [claim.name for claim in analysis.commands]
    assert names == ["farm.farm.plant", "farm.harvest"]
    assert analysis.services == {"Farm": 3}


def test_check_plugin_detects_host_collisions(tmp_path):
    host = tmp_path / "ATRI" / "system" / "demo"
    host.mkdir(parents=True)
    (host / "__init__.py").write_text(
        "from ATRI.service import Service\n"
        "svc = Service('Host')\n"
        "svc.on_command('shared', 'host command')\n",
        encoding="utf-8",
    )
    other = tmp_path / "plugins" / "other"
    other.mkdir(parents=True)
    (other / "__init__.py").write_text(
        "from ATRI.service import Service\n"
        "svc = Service('Other')\n"
        "svc.on_command('other_cmd', 'other command')\n",
        encoding="utf-8",
    )
    plugin = _make_plugin(
        tmp_path / "plugins" / "target",
        "from ATRI.service import Service\n"
        "svc = Service('Host')\n"
        "svc.on_command('shared', 'clash')\n"
        "svc.on_command('other_cmd', 'clash')\n",
    )
    issues = cp.check_plugin(plugin, repo_root=tmp_path, check_conflicts=True)
    codes = _codes(issues)
    assert "service-conflict" in codes
    conflicts = [issue for issue in issues if issue.code == "command-conflict"]
    assert len(conflicts) == 2
    assert any("Host:shared" in issue.message for issue in conflicts)
    assert any("Other:other_cmd" in issue.message for issue in conflicts)


def test_check_plugin_validates_requires_plugins(tmp_path):
    good = _make_plugin(
        tmp_path / "good",
        "from ATRI.service import Service\nplugin = Service('Demo')\n",
        meta=(
            "name: Demo\nversion: 1.0.0\nrequires: '0.25'\n"
            "requires_plugins:\n  lkfarm: '>=1.2.0, <2.0'\n  webapi: ''\n"
        ),
    )
    assert cp.check_plugin(good, check_conflicts=False) == []

    good_list = _make_plugin(
        tmp_path / "good_list",
        "from ATRI.service import Service\nplugin = Service('Demo')\n",
        meta=(
            "name: Demo\nversion: 1.0.0\nrequires: '0.25'\n"
            "requires_plugins:\n  - lkfarm>=1.2.0\n  - webapi\n"
        ),
    )
    assert cp.check_plugin(good_list, check_conflicts=False) == []

    bad = _make_plugin(
        tmp_path / "bad",
        "from ATRI.service import Service\nplugin = Service('Demo')\n",
        meta=(
            "name: Demo\nversion: 1.0.0\nrequires: '0.25'\n"
            "requires_plugins:\n  lkfarm: '>>1.2.0'\n"
        ),
    )
    codes = _codes(cp.check_plugin(bad, check_conflicts=False))
    assert "meta-requires-plugins" in codes

    bad_type = _make_plugin(
        tmp_path / "bad_type",
        "from ATRI.service import Service\nplugin = Service('Demo')\n",
        meta=("name: Demo\nversion: 1.0.0\nrequires: '0.25'\nrequires_plugins: 123\n"),
    )
    assert "meta-requires-plugins" in _codes(
        cp.check_plugin(bad_type, check_conflicts=False)
    )


def test_check_plugin_cli_exit_codes(tmp_path, capsys):
    good = _make_plugin(
        tmp_path / "good",
        "from ATRI.service import Service\nplugin = Service('Good')\n",
    )
    assert cp.main([str(good), "--no-conflicts"]) == 0
    assert "通过" in capsys.readouterr().out

    bad = _make_plugin(
        tmp_path / "bad",
        "from ATRI.service import Service\n"
        "svc = Service('Bad')\n"
        "svc.on_command('same', 'first')\n"
        "svc.on_command('same', 'second')\n",
    )
    assert cp.main([str(bad), "--no-conflicts"]) == 1
    assert "重复声明" in capsys.readouterr().out

    assert cp.main([str(tmp_path / "missing"), "--no-conflicts"]) == 1
