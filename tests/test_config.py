import tomllib

from ilafk.core.config import Config


def test_config_read_write(tmp_path):
    (tmp_path / "app.toml").write_text("[window]\nprocess = \"a.exe\"\n", encoding="utf-8")
    cfg = Config(root=tmp_path)
    assert cfg.app["window"]["process"] == "a.exe"

    cfg.set("upgrade", {"module": {"enabled": True}})
    with (tmp_path / "upgrade.toml").open("rb") as fh:
        data = tomllib.load(fh)
    assert data["module"]["enabled"] is True


def test_config_missing_section_is_empty(tmp_path):
    cfg = Config(root=tmp_path)
    assert cfg.get("mines") == {}


def test_region_save_and_load(tmp_path, monkeypatch):
    import ilafk.core.config as config_module

    regions = tmp_path / "regions.toml"
    monkeypatch.setattr(config_module, "REGIONS_FILE", regions)
    cfg = Config(root=tmp_path)
    cfg.save_region("btn_onekey", [0.1, 0.2, 0.3, 0.4], template="btn_onekey.png")
    assert cfg.region("btn_onekey") == [0.1, 0.2, 0.3, 0.4]
