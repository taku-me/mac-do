"""mac_do_driver の純粋な関数(AX・CGEvent を叩かない部分)の試験 (Task #7467)。"""

from __future__ import annotations

import re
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


def test_capture_parser_rejects_out():
    with pytest.raises(drv.DriverError) as exc:
        drv.build_parser().parse_args(["capture", "--app", "TextEdit", "--out", "/tmp/x.png"])
    assert exc.value.code == "bad_args"


def test_capture_parser_accepts_app_only():
    a = drv.build_parser().parse_args(["capture", "--app", "TextEdit"])
    assert a.app == "TextEdit"


def test_capture_dir_matches_app_capture_sh():
    script = Path.home() / ".claude/skills/app-capture/scripts/app_capture.sh"
    if not script.is_file():
        # 正典の app_capture.sh は MacBook にだけある(mini の local_ci には無い)
        pytest.skip(f"app_capture.sh が無い: {script}")
    text = script.read_text(encoding="utf-8")
    volume = re.search(r'^VOLUME="([^"]+)"', text, re.M).group(1)
    out = re.search(r'^OUT="([^"]+)"', text, re.M).group(1)
    assert out.replace("$VOLUME", volume) == drv.CAPTURE_DIR
    assert drv.CAPTURE_DIR.startswith(drv.CAPTURE_VOLUME + "/")


def test_capture_path_is_under_capture_dir_and_slugged():
    p = drv.capture_path("My App/1")
    assert p.startswith(drv.CAPTURE_DIR + "/My_App_1_")
    assert re.fullmatch(r"My_App_1_\d{8}_\d{6}_\d{3}\.png", Path(p).name)


@pytest.mark.parametrize("combo", ["", "nosuchkey", "hyper+a", "cmd+"])
def test_parse_combo_rejects_unknown(combo):
    with pytest.raises(drv.DriverError):
        drv.parse_combo(combo)
