"""速本方案（profiles.toml）读写与语义测试。"""

from __future__ import annotations

from ilafk.core.profiles import Profile, Profiles, Step


def make(tmp_path):
    return Profiles(tmp_path / "profiles.toml")


def test_roundtrip(tmp_path):
    profiles = make(tmp_path)
    profile = profiles.page("速本", create=True)
    assert isinstance(profile, Profile)
    profile.note = "冲本"
    profile.strict = True
    profile.locked_buildings = ["贸易管理中心"]
    profile.build_order = [Step("通用港口2", 4), Step("维护设备", 3)]
    profiles.active = "速本"
    profiles.save()

    loaded = make(tmp_path)
    loaded.load(force=True)
    assert loaded.active == "速本"
    profile2 = loaded.active_profile()
    assert profile2 is not None
    assert profile2.strict is True
    assert profile2.locked_buildings == ["贸易管理中心"]
    assert [step.name for step in profile2.build_order] == ["通用港口2", "维护设备"]
    assert profile2.targets() == {"通用港口2": 4, "维护设备": 3}
    # 给升级模块用的三个快捷方法
    assert loaded.order() == ["通用港口2", "维护设备"]
    assert loaded.targets()["维护设备"] == 3
    assert loaded.locked(["综合工厂"]) == ["贸易管理中心", "综合工厂"]
    assert loaded.strict() is True


def test_copy_and_delete(tmp_path):
    profiles = make(tmp_path)
    profiles.page("A", create=True).build_order = [Step("x", 1)]
    clone = profiles.copy("A", "B")
    assert clone is not None and clone.build_order[0].name == "x"
    # 深拷贝：改 B 不影响 A
    clone.build_order[0].name = "y"
    assert profiles.get("A").build_order[0].name == "x"
    profiles.active = "B"
    profiles.delete("B")
    assert profiles.get("B") is None and profiles.active == ""


def test_unique_name(tmp_path):
    profiles = make(tmp_path)
    profiles.page("速本", create=True)
    assert profiles.unique_name("速本") == "速本2"
    profiles.page("速本2", create=True)
    assert profiles.unique_name("速本") == "速本3"


def test_empty_active_means_no_profile(tmp_path):
    profiles = make(tmp_path)
    profiles.page("A", create=True)
    assert profiles.active_profile() is None
    assert profiles.order() == [] and profiles.targets() == {} and profiles.strict() is False


# ---------------- 新字段：mode / enhance / allow_unknown ----------------

_DEFAULTS_TOML = """
active = "p"

[profiles.p]
build_order = [
    { name = "仓库", target_level = 3 },
]
"""

_EXPLICIT_TOML = """
active = "p"

[profiles.p]
allow_unknown = true
build_order = [
    { name = "仓库", target_level = 3, mode = "priority" },
    { name = "某活动建筑", mode = "never" },
    { name = "船坞", target_level = 5, enhance = false },
]
"""


def test_new_fields_have_defaults(tmp_path):
    path = tmp_path / "profiles.toml"
    path.write_text(_DEFAULTS_TOML, encoding="utf-8")
    profiles = Profiles(path)
    profiles.load(force=True)
    profile = profiles.active_profile()
    assert profile is not None
    assert profile.build_order[0].mode == "normal"
    assert profile.build_order[0].enhance is True
    assert profile.allow_unknown is False
    assert profiles.allow_unknown() is False


def test_new_fields_are_read(tmp_path):
    path = tmp_path / "profiles.toml"
    path.write_text(_EXPLICIT_TOML, encoding="utf-8")
    profiles = Profiles(path)
    profiles.load(force=True)
    profile = profiles.active_profile()
    assert profile is not None
    assert profile.allow_unknown is True
    assert profiles.allow_unknown() is True
    assert profiles.modes() == {"仓库": "priority", "某活动建筑": "never", "船坞": "normal"}
    flags = {step.name: step.enhance for step in profile.build_order}
    assert flags == {"仓库": True, "某活动建筑": True, "船坞": False}


def test_unknown_mode_falls_back_to_normal(tmp_path):
    path = tmp_path / "profiles.toml"
    path.write_text(
        'active = "p"\n[profiles.p]\nbuild_order = [{ name = "仓库", target_level = 3, mode = "xxx" }]\n',
        encoding="utf-8",
    )
    profiles = Profiles(path)
    profiles.load(force=True)
    step = profiles.active_profile().build_order[0]
    assert step.mode == "normal"
    assert step.target_level == 3


def test_new_fields_roundtrip(tmp_path):
    profiles = make(tmp_path)
    profile = profiles.page("速本", create=True)
    profile.allow_unknown = True
    profile.build_order = [
        Step("仓库", 3, "priority", True),
        Step("某活动建筑", 0, "never", True),
        Step("船坞", 5, "normal", False),
    ]
    profiles.active = "速本"
    profiles.save()

    loaded = make(tmp_path)
    loaded.load(force=True)
    profile2 = loaded.active_profile()
    assert profile2 is not None
    assert profile2.allow_unknown is True
    assert [(s.name, s.target_level, s.mode, s.enhance) for s in profile2.build_order] == [
        ("仓库", 3, "priority", True),
        ("某活动建筑", 0, "never", True),
        ("船坞", 5, "normal", False),
    ]


def test_defaults_are_not_written(tmp_path):
    profiles = make(tmp_path)
    profile = profiles.page("速本", create=True)
    profile.build_order = [Step("仓库", 3)]
    profiles.active = "速本"
    profiles.save()
    text = (tmp_path / "profiles.toml").read_text(encoding="utf-8")
    assert "mode =" not in text
    assert "enhance =" not in text
    assert "allow_unknown" not in text


def test_real_config_has_new_fields(tmp_path):
    profiles = Profiles()
    profiles.load(force=True)
    profile = profiles.active_profile()
    assert profile is not None
    targets = profile.targets()
    assert targets["舰队通讯中心"] == 1
    assert profile.allow_unknown is False
    modes = profile.modes()
    assert modes["金属炼化工厂"] == "priority"
    assert modes["晶体合成工厂"] == "priority"
