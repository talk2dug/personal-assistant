"""What of a voice reply he actually hears.

Jack, 2026-10-27, a HARD requirement: Jarvis talks far too much. The headset transcript
showed why -- with the Claude CLI streaming, every bit of text the brain writes between
tool calls ("Let me check the layout first. Good, that's a 2x3 grid. Correcting the
sizes...") was read aloud. The prompt alone never stopped it, so this is enforced here:

- the opener (text before the first tool call) is spoken as it streams -- that is either
  the whole answer or a "one moment, sir";
- text written between tool calls is never spoken;
- only the last block, after the final tool call, is spoken, once the turn ends;
- each spoken part stops at MAX_SENTENCES. He can always ask for more.
"""
import re

MAX_SENTENCES = 2
_END = ".?!"
_SOURCES = re.compile(r"\n\s*Sources?:", re.IGNORECASE)     # web search's link list -- never read out


class SpokenReply:
    """Wraps a live session's on_text. claude_cli calls tool_started() when a tool call
    begins; engine.handle_message calls finish() when the turn is over."""

    def __init__(self, speak):
        self._speak = speak
        self.heard: list[str] = []
        self._held: list[str] = []
        self._tools = 0
        self._sentences = 0
        self._after_end = False       # last character said was . ? or !

    def __call__(self, piece: str) -> None:
        if self._tools == 0:
            self._say(piece)
        else:
            self._held.append(piece)

    def tool_started(self) -> None:
        self._tools += 1
        self._held = []                # that was narration; the next block replaces it

    def finish(self, whole: bool = False) -> str:
        """Speak the last block. whole=True lifts the sentence limit (a staged action's
        read-back)."""
        final = _SOURCES.split("".join(self._held))[0].strip()
        self._held = []
        if final:
            if self.heard:
                self._emit(" ")
            self._sentences, self._after_end = 0, False
            if whole:
                self._emit(final)
            else:
                self._say(final)
        return self.text

    @property
    def text(self) -> str:
        return "".join(self.heard).strip()

    def _say(self, piece: str) -> None:
        out = []
        for ch in piece:
            if self._sentences >= MAX_SENTENCES:
                break
            if ch == "\n" and not self._after_end:
                # a line break ends a sentence too (web search appends "Sources:" and a list of links)
                if "".join(self.heard[-1:] + out).strip():
                    self._sentences += 1
                    if self._sentences >= MAX_SENTENCES:
                        break
                    out.append(" ")
                continue
            if self._after_end:
                self._after_end = False
                if ch.isspace():
                    self._sentences += 1
                    if self._sentences >= MAX_SENTENCES:
                        break
            out.append(ch)
            if ch in _END:
                self._after_end = True
        if out:
            self._emit("".join(out))

    def _emit(self, text: str) -> None:
        self.heard.append(text)
        self._speak(text)


def cap(text: str, max_sentences: int = MAX_SENTENCES) -> str:
    """The same limit for a voice reply that wasn't streamed (room terminals, phone)."""
    text = _SOURCES.split(text or "")[0]
    parts = [p for p in re.split(r"(?<=[.?!])\s+|\n+", text.strip()) if p.strip()]
    return " ".join(parts[:max_sentences]).strip()
