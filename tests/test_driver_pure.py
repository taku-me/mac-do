"""mac_do_driver の純粋な関数(AX・CGEvent を叩かない部分)の試験 (Task #7467)。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mac_do_driver as drv  # noqa: E402


@pytest.mark.parametrize("name", ["Terminal", " terminal ", "Terminal.app", "ITERM2", "cmux", "Claude"])
def test_blocked_names_are_normalized(name):
    assert drv.is_blocked_name(name)


@pytest.mark.parametrize("name", ["TextEdit", "Finder", "Notes"])
def test_ordinary_apps_are_not_blocked(name):
    assert not drv.is_blocked_name(name)


def test_terminal_bundle_id_is_blocked():
    assert "com.apple.Terminal".lower() in {b.lower() for b in drv.BLOCKED_BUNDLE_IDS}


def test_parse_combo_with_modifiers():
    code, flags = drv.parse_combo("cmd+shift+s")
    assert code == drv.KEYCODES["s"]
    assert flags & drv.MODIFIERS["cmd"]
    assert flags & drv.MODIFIERS["shift"]


def test_parse_combo_named_key():
    assert drv.parse_combo("return") == (36, 0)


@pytest.mark.parametrize("combo", ["", "nosuchkey", "hyper+a", "cmd+"])
def test_parse_combo_rejects_unknown(combo):
    with pytest.raises(drv.DriverError):
        drv.parse_combo(combo)
