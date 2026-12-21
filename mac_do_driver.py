#!/usr/bin/env python
"""mac-do driver — ato など別のプログラムから呼ぶ、JSON 1 行を返す口(Task #7467)。

呼び方: mac-do driver <apps|list|capture|click|type|key> [引数]
出力: stdout に JSON 1 行。失敗は {"ok": false, "error": ..., "code": ...} と 0 以外の終了コード。
終了コード: 1 その他 / 2 引数の誤り(bad_args) / 3 拒否のアプリ(blocked_app) /
  4 前面にできない(not_frontmost) / 5 要素が見つからない・2 つ以上(element_changed) /
  6 アプリが無い(no_app) / 7 パスワードの欄(secure_field) / 8 ほかの操作が動いている(busy) /
  9 外付け SSD が無い(no_volume。capture の保存先は固定で、未マウントなら内蔵へ書かず止まる)
座標(x・y・cx・cy)はポイント(AX・CGEvent と同じ。左上が原点、負もありうる)。
設計: atoTerminal の dev/designs/7467-macos-computer-use-design.md の §5.4・§5.5・§5.5.1・§5.6。
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time

import ApplicationServices as AS
import Quartz

# 打った文字・押したボタンが、コードの実行・シェル・秘密の読み出し・別の機械の操作になるアプリ。
BLOCKED_APPS = {
    "Terminal", "iTerm2", "iTerm", "cmux", "Ghostty", "WezTerm", "Alacritty", "kitty", "Warp",
    "Code", "Visual Studio Code", "Cursor", "Zed", "Xcode", "Claude",
    "Script Editor", "Automator", "Shortcuts",
    "1Password", "1Password 7", "Keychain Access",
    "Screen Sharing", "Microsoft Remote Desktop", "Windows App", "VNC Viewer",
    "Jump Desktop", "TeamViewer", "AnyDesk",
}  # fmt: skip
BLOCKED_BUNDLE_IDS = {
    "com.apple.Terminal", "com.googlecode.iterm2", "com.mitchellh.ghostty",
    "com.github.wez.wezterm", "io.alacritty", "net.kovidgoyal.kitty", "dev.warp.Warp-Stable",
    "com.microsoft.VSCode", "com.todesktop.230313mzl4w4u92", "dev.zed.Zed",
    "com.apple.dt.Xcode", "com.anthropic.claudefordesktop", "com.apple.ScriptEditor2",
    "com.apple.Automator", "com.apple.shortcuts", "com.1password.1password",
    "com.apple.keychainaccess", "com.apple.ScreenSharing",
}  # fmt: skip

LOCK_PATH = os.path.expanduser("~/.cache/mac-do/act.lock")
LOCK_WAIT_SEC = 5.0
SETTLE_SEC = 0.3
FRONT_WAIT_SEC = 2.0
TYPE_CHUNK = 20
MATCH_RADIUS = 8
MAX_NODES = 6000
MAX_DEPTH = 40

EXIT_CODES = {
    "other": 1, "bad_args": 2, "blocked_app": 3, "not_frontmost": 4,
    "element_changed": 5, "no_app": 6, "secure_field": 7, "busy": 8, "no_volume": 9,
}  # fmt: skip

# capture の保存先は 1 か所に固定(指定する口は無い)。正典は
# ~/.claude/skills/app-capture/scripts/app_capture.sh の VOLUME / OUT で、2 つを同じ値に保つ。
CAPTURE_VOLUME = "/Volumes/NVME202502"
CAPTURE_DIR = "/Volumes/NVME202502/tmp/projects/atoTerminal/app-capture"

OPERABLE_ROLES = {
    "AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXTextField",
    "AXTextArea", "AXComboBox", "AXSlider", "AXMenuItem", "AXMenuBarItem", "AXRow", "AXCell",
    "AXLink", "AXTab", "AXDisclosureTriangle", "AXIncrementor",
}  # fmt: skip

# US 配列の仮想キーコード
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11,
    "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21,
    "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31,
    "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53, "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "forwarddelete": 117,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}  # fmt: skip
MODIFIERS = {
    "cmd": Quartz.kCGEventFlagMaskCommand,
    "command": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
    "option": Quartz.kCGEventFlagMaskAlternate,
    "alt": Quartz.kCGEventFlagMaskAlternate,
    "ctrl": Quartz.kCGEventFlagMaskControl,
    "control": Quartz.kCGEventFlagMaskControl,
}


class DriverError(Exception):
    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise DriverError("bad_args", message)


# ---------- 拒否のアプリ ----------


def normalize_name(name: str) -> str:
    n = name.strip()
    if n.lower().endswith(".app"):
        n = n[:-4]
    return n.strip().lower()


_BLOCKED_NORMALIZED = {normalize_name(n) for n in BLOCKED_APPS}


def is_blocked_name(name: str) -> bool:
    return normalize_name(name) in _BLOCKED_NORMALIZED


def bundle_id_of(pid: int) -> str | None:
    out = subprocess.run(
        ["lsappinfo", "info", "-only", "bundleid", str(pid)], capture_output=True, text=True
    ).stdout
    m = re.search(r'=\s*"([^"]+)"', out)
    return m.group(1) if m else None


def resolve_app(app: str) -> int:
    """拒否の確認(名前 → 起動確認 → bundle id)をして pid を返す。AX には触らない。"""
    if is_blocked_name(app):
        raise DriverError("blocked_app", f"拒否のアプリ: {app}")
    name = app.strip()
    if name.lower().endswith(".app"):
        name = name[:-4]
    pids = subprocess.run(["pgrep", "-x", name], capture_output=True, text=True).stdout.split()
    if not pids:
        raise DriverError("no_app", f"アプリ '{app}' が起動していない")
    pid = int(pids[0])
    bid = bundle_id_of(pid)
    if bid and bid.lower() in {b.lower() for b in BLOCKED_BUNDLE_IDS}:
        raise DriverError("blocked_app", f"拒否のアプリ(bundle id {bid}): {app}")
    return pid


# ---------- ロック ----------


@contextlib.contextmanager
def act_lock():
    """click・type・key と既存の mac-do のクリックが同時に動かないようにする。"""
    os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
    f = open(LOCK_PATH, "a+")
    deadline = time.time() + LOCK_WAIT_SEC
    try:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() >= deadline:
                    raise DriverError("busy", "ほかの操作が動いている(ロックが取れない)") from None
                time.sleep(0.1)
        yield
    finally:
        try:
            fcntl.flock(f, fcntl.LOCK_UN)
        finally:
            f.close()


# ---------- 前面の確認 ----------


def _activate(app: str):
    safe = app.replace("\\", "\\\\").replace('"', '\\"')
    # osascript が返らないことがあるので時間を切る
    with contextlib.suppress(subprocess.TimeoutExpired):
        subprocess.run(
            ["osascript", "-e", f'tell application "{safe}" to activate'],
            capture_output=True,
            timeout=5,
        )


def frontmost_pid() -> int | None:
    sysw = AS.AXUIElementCreateSystemWide()
    err, fa = AS.AXUIElementCopyAttributeValue(sysw, "AXFocusedApplication", None)
    if err == 0 and fa is not None:
        err, pid = AS.AXUIElementGetPid(fa, None)
        if err == 0:
            return pid
    # システム全体の AX が kAXErrorCannotComplete(-25204)を返す環境がある(2026-12-21 実測)。
    # その時は NSWorkspace の前面アプリで代える。
    try:
        import AppKit

        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return int(app.processIdentifier()) if app else None
    except Exception:
        return None


def ensure_frontmost(app: str, pid: int):
    if frontmost_pid() == pid:
        return
    _activate(app)
    deadline = time.time() + FRONT_WAIT_SEC
    while True:
        if frontmost_pid() == pid:
            return
        if time.time() >= deadline:
            raise DriverError("not_frontmost", f"'{app}' を前面にできない")
        time.sleep(0.2)


def check_front_now(app: str, pid: int, **extra):
    """CGEvent を送る直前の確かめ直し。"""
    if frontmost_pid() != pid:
        raise DriverError("not_frontmost", f"送る直前に '{app}' が前面でなくなった", **extra)


# ---------- AX の列挙 ----------


def ax_attr(el, name):
    err, val = AS.AXUIElementCopyAttributeValue(el, name, None)
    return val if err == 0 else None


def display_rects() -> list[tuple[float, float, float, float]]:
    err, ids, _n = Quartz.CGGetActiveDisplayList(16, None, None)
    rects = []
    for d in ids or []:
        b = Quartz.CGDisplayBounds(d)
        rects.append((b.origin.x, b.origin.y, b.size.width, b.size.height))
    return rects


def in_any_display(cx: float, cy: float, rects) -> bool:
    return any(x <= cx < x + w and y <= cy < y + h for x, y, w, h in rects)


def _value_str(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        return value[:60]
    if isinstance(value, (int, float)):
        return str(value)[:60]
    try:  # NSNumber 等
        if hasattr(value, "intValue") and hasattr(value, "doubleValue"):
            return str(value)[:60]
    except Exception:
        pass
    return None


def walk_app(pid: int) -> list[dict]:
    """全要素を (参照つきで) 列挙する。座標フィルタ済み・並べ替え前。"""
    app = AS.AXUIElementCreateApplication(pid)
    with contextlib.suppress(Exception):  # Electron 系は AX 木を明示要求しないと公開しない
        AS.AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)
    rects = display_rects()
    out, seen = [], [0]

    def walk(el, depth):
        if seen[0] >= MAX_NODES or depth > MAX_DEPTH:
            return
        seen[0] += 1
        role = str(ax_attr(el, "AXRole") or "")
        title = ax_attr(el, "AXTitle") or ""
        desc = ax_attr(el, "AXDescription") or ""
        value = ax_attr(el, "AXValue")
        vstr = _value_str(value)
        label = title or desc or (value[:60] if isinstance(value, str) else "")
        pos, size = ax_attr(el, "AXPosition"), ax_attr(el, "AXSize")
        if label and pos is not None and size is not None:
            okp, p = AS.AXValueGetValue(pos, AS.kAXValueCGPointType, None)
            oks, s = AS.AXValueGetValue(size, AS.kAXValueCGSizeType, None)
            if okp and oks and s.width > 1 and s.height > 1:
                cx, cy = int(p.x + s.width / 2), int(p.y + s.height / 2)
                if in_any_display(cx, cy, rects):
                    out.append(
                        {
                            "role": role,
                            "label": str(label)[:80],
                            "value": vstr,
                            "x": int(p.x),
                            "y": int(p.y),
                            "w": int(s.width),
                            "h": int(s.height),
                            "cx": cx,
                            "cy": cy,
                            "_ref": el,
                        }
                    )
        for c in ax_attr(el, "AXChildren") or []:
            walk(c, depth + 1)

    walk(app, 0)
    return out


def action_names(el) -> list[str]:
    err, names = AS.AXUIElementCopyActionNames(el, None)
    return [str(n) for n in names] if err == 0 and names else []


def public(el: dict) -> dict:
    return {k: v for k, v in el.items() if not k.startswith("_")}


def windows_of(pid: int) -> list[dict]:
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    res = []
    for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        if w.get("kCGWindowLayer") != 0:
            continue
        if w.get("kCGWindowOwnerPID") != pid:
            continue
        b = w.get("kCGWindowBounds") or {}
        res.append(
            {
                "id": int(w.get("kCGWindowNumber")),
                "x": int(b.get("X", 0)),
                "y": int(b.get("Y", 0)),
                "w": int(b.get("Width", 0)),
                "h": int(b.get("Height", 0)),
            }
        )
    return res


def biggest_window(pid: int) -> dict | None:
    ws = windows_of(pid)
    return max(ws, key=lambda w: w["w"] * w["h"]) if ws else None


def list_result(app: str, pid: int, max_n: int = 150) -> dict:
    els = walk_app(pid)
    total = len(els)
    els.sort(key=lambda e: 0 if e["role"] in OPERABLE_ROLES else 1)  # 安定ソート
    kept = els[:max_n]
    out = []
    for i, e in enumerate(kept):
        d = public(e)
        d["id"] = i
        d["actions"] = action_names(e["_ref"])
        out.append(d)
    return {
        "ok": True,
        "app": app,
        "pid": pid,
        "window": biggest_window(pid),
        "elements": out,
        "total": total,
        "truncated": total > len(kept),
    }


def refind(pid: int, role: str, label: str, cx: int, cy: int) -> dict:
    hits = [
        e
        for e in walk_app(pid)
        if e["role"] == role
        and e["label"] == label
        and abs(e["cx"] - cx) <= MATCH_RADIUS
        and abs(e["cy"] - cy) <= MATCH_RADIUS
    ]
    if len(hits) != 1:
        raise DriverError(
            "element_changed",
            f"要素が{'見つからない' if not hits else '2 つ以上ある'}: [{role}] {label} @({cx},{cy})",
            matches=len(hits),
        )
    return hits[0]


# ---------- サブコマンド ----------


def cmd_apps(a):
    counts: dict[tuple[str, int], int] = {}
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        if w.get("kCGWindowLayer") != 0:
            continue
        key = (str(w.get("kCGWindowOwnerName") or ""), int(w.get("kCGWindowOwnerPID") or 0))
        counts[key] = counts.get(key, 0) + 1
    return {
        "ok": True,
        "apps": [{"name": n, "pid": p, "windows": c} for (n, p), c in sorted(counts.items())],
    }


def cmd_list(a):
    pid = resolve_app(a.app)
    return list_result(a.app, pid, a.max)


def capture_volume_mounted() -> bool:
    """CAPTURE_VOLUME がマウント点か(未マウントだと同名のフォルダが内蔵に作られる)。"""
    try:
        return os.stat(CAPTURE_VOLUME).st_dev != os.stat("/Volumes").st_dev
    except OSError:
        return False


def capture_path(app: str) -> str:
    slug = re.sub(r"[^0-9A-Za-z]", "_", app)
    now = time.time()
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
    ms = int((now % 1) * 1000)
    return os.path.join(CAPTURE_DIR, f"{slug}_{stamp}_{ms:03d}.png")


def cmd_capture(a):
    if not capture_volume_mounted():
        raise DriverError(
            "no_volume", f"外付け SSD({CAPTURE_VOLUME})がマウントされていない。内蔵へは書かない"
        )
    pid = resolve_app(a.app)
    _activate(a.app)
    time.sleep(0.5)
    win = biggest_window(pid)
    if win is None:
        raise DriverError("other", f"'{a.app}' の画面上のウィンドウが無い")
    out = capture_path(a.app)
    os.makedirs(CAPTURE_DIR, exist_ok=True)
    r = subprocess.run(
        ["screencapture", "-x", "-o", "-l", str(win["id"]), out], capture_output=True, text=True
    )
    if r.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) == 0:
        raise DriverError("other", f"screencapture に失敗: {r.stderr.strip()}")
    return {"ok": True, "path": out, "window": win}


def _press_cgevent(app: str, pid: int, el: dict):
    import mac_do

    ensure_frontmost(app, pid)
    rects = display_rects()
    if not in_any_display(el["cx"], el["cy"], rects):
        raise DriverError("element_changed", "座標がどのディスプレイにも入らない")
    check_front_now(app, pid)
    mac_do.click(el["cx"], el["cy"])


def cmd_click(a):
    pid = resolve_app(a.app)
    with act_lock():
        el = refind(pid, a.role, a.label, a.cx, a.cy)
        method = None
        if (
            "AXPress" in action_names(el["_ref"])
            and AS.AXUIElementPerformAction(el["_ref"], "AXPress") == 0
        ):
            method = "axpress"
        if method is None:
            _press_cgevent(a.app, pid, el)
            method = "cgevent"
        time.sleep(SETTLE_SEC)
        after = list_result(a.app, pid)
    return {"ok": True, "method": method, "clicked": public(el), "after": after}


def _is_secure(el) -> bool:
    return el is not None and ax_attr(el, "AXSubrole") == "AXSecureTextField"


def cmd_type(a):
    pid = resolve_app(a.app)
    has_target = a.role is not None or a.label is not None or a.cx is not None or a.cy is not None
    if has_target and None in (a.role, a.label, a.cx, a.cy):
        raise DriverError("bad_args", "要素を指定する時は --role --label --cx --cy を全部渡す")
    with act_lock():
        el = refind(pid, a.role, a.label, a.cx, a.cy) if has_target else None
        if el is not None:
            ok = AS.AXUIElementSetAttributeValue(el["_ref"], "AXFocused", True) == 0
            if not ok:
                _press_cgevent(a.app, pid, el)
        ensure_frontmost(a.app, pid)
        appref = AS.AXUIElementCreateApplication(pid)
        focused = ax_attr(appref, "AXFocusedUIElement")
        if _is_secure(el["_ref"] if el else None) or _is_secure(focused):
            raise DriverError("secure_field", "パスワードの欄には打たない")
        typed = 0
        text = a.text
        for i in range(0, len(text), TYPE_CHUNK):
            chunk = text[i : i + TYPE_CHUNK]
            check_front_now(a.app, pid, typed=typed)
            for down in (True, False):
                ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
                Quartz.CGEventKeyboardSetUnicodeString(ev, len(chunk), chunk)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
                time.sleep(0.01)
            typed += len(chunk)
        time.sleep(SETTLE_SEC)
        value = None
        if el is not None:
            value = _value_str(ax_attr(el["_ref"], "AXValue"))
        after = list_result(a.app, pid)
    return {"ok": True, "typed": typed, "value": value, "after": after}


def parse_combo(combo: str) -> tuple[int, int]:
    parts = [p.strip().lower() for p in combo.split("+")]
    if not parts or not parts[-1]:
        raise DriverError("bad_args", f"キーの指定が空: {combo!r}")
    flags = 0
    for m in parts[:-1]:
        if m not in MODIFIERS:
            raise DriverError("bad_args", f"知らない修飾キー: {m}")
        flags |= MODIFIERS[m]
    key = parts[-1]
    if key not in KEYCODES:
        raise DriverError("bad_args", f"知らないキー名: {key}")
    return KEYCODES[key], flags


def cmd_key(a):
    code, flags = parse_combo(a.combo)
    pid = resolve_app(a.app)
    with act_lock():
        ensure_frontmost(a.app, pid)
        for down in (True, False):
            if down:
                check_front_now(a.app, pid)
            ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
            if flags:
                Quartz.CGEventSetFlags(ev, flags)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            time.sleep(0.02)
        time.sleep(SETTLE_SEC)
        after = list_result(a.app, pid)
    return {"ok": True, "combo": a.combo, "after": after}


def _reject_out(_value: str) -> str:
    raise argparse.ArgumentTypeError(f"保存先は {CAPTURE_DIR} に固定(--out は使えない)")


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="mac-do driver")
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=_Parser)
    sub.add_parser("apps")
    s = sub.add_parser("list")
    s.add_argument("--app", required=True)
    s.add_argument("--max", type=int, default=150)
    s = sub.add_parser("capture")
    s.add_argument("--app", required=True)
    s.add_argument("--out", type=_reject_out, help=argparse.SUPPRESS)
    s = sub.add_parser("click")
    s.add_argument("--app", required=True)
    s.add_argument("--role", required=True)
    s.add_argument("--label", required=True)
    s.add_argument("--cx", type=int, required=True)
    s.add_argument("--cy", type=int, required=True)
    s = sub.add_parser("type")
    s.add_argument("--app", required=True)
    s.add_argument("--text", required=True)
    s.add_argument("--role")
    s.add_argument("--label")
    s.add_argument("--cx", type=int)
    s.add_argument("--cy", type=int)
    s = sub.add_parser("key")
    s.add_argument("--app", required=True)
    s.add_argument("--combo", required=True)
    return p


COMMANDS = {
    "apps": cmd_apps,
    "list": cmd_list,
    "capture": cmd_capture,
    "click": cmd_click,
    "type": cmd_type,
    "key": cmd_key,
}


def main(argv: list[str]) -> None:
    try:
        a = build_parser().parse_args(argv)
        result = COMMANDS[a.cmd](a)
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(0)
    except DriverError as e:
        body = {"ok": False, "error": e.message, "code": e.code, **e.extra}
        print(json.dumps(body, ensure_ascii=False))
        sys.exit(EXIT_CODES.get(e.code, 1))
    except SystemExit:
        raise
    except Exception as e:  # 想定外は code=other
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}", "code": "other"},
                         ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
