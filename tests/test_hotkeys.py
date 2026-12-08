import pytest

from ilafk.core.hotkeys import parse_combo


def test_simple_function_key():
    mods, main = parse_combo("f6")
    assert mods == []
    assert main == 0x75


def test_modifier_combo():
    mods, main = parse_combo("ctrl+alt+1")
    assert mods == [0x11, 0x12]
    assert main == 0x31


def test_case_and_space_tolerant():
    mods, main = parse_combo(" Ctrl + ALT + Q ")
    assert mods == [0x11, 0x12]
    assert main == 0x51


def test_letters_and_named_keys():
    assert parse_combo("shift+space") == ([0x10], 0x20)
    assert parse_combo("f12") == ([], 0x7B)


@pytest.mark.parametrize("bad", ["", "ctrl", "ctrl+alt+a+b", "nope"])
def test_invalid_combo_raises(bad):
    with pytest.raises(ValueError):
        parse_combo(bad)
