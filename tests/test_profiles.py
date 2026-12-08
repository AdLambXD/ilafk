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
