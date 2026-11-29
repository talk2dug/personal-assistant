"""Headset commands Jarvis sends himself, during a live headset session.

The headset's own commands are matched from his exact words (live_voice.match_command) --
right for speed, but speech-to-text hears "mat" as "matte", "Matt" and "map", and the brain,
told the headset handles those itself, answered "set the matte" with "I can't trigger that
one myself" (2026-10-13). This lets it: the headset_command tool queues a command here, and
the live session sends it to the headset at the end of the turn.

Everything runs in the web process -- the live route and every tool call (the Claude CLI's
bridge forwards its calls there) -- so a lock and two dicts are the whole channel.
"""
import threading

from .live_voice import _COMMAND_RES, _PHONE_RES

_lock = threading.Lock()
_sessions: dict[int, int] = {}          # user id -> open headset sessions
_queued: dict[int, list[str]] = {}

# The Quest's commands, then the iPhone app's (navigate / navigate_stop): every live client
# gets whatever is queued and ignores the names that aren't its own.
NAMES = list(dict.fromkeys(name for name, _, _ in _COMMAND_RES + _PHONE_RES))
# The ones whose spoken form carries a value ("set up the BUILD mat", "navigate to HOME DEPOT").
TAKES_ARG = {name for name, regex, _ in _COMMAND_RES + _PHONE_RES if regex.groups}


def connected(user_id: int) -> None:
    with _lock:
        _sessions[user_id] = _sessions.get(user_id, 0) + 1


def disconnected(user_id: int) -> None:
    with _lock:
        left = _sessions.get(user_id, 0) - 1
        if left > 0:
            _sessions[user_id] = left
        else:
            _sessions.pop(user_id, None)
            _queued.pop(user_id, None)


def queue(user_id: int, command: str, arg: str | None = None) -> dict:
    command = (command or "").strip()
    if command not in NAMES:
        return {"ok": False, "error": f"no headset command {command!r}; known: {', '.join(NAMES)}"}
    arg = (arg or "").strip()
    if arg and command not in TAKES_ARG:
        return {"ok": False, "error": f"{command} takes no argument"}
    with _lock:
        if not _sessions.get(user_id):
            return {"ok": False, "error": "he isn't in the headset right now -- it only takes commands "
                                          "during a live headset conversation"}
        _queued.setdefault(user_id, []).append(f"{command}:{arg}" if arg else command)
    return {"ok": True, "queued": command, "note": "the headset runs it as soon as you finish speaking"}


def drain(user_id: int) -> list[str]:
    with _lock:
        return _queued.pop(user_id, [])
