"""Global hotkeys through the desktop's own custom keyboard shortcuts.

Wayland doesn't let apps grab keys themselves, so Clipdeck adds entries to the
desktop's custom shortcuts (the same thing its keyboard settings write):
  - COSMIC: its shortcuts file. Only entries described "Clipdeck: …" are touched,
    and the file is backed up before the first change.
  - GNOME (and Ubuntu's GNOME): gsettings custom keybindings named clipdeck-*.
Other desktops (KDE, …) can't be set up from here; Settings shows the command to
bind by hand instead.

A desktop shortcut for plain F8 doesn't fire while Shift is held (sprinting), so
with "any_modifiers" on, each key is also bound with Shift, Ctrl and Alt held, in
every mix. Ctrl+Alt+F-key is left out (it switches to a text console), and so is
any combo the desktop or the user already uses.
"""

from __future__ import annotations

import ast
import itertools
import os
import re
import shutil
import subprocess
from pathlib import Path

SHORTCUTS = Path.home() / ".config/cosmic/com.system76.CosmicSettings.Shortcuts/v1/custom"
LAUNCHER = Path.home() / ".local/bin/clipdeck"
TAG = "Clipdeck: "
COSMIC_DEFAULTS = [Path("/usr/share/cosmic/com.system76.CosmicSettings.Shortcuts/v1") / n
                   for n in ("defaults", "system_actions")]
BINDING = re.compile(r"modifiers:\s*\[([^\]]*)\],\s*key:\s*\"([^\"]*)\"")

MOD_NAMES = {"control": "Ctrl", "ctrl": "Ctrl", "shift": "Shift", "alt": "Alt", "super": "Super", "meta": "Super"}
KEY_NAMES = {
    " ": "space", "Space": "space", ",": "comma", ".": "period", "/": "slash", "-": "minus", "=": "equal",
    "ArrowUp": "Up", "ArrowDown": "Down", "ArrowLeft": "Left", "ArrowRight": "Right",
    "PrintScreen": "Print", "Pause": "Pause", "ScrollLock": "Scroll_Lock", "Insert": "Insert",
    "Home": "Home", "End": "End", "PageUp": "Prior", "PageDown": "Next",
}

# One entry: ( modifiers: [...], key: "...", description: Some("...") ): Action(...),
ENTRY = re.compile(r"\(\s*modifiers:\s*\[[^\]]*\],\s*key:\s*\"[^\"]*\",\s*(?:description:\s*(?:Some\(\"(?P<desc>[^\"]*)\"\)|None),\s*)?\)\s*:\s*\w+(?:\((?:\"(?:[^\"\\]|\\.)*\"|[^()])*\))?\s*,?", re.S)


def parse(combo: str) -> tuple[list[str], str] | None:
    parts = [p for p in combo.split("+") if p]
    if not parts:
        return None
    *mods, key = parts
    key = KEY_NAMES.get(key, key)
    if len(key) == 1:
        key = key.lower()
    return [MOD_NAMES.get(m.lower(), m) for m in mods], key


EXTRA_MODS = ("Shift", "Ctrl", "Alt")


def _sig(mods, key: str) -> tuple[frozenset, str]:
    return frozenset(m.lower() for m in mods), key.lower()


def label(mods: list[str], key: str) -> str:
    return "+".join([*mods, key[:1].upper() + key[1:] if len(key) == 1 else key])


def variants(combo: str, any_modifiers: bool, taken: set) -> list[tuple[list[str], str]]:
    """The (modifiers, key) pairs to bind for one hotkey: the combo itself, plus the same key
    with Shift/Ctrl/Alt held when any_modifiers is on, minus combos already in use."""
    p = parse(combo) if combo else None
    if not p:
        return []
    mods, key = p
    out = [(mods, key)]
    if any_modifiers:
        free = [m for m in EXTRA_MODS if m not in mods]
        for n in range(1, len(free) + 1):
            for extra in itertools.combinations(free, n):
                ms = [*mods, *extra]
                if "Ctrl" in ms and "Alt" in ms and re.fullmatch(r"F\d+", key):
                    continue  # Ctrl+Alt+F1..F12 switch virtual terminals
                if _sig(ms, key) in taken:
                    continue
                out.append((ms, key))
    return out


def _plan(hotkeys: dict, taken: set) -> list[tuple[str, str, str, list[str], str]]:
    """(action name, description, args, modifiers, key) for every shortcut to write."""
    taken = set(taken)
    # The keys the user picked win over another action's extra variants.
    for name, _, _ in ACTIONS:
        p = parse(hotkeys.get(name, "") or "")
        if p:
            taken.add(_sig(*p))
    rows: list = []
    for name, desc, args in ACTIONS:
        for i, (mods, key) in enumerate(variants(hotkeys.get(name, ""), hotkeys.get("any_modifiers", True), taken)):
            rows.append((name, desc if i == 0 else f"{desc} ({label(mods, key)})", args, mods, key))
            taken.add(_sig(mods, key))
    return rows


def _entry(desc: str, args: str, mods: list[str], key: str) -> str:
    mods_s = ", ".join(mods)
    cmd = f"{LAUNCHER} {args}".replace("\\", "\\\\").replace('"', '\\"')
    return (f"    (\n        modifiers: [{mods_s}],\n        key: \"{key}\",\n"
            f"        description: Some(\"{TAG}{desc}\"),\n    ): Spawn(\"{cmd}\"),\n")


class Unsupported(Exception):
    pass


ACTIONS = (("clip", "Save clip", "clip"), ("record", "Start/stop recording", "record"))


def desktop() -> str | None:
    """'cosmic', 'gnome', or None when Clipdeck can't set shortcuts on this desktop."""
    env = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    if "COSMIC" in env:
        return "cosmic"
    if any(d in env for d in ("GNOME", "UBUNTU", "UNITY")):
        return "gnome"
    if not env and SHORTCUTS.parent.parent.exists():
        return "cosmic"
    return None


def info() -> dict:
    return {"desktop": desktop(), "name": os.environ.get("XDG_CURRENT_DESKTOP", "") or "your desktop",
            "command": f"{LAUNCHER} clip", "record_command": f"{LAUNCHER} record"}


def apply(hotkeys: dict) -> list[str]:
    """Set Clipdeck's shortcuts on this desktop. Returns the combos set."""
    d = desktop()
    if d == "cosmic":
        return _apply_cosmic(hotkeys)
    if d == "gnome":
        return _apply_gnome(hotkeys)
    raise Unsupported(f"Clipdeck can't set shortcuts on {info()['name']}. "
                      f"Add one in your keyboard settings that runs: {LAUNCHER} clip")


# GNOME ------------------------------------------------------------------------

GNOME_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
GNOME_BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
GNOME_MODS = {"Ctrl": "<Control>", "Shift": "<Shift>", "Alt": "<Alt>", "Super": "<Super>"}


def _gsettings(*args: str) -> str:
    out = subprocess.run(["gsettings", *args], capture_output=True, text=True, timeout=10)
    if out.returncode != 0:
        raise OSError(out.stderr.strip() or "gsettings failed")
    return out.stdout.strip()


GNOME_TAKEN_SCHEMAS = ("org.gnome.desktop.wm.keybindings", "org.gnome.shell.keybindings",
                       "org.gnome.mutter.keybindings", "org.gnome.mutter.wayland.keybindings", GNOME_SCHEMA)
ACCEL_MODS = {"control": "Ctrl", "primary": "Ctrl", "ctrl": "Ctrl", "shift": "Shift", "alt": "Alt", "super": "Super"}


def _accel_sig(accel: str) -> tuple[frozenset, str] | None:
    mods = [ACCEL_MODS.get(m.lower(), m) for m in re.findall(r"<(\w+)>", accel)]
    key = re.sub(r"<\w+>", "", accel)
    return _sig(mods, key) if key else None


def _gnome_taken(keep: list[str]) -> set:
    """Every key combo GNOME or the user's own custom shortcuts already use."""
    taken = set()
    texts = []
    for schema in GNOME_TAKEN_SCHEMAS:
        try:
            texts.append(_gsettings("list-recursively", schema))
        except OSError:
            pass
    for path in keep:
        try:
            texts.append(_gsettings("get", f"{GNOME_SCHEMA}.custom-keybinding:{path}", "binding"))
        except OSError:
            pass
    for accel in re.findall(r"'([^']+)'", "\n".join(texts)):
        if "<" in accel or re.fullmatch(r"F\d+|\w", accel):
            sig = _accel_sig(accel)
            if sig:
                taken.add(sig)
    return taken


def _apply_gnome(hotkeys: dict) -> list[str]:
    raw = _gsettings("get", GNOME_SCHEMA, "custom-keybindings")
    current = [] if raw.startswith("@as") else ast.literal_eval(raw)
    keep = [p for p in current if not p.startswith(GNOME_BASE + "clipdeck-")]
    ours, set_ = [], []
    count: dict[str, int] = {}
    for name, desc, args, mods, key in _plan(hotkeys, _gnome_taken(keep)):
        i = count[name] = count.get(name, 0) + 1
        path = f"{GNOME_BASE}clipdeck-{name}{'' if i == 1 else f'-{i}'}/"
        schema = f"{GNOME_SCHEMA}.custom-keybinding:{path}"
        _gsettings("set", schema, "name", TAG + desc)
        _gsettings("set", schema, "command", f"{LAUNCHER} {args}")
        _gsettings("set", schema, "binding", "".join(GNOME_MODS.get(m, f"<{m}>") for m in mods) + key)
        ours.append(path)
        set_.append(label(mods, key))
    _gsettings("set", GNOME_SCHEMA, "custom-keybindings", str(keep + ours))
    return set_


# COSMIC -----------------------------------------------------------------------

def _apply_cosmic(hotkeys: dict) -> list[str]:
    text = SHORTCUTS.read_text() if SHORTCUTS.exists() else "{\n}"
    backup = SHORTCUTS.with_name("custom.before-clipdeck")
    if SHORTCUTS.exists() and not backup.exists():
        shutil.copy2(SHORTCUTS, backup)

    kept = [m.group(0).strip() for m in ENTRY.finditer(text) if not (m.group("desc") or "").startswith(TAG)]
    taken = set()
    for chunk in [*kept, *(p.read_text() for p in COSMIC_DEFAULTS if p.exists())]:
        for mods, key in BINDING.findall(chunk):
            taken.add(_sig([m.strip() for m in mods.split(",") if m.strip()], key))
    ours = []
    set_ = []
    for name, desc, args, mods, key in _plan(hotkeys, taken):
        ours.append(_entry(desc, args, mods, key))
        set_.append(label(mods, key))

    body = "".join("    " + k.rstrip(",") + ",\n" for k in kept) + "".join(ours)
    SHORTCUTS.parent.mkdir(parents=True, exist_ok=True)
    tmp = SHORTCUTS.with_suffix(".tmp")
    tmp.write_text("{\n" + body + "}")
    tmp.replace(SHORTCUTS)
    return set_
