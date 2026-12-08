from ilafk.core.ocr import parse_number, parse_seconds


def test_parse_number_plain():
    assert parse_number("12345") == 12345
    assert parse_number("3,450") == 3450


def test_parse_number_units():
    assert parse_number("1.2万") == 12000
    assert parse_number("3亿") == 300000000
    assert parse_number("12.5k") == 12500


def test_parse_number_none():
    assert parse_number("没有数字") is None


def test_parse_seconds_clock():
    assert parse_seconds("01:23:45") == 5025
    assert parse_seconds("12:34") == 754


def test_parse_seconds_words():
    assert parse_seconds("3天2小时") == 3 * 86400 + 2 * 3600
    assert parse_seconds("4小时12分") == 4 * 3600 + 12 * 60
    assert parse_seconds("35分") == 2100


def test_parse_seconds_none():
    assert parse_seconds("快速") is None
