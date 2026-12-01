"""Live voice: one continuous, interruptible conversation with Jarvis.

Jack, 2026-10-10, about the Quest 3 headset: *"when I'm in the quest I want full audio chat
with him. Continuous."* A hand gesture starts the conversation; saying "we're done" or
"talk to you later" ends it. In between there is no wake word and no push-to-talk.

Every other voice surface takes turns. The Pi terminals record a whole sentence, upload it
and wait for a finished WAV; the brain wrote its entire reply before a word of it was
synthesised. A question for the brain measured ~7 s before Jarvis said anything. That is
fine for "turn on the lights" and a walkie-talkie for a conversation. Here instead:

- audio streams in continuously and the session's own VAD decides when he has finished a
  thought (END_SILENCE_MS of quiet), so transcription starts the moment he stops;
- the brain streams its reply (engine.handle_message's on_text) and each sentence is spoken
  as soon as it is finished (tts.SpeechChunker), synthesised while the previous one plays;
- talking over Jarvis stops him: the client is told to drop its audio, the brain subprocess
  is killed, and the conversation record is trimmed to what he actually heard.

Transport-agnostic on purpose -- routes/live.py binds it to a WebSocket -- so the whole
conversation logic is testable without a socket, a microphone or a model.

Wire protocol (the client's half):
  binary            16 kHz mono signed 16-bit PCM, any frame size
  {"type":"start"}  the gesture: open the conversation
  {"type":"end"}    close it (gesture, headset taken off, app closing)
  {"type":"played","seq":n}  finished playing reply chunk n (optional; keeps timing honest)
  {"type":"text","text":...} a typed turn, same path as a spoken one
and the server's:
  {"type":"state","state":"idle|listening|thinking|speaking"}
  {"type":"hearing"}         speech started (orb feedback)
  {"type":"heard","text":...} what he said, transcribed
  {"type":"say","seq":n,"text":...,"audio":bool}  followed by one binary WAV if audio
  {"type":"stop_audio"}      he talked over Jarvis: drop what's playing and anything queued
  {"type":"ended","reason":"goodbye|client|silence"}
"""
from __future__ import annotations

import asyncio
import base64
import collections
import io
import logging
import random
import re
import threading
import time
import wave
from dataclasses import dataclass, field

import numpy as np

from .tts import Speaker, SpeechChunker

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
FRAME = 512                      # Silero's frame: 32 ms at 16 kHz
FRAME_MS = FRAME * 1000 // SAMPLE_RATE

# Quiet that ends his turn. Shorter and he gets cut off mid-thought at every comma; longer
# and every reply starts that much later. Configurable per session (cfg.live_end_silence_ms).
END_SILENCE_MS = 600
# Voiced audio needed before a sound counts as him speaking -- and as an interruption. A
# cough, a click or a door is shorter than this.
ONSET_MS = 250
# Abandon a would-be onset after this much quiet.
ABANDON_MS = 300
# Audio kept from just before the onset, so the first syllable isn't clipped.
PREROLL_MS = 300
# Trailing quiet kept on an utterance; whisper does better with a little room.
TAIL_MS = 200
# Nobody talks for 30 s straight to an assistant; past it, cut the utterance anyway.
MAX_UTTERANCE_MS = 30_000
# An utterance that ends mid-sentence ("...might have broken the") waits this long for him to
# carry on before it's answered. Finished sentences don't wait at all.
CONTINUE_WAIT_S = 1.6
# The same headset button again within this long is a double press, not a second question.
BUTTON_REPEAT_S = 10.0
SPEECH_P, SILENCE_P = 0.5, 0.35

# How long the conversation stays open with nobody speaking before it closes itself.
IDLE_TIMEOUT_S = 600

FAREWELLS = ("Talk to you later, sir.", "Sounds good. I'll be here, sir.", "Alright, sir. Talk soon.")

_VAD_SESSION = None
_VAD_LOCK = threading.Lock()


def load_vad():
    """Silero, as shipped inside faster-whisper (it's what vad_filter runs), loaded once.
    onnxruntime sessions are safe to share between threads; the recurrent state is passed
    in per call, so every StreamingVAD keeps its own."""
    global _VAD_SESSION
    with _VAD_LOCK:
        if _VAD_SESSION is None:
            from faster_whisper.vad import get_vad_model
            _VAD_SESSION = get_vad_model().session
        return _VAD_SESSION


class StreamingVAD:
    """Speech probability per 32 ms frame, keeping Silero's state between frames.

    faster-whisper's own wrapper resets that state on every call (it is built for whole
    files), so a live stream drives the ONNX session directly."""

    def __init__(self, session=None):
        self._session = session or load_vad()
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), np.float32)
        self._c = np.zeros((1, 1, 128), np.float32)
        self._context = np.zeros(64, np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        x = np.concatenate([self._context, frame.astype(np.float32)])[None, :]
        out, self._h, self._c = self._session.run(None, {"input": x, "h": self._h, "c": self._c})
        self._context = frame[-64:].astype(np.float32)
        return float(np.ravel(out)[0])


class Endpointer:
    """Turns a continuous stream of audio into utterances.

    feed() returns events: ("onset", None) once he has really started speaking (ONSET_MS of
    voice -- the moment that counts as an interruption), then ("utterance", samples) once he
    has stopped for end_silence_ms. Anything shorter than an onset is dropped as noise.
    """

    def __init__(self, vad, end_silence_ms: int = END_SILENCE_MS):
        self._vad = vad
        self._end_frames = max(1, end_silence_ms // FRAME_MS)
        self._onset_frames = max(1, ONSET_MS // FRAME_MS)
        self._abandon_frames = max(1, ABANDON_MS // FRAME_MS)
        self._tail_frames = TAIL_MS // FRAME_MS
        self._max_frames = MAX_UTTERANCE_MS // FRAME_MS
        self.reset()

    def reset(self) -> None:
        self._rest = np.zeros(0, np.float32)
        self._preroll = collections.deque(maxlen=max(1, PREROLL_MS // FRAME_MS))
        self._buf: list[np.ndarray] = []
        self._state = "quiet"
        self._voiced = 0
        self._quiet_run = 0
        if hasattr(self._vad, "reset"):
            self._vad.reset()

    @property
    def speaking(self) -> bool:
        return self._state == "speech"

    def feed(self, samples: np.ndarray) -> list[tuple[str, np.ndarray | None]]:
        events = []
        data = np.concatenate([self._rest, samples.astype(np.float32)])
        whole = len(data) // FRAME * FRAME
        self._rest = data[whole:]
        for i in range(0, whole, FRAME):
            event = self._frame(data[i:i + FRAME])
            if event:
                events.append(event)
        return events

    def _frame(self, frame: np.ndarray):
        p = self._vad(frame)
        if self._state == "quiet":
            self._preroll.append(frame)
            if p >= SPEECH_P:
                self._state, self._buf = "maybe", list(self._preroll)
                self._voiced, self._quiet_run = 1, 0
            return None
        self._buf.append(frame)
        if self._state == "maybe":
            if p >= SPEECH_P:
                self._voiced += 1
                self._quiet_run = 0
            elif p < SILENCE_P:
                self._quiet_run += 1
            if self._voiced >= self._onset_frames:
                self._state, self._quiet_run = "speech", 0
                return ("onset", None)
            if self._quiet_run >= self._abandon_frames:
                self._state, self._buf = "quiet", []
                self._preroll.clear()
            return None
        # in speech
        self._quiet_run = self._quiet_run + 1 if p < SILENCE_P else 0
        if self._quiet_run >= self._end_frames or len(self._buf) >= self._max_frames:
            keep = len(self._buf) - max(0, self._quiet_run - self._tail_frames)
            audio = np.concatenate(self._buf[:keep])
            self._state, self._buf, self._quiet_run = "quiet", [], 0
            self._preroll.clear()
            return ("utterance", audio)
        return None


# --- ending the conversation --------------------------------------------------------------

# Deliberately narrow. Jack named "we're done" and "I'll talk to you later"; anything that
# might also be an ordinary answer mid-conversation stays out -- "I'm done" is what you say
# when Jarvis asked you to tell him once the wire is in, and "that's it" answers "is that
# the one?". Words around the phrase may only be fillers like "okay", "thanks", "Jarvis".
_FILLERS = (r"okay|ok|alright|all right|well|so|um|uh|yeah|yep|cool|great|perfect|thanks|"
            r"thank you|jarvis|buddy|man|for now|then|again|anyway|sir")
_GOODBYES = (r"we'?re (?:all )?done(?: here)?(?: for (?:now|today|tonight))?|we are done|"
             r"(?:i'?ll )?talk (?:to you )?(?:later|soon|tomorrow)|"
             r"(?:i'?ll )?(?:see|catch) you(?: later| soon| tomorrow)?|"
             r"that'?s all for (?:now|today|tonight)|that'?ll be all|that will be all|"
             r"good ?bye|bye(?: bye)?|later|good ?night|signing off|over and out|"
             r"end (?:the )?conversation|stop listening")
_GOODBYE_RE = re.compile(rf"^(?:(?:{_FILLERS}) )*(?:{_GOODBYES})(?: (?:{_FILLERS}|{_GOODBYES}))*$")


def is_goodbye(text: str) -> bool:
    words = re.sub(r"[^a-z' ]+", " ", (text or "").lower().replace("’", "'"))
    words = re.sub(r"\s+", " ", words).strip()
    return bool(words) and bool(_GOODBYE_RE.match(words))


# --- headset commands ------------------------------------------------------------------------
# Things he says to the HEADSET rather than to Jarvis's brain: they move the UI, so they must be
# instant and exact, and a model round trip adds nothing but seconds. Same rule as goodbyes:
# the whole utterance must be the command, give or take fillers.
_CMD_FILLERS = _FILLERS + r"|please|hey|can you|could you|would you|go ahead and|now|for me|real quick|right|let's|lets|let us"
_COMMANDS = [
    ("desk_here",
     r"(?:set|put|make|place|move) (?:up )?(?:my|the) desk(?: up)? (?:right |over )?here|my desk is (?:right )?here|"
     r"this is (?:my|the) desk|desk here|set (?:my|the) desk",
     "Desk set, sir."),
    ("desk_draw",
     r"(?:let me |i'?ll |i want to )?(?:draw|mark|outline|trace) (?:out )?(?:my|the) desk(?: area)?|"
     r"(?:draw|mark) (?:my|the) (?:desk )?area",
     "Go ahead, sir. Pinch one corner of the desk and drag to the opposite corner."),
    ("desk_clear", r"(?:forget|clear|remove|reset|delete) (?:my|the) desk", "Desk cleared, sir."),
    ("board_show",
     r"(?:show|open|bring up|pull up) (?:me )?(?:my|the) (?:board|dashboard|panels|ui|command center|stuff)",
     "Here's the board, sir."),
    ("board_hide",
     r"(?:hide|close|put away|clear) (?:my|the) (?:board|dashboard|panels|ui|command center)",
     "Board's away, sir."),
    ("come_here", r"(?:come|get) (?:over )?here|come back|follow me", "Right here, sir."),
    ("board_reset",
     r"(?:reset|tidy|straighten|put back) (?:up )?(?:my |the )?(?:board|panels|layout|desk layout)(?: back)?",
     "Board's back to the way it was, sir."),
    ("doc_next", r"(?:next|turn the) page|page down|flip the page", "Next page."),
    ("doc_prev", r"(?:previous|last) page|page up|(?:go )?back a page", "Previous page."),
    ("doc_page", r"(?:go to |show me |turn to |open )?page (\d{1,4})", "Page {arg}."),
    ("doc_close", r"(?:close|hide|put away) (?:the |that |this )?(?:document|manual|diagram|drawing|datasheet|pdf|schematic)",
     "Closing it, sir."),
    # Recording what he sees in the headset (HeadsetRecorder.cs; routes/headset_recordings.py).
    ("record_start", r"(?:start|begin) (?:a |the )?(?:screen |video )?record(?:ing)?(?: (?:this|my (?:screen|view)|what i see))?|"
                     r"record (?:this|my (?:screen|view)|what i(?:'m| am)? (?:see|seeing))", "Starting the recording, sir."),
    ("record_stop", r"(?:stop|end|finish|save) (?:the )?(?:screen |video )?record(?:ing)?|stop recording", "Stopping the recording."),
    # Jarvis's movable keyboard for the browser / PC screen (JarvisKeyboard.cs).
    ("keyboard_show", r"(?:show|open|bring up|pull up|give me|hide|close) (?:me )?(?:the |a |my )?keyboard", "Keyboard."),
    # Over-the-air update of the headset app itself (AppUpdater.cs; routes/headset_app.py).
    ("app_update", r"(?:update|upgrade) (?:yourself|jarvis|the (?:headset )?app)(?: now)?|"
                   r"(?:install|get) (?:the )?(?:new|latest) (?:build|version|update)",
     "Checking for a new build, sir."),
    # The print farm as little printers in the room (FarmView.cs; routes/printers.py).
    ("farm_show", r"(?:show|open|bring up|pull up|put up) (?:me )?(?:my |the |all (?:of )?(?:my |the )?)?(?:3d |three d )?"
                  r"(?:printers|print(?:er)? farm|printer fleet|print fleet)",
     "Here's the print farm, sir."),
    ("farm_hide", r"(?:hide|close|put away) (?:my |the )?(?:3d |three d )?(?:printers|print(?:er)? farm|printer fleet|print fleet)",
     "Done, sir."),
    # The design studio bench (StudioBench.cs; core/studio*.py).
    ("studio_open", r"(?:open|show|start|bring up|pull up) (?:up )?(?:the |my )?(?:design )?studio", "The studio's open, sir."),
    ("studio_close", r"(?:close|hide|put away|shut) (?:down )?(?:the |my )?(?:design )?studio", "Studio closed, sir."),
    ("models_show",
     r"(?:show|open|bring up|pull up) (?:me )?(?:my |the )?(?:3d|three d) (?:models?|designs?|viewer)|"
     r"(?:show|open) (?:me )?(?:my |the )?(?:model|design) viewer",
     "Here are your models, sir."),
    ("models_hide", r"(?:close|hide|put away) (?:the |my )?(?:3d |three d )?(?:model|models|design|designs|model viewer)",
     "Done, sir."),
    # The head-tracked gimbal (HeadGimbal.cs; core/gimbal.py).
    ("gimbal_on", r"(?:start )?track(?:ing)? my head|head (?:control|tracking) on|(?:take )?control (?:of )?the gimbal|"
                  r"(?:start|turn on) (?:the )?(?:gimbal|head (?:control|tracking))",
     "Head control on, sir. Wherever you're looking is centre."),
    ("gimbal_off", r"stop (?:tracking(?: my head)?|head (?:control|tracking)|the gimbal|following(?: my head)?)|"
                   r"head (?:control|tracking) off|(?:release|let go of) the gimbal|(?:turn off|stop) (?:the )?gimbal",
     "Gimbal holding, sir."),
    ("gimbal_center", r"(?:re-? ?)?cent(?:er|re) (?:the )?(?:gimbal|camera|view)|recent(?:er|re)",
     "Centred, sir."),
    # Wall art (WallArt.cs): metal prints designed for a real wall.
    ("wall_draw", r"(?:let'?s )?(?:design|make|create|do) (?:some )?(?:art |a piece |metal prints? )?(?:for )?(?:this|that|the|my) wall"
                  r"|(?:draw|mark|measure|outline) (?:the |this |my )?(?:wall|art area|print area)",
     "Pinch one corner of the area on the wall, sir, then the opposite corner."),
    ("wall_show", r"(?:show|bring up|put up|open) (?:me )?(?:the |my )?(?:wall art|wall piece|metal prints?|prints on the wall)",
     "Here it is, sir."),
    ("wall_hide", r"(?:hide|close|take down|put away) (?:the |my )?(?:wall art|wall piece|metal prints?|prints on the wall)",
     "Taken down, sir."),
    # Naming the room he's standing in (RoomScale.cs): the headset pins it and tells Jarvis where he is.
    ("room_here", r"(?:this is|we'?re in|i'?m in|call this|this room is|name this) (?:the |my |our )?"
                  r"((?:living|dining|laundry|art|guest|bath|family|game|spare|front|back|craft|print|music|sewing|work|bed)? ?"
                  r"(?:room|office|kitchen|bedroom|garage|hallway|hall|bathroom|den|study|workshop|shop|studio|basement|attic|porch))",
     "Got it, sir. This is the {arg}."),
    # His white desk mats as build / touch surfaces (MatManager.cs).
    ("mat_setup", r"(?:set ?up|set|teach|add|calibrate|register|map) (?:a |the |my |this |another |new )?(?:(?!mouse\b)([a-z]+) )?(?:mat|matt|matte|map|mouse ?pad|pad)"
                  r"(?: please)?",
     "Rest a fingertip on the front-left corner of the mat, sir."),
    ("mat_cancel", r"(?:cancel|stop|never mind) (?:the )?(?:mat|matt|matte|mouse ?pad) (?:set ?up|setup)", "Cancelled, sir."),
    ("desk_draw_cancel", r"(?:stop|cancel|quit) (?:the )?(?:drawing|desk drawing|drawing (?:the |my )?desk)", "Stopped drawing, sir."),
    ("mat_show", r"(?:show|where are|see) (?:me )?(?:my |the )?(?:mats|matts|mattes|mouse ?pads|pads)", "Here they are, sir."),
    ("mat_forget", r"(?:forget|clear|delete|remove) (?:all )?(?:my |the )?(?:mats|matts|mattes|mouse ?pads)", "Mats forgotten, sir."),
    # Hands only: no rays, just touch (HandInput.RaysEnabled).
    ("pointers_off", r"(?:turn |switch )?(?:the )?(?:pointers?|rays?|lasers?|beams?) off|(?:turn |switch )off (?:the )?(?:pointers?|rays?|lasers?)|"
                     r"hide (?:the )?(?:pointers?|rays?|lasers?)|hands only",
     "Pointers off, sir. Just your hands."),
    ("pointers_on", r"(?:turn |switch )?(?:the )?(?:pointers?|rays?|lasers?) (?:back )?on|(?:turn |switch )on (?:the )?(?:pointers?|rays?|lasers?)|"
                    r"show (?:the )?(?:pointers?|rays?|lasers?)",
     "Pointers back on, sir."),
    # The rover builder (RoverBuilder.cs; core/rover.py).
    ("rover_open", r"(?:open|show|start) (?:the |my )?(?:rover|robot) (?:builder|workbench|bench)|"
                   r"(?:let'?s )?build (?:a |the |my )?rover",
     "The workbench is ready, sir."),
    ("rover_close", r"(?:close|hide|put away) (?:the |my )?(?:rover|robot) (?:builder|workbench|bench)",
     "Workbench away, sir."),
    ("rover_find", r"find (?:me )?(?:a |an |the |some )?parts? (.+)", "Here's what I found, sir."),
    ("rover_save", r"save (?:the |my |this )?(?:rover|robot|design)", "Saved, sir."),
    ("rover_bom", r"(?:show (?:me )?)?(?:the )?(?:bom|b o m|bill of materials|parts list)(?: for (?:the |this )?(?:rover|robot|design))?",
     "Here's the bill of materials, sir."),
    ("grid_show",
     r"(?:show|open|bring up|pull up) (?:me )?(?:my |the )?(?:grid|ares(?: grid)?|work agents|work team|agent grid)",
     "Here's the Grid, sir."),
    ("lamps_pick",
     r"(?:pin|place|put up) (?:my |the )?(?:lights|lamps|light switches)|(?:show|open) (?:the |my )?(?:light|lamp) pins?",
     "Pick a light, sir, then carry its pin to the lamp."),
    ("day_show",
     r"(?:show|open|bring up|pull up|put up) (?:me )?(?:my |the |today'?s )?(?:day|agenda|schedule|calendar|timeline)"
     r"(?: for (?:today|tomorrow))?|what(?:'s| does) my day look like",
     "Here's your day, sir."),
    ("day_hide", r"(?:hide|close|put away) (?:my |the )?(?:day|agenda|schedule|calendar|timeline)", "Done, sir."),
    ("canvas_show",
     r"(?:show|open|bring up|pull up) (?:me )?(?:my |the |your )?(?:canvas|creations|latest (?:art|images|pictures))|"
     r"show me what you(?:'ve| have)? (?:made|been making|created)",
     "Here's the canvas, sir."),
    ("canvas_hide", r"(?:hide|close|put away) (?:my |the |your )?canvas", "Canvas away, sir."),
    ("desktop_show",
     r"(?:show|open|bring up|pull up) (?:me )?(?:my |the )?(?:desktop|computer|pc|screen)",
     "Here's your desktop, sir."),
    ("desktop_hide", r"(?:hide|close|put away) (?:my |the )?(?:desktop|computer|pc|screen)", "Desktop away, sir."),
    ("media_live",
     r"(?:show|open|bring up|put on) (?:me )?(?:the )?live tv|(?:i want to |let'?s )?watch (?:some )?(?:live )?tv",
     "Live TV, sir."),
    ("media_show",
     r"(?:show|open|bring up) (?:me )?(?:my |the )?(?:media|movies|videos|plex|jellyfin)|"
     r"(?:i want to |let'?s )?watch (?:something|a movie|some videos|my videos)",
     "Here's your media, sir."),
    ("media_hide", r"(?:hide|close|stop) (?:my |the )?(?:media|video|player|movie|tv)", "Closing it, sir."),
    ("open_app",
     r"(?:open|launch|start|put on) (?:the )?(youtube|prime video|amazon prime|prime|pluto tv|pluto|espn|bigscreen|netflix|twitch)(?: app)?",
     "Opening {arg}, sir."),
    ("media_pause",
     r"pause(?: (?:the |my |this )?(?:show|movie|video|tv|stream|episode|it|that|this))?",
     "Paused, sir."),
    ("media_resume",
     r"(?:resume|unpause|keep playing|play)(?: (?:the |my |this )?(?:show|movie|video|tv|stream|episode|it|that|this))?|"
     r"(?:continue|start) (?:the |my )?(?:show|movie|video|episode) (?:again|back up)",
     "Resuming, sir."),
    ("focus_jarvis",
     r"(?:go |come )?back to (?:jarvis|you)|(?:take|get|give me) (?:back )?(?:control|focus|the controls)(?: back)?|"
     r"(?:give me|i want) (?:jarvis|control|my hands) back",
     "I can't take your hands back while that app's window is open, sir. Close it and I'm all yours. "
     "Pause and resume still work by voice."),
    ("scan_room", r"(?:scan|map|set up) (?:my |the |this )?room|(?:do a |start a |start the )?room (?:scan|setup)",
     "Opening room setup, sir. Look around the walls and your desk, then come back to me."),
]
_COMMAND_RES = [(name, re.compile(rf"^(?:(?:{_CMD_FILLERS}) )*(?:{pattern})(?: (?:{_CMD_FILLERS}))*$"), reply)
                for name, pattern, reply in _COMMANDS]


def match_command(text: str) -> tuple[str, str] | None:
    """(command, spoken reply) when the whole utterance is a headset command, else None."""
    words = re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower().replace("\u2019", "'"))
    words = re.sub(r"\s+", " ", words).strip()
    for name, regex, reply in _COMMAND_RES:
        m = regex.match(words)
        if m:
            arg = next((g for g in m.groups() if g), None)
            if arg:
                return f"{name}:{arg}", reply.replace("{arg}", arg.title().replace("Espn", "ESPN"))
            return name, reply
    return None


# --- the phone and glasses' own commands ----------------------------------------------------
# Turn-by-turn driving directions run on the iPhone (ios_app/Jarvis/Navigation.swift: Apple
# Maps routing, spoken turns in the glasses, a turn card on their display). Said plainly, they
# start at once, without a trip through the brain; the brain sends the same commands with
# headset_command for anything worded differently.
PHONE_COMMANDS = [
    ("navigate",
     r"(?:navigate|take me|drive me|get me|route me|(?:give|get) me directions|(?:get )?directions) "
     r"(?:to|for) (?:the )?([a-z0-9'][a-z0-9' ]*?)",
     "Directions to {arg}, sir."),
    # "Take me home": no "to". The phone resolves "home" from his saved places (Jarvis's places).
    ("navigate",
     r"(?:navigate|take me|drive me|get me|route me|directions|head|let's go|let's head) (home)",
     "Taking you home, sir."),
    ("navigate_stop",
     r"(?:stop|end|cancel|turn off|quit) (?:the )?(?:navigation|navigating|directions|route)",
     "Directions off, sir."),
    # The phone's faster-route offer in traffic (Navigation.swift): "...saves 6 minutes. Take it?"
    ("navigate_faster",
     r"(?:yes )?(?:take|use|switch to|go with) (?:it|that|that one|the faster (?:route|one|way)|the new route)"
     r"|switch routes|(?:yes )?faster route",
     "Switching, sir."),
    ("navigate_keep",
     r"(?:no )?(?:keep|stay on|stick with) (?:my|the|this) (?:current )?(?:route|way)|no thanks",
     "Staying on this route, sir."),
    # Photos and video with the glasses' camera, saved to the phone's library (Glasses.swift). The
    # glasses' own capture button doesn't work while Jarvis holds their session.
    ("photo",
     r"(?:take|snap|grab|get) (?:a |me a |another )?(?:photo|picture|pic|snapshot|shot)(?: of (?:this|that|it))?"
     r"|photo (?:this|that)|snap (?:this|that|it)",
     "Photo, sir."),
    ("video_start",
     r"(?:start |begin )?(?:recording|record|filming|film|shooting|shoot|take|capture|get) "
     r"(?:a |me a |some )?(?:video|clip|footage)(?: of (?:this|that|it))?"
     r"|(?:start|begin) (?:recording|filming)|(?:record|film) (?:this|that|it)",
     "Recording, sir."),
    ("video_stop",
     r"(?:stop|end|finish|cut|save) (?:the )?(?:recording|video|clip|filming)|stop recording|stop filming"
     r"|that's a wrap|cut",
     "Saving it, sir."),
]
_PHONE_RES = [(name, re.compile(rf"^(?:(?:{_CMD_FILLERS}) )*(?:{pattern})(?: (?:{_CMD_FILLERS}))*$"), reply)
              for name, pattern, reply in PHONE_COMMANDS]


def match_phone_command(text: str) -> tuple[str, str] | None:
    """match_command for the iPhone app and glasses: navigation, not the headset's commands."""
    words = re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower().replace("\u2019", "'"))
    words = re.sub(r"\s+", " ", words).strip()
    for name, regex, reply in _PHONE_RES:
        m = regex.match(words)
        if m:
            arg = next((g for g in m.groups() if g), None)
            if arg:
                arg = arg.strip()
                return f"{name}:{arg}", reply.replace("{arg}", arg.title())
            return name, reply
    return None


# --- looking --------------------------------------------------------------------------------
# A question that needs Jarvis's eyes gets one frame from the headset camera attached, taken
# the moment he asks -- "what pins does this sensor need?". Only on wording that points at
# something; the camera is never streamed and no frame is kept.
_NOT_A_THING = (r"week|weekend|morning|afternoon|evening|year|month|time|one|is|are|was|were|will|"
                r"conversation|project|idea|plan|app|chat|call|meeting|question|thread|session|month's")
_LOOK = re.compile(
    r"\b(?:look(?:ing)? at|take a look|have a look|can you see|do you see|what do you see|"
    r"what am i (?:looking at|holding|seeing)|in front of me|in my hand|i'?m holding|"
    r"what(?:'s| is| are) (?:this|that|these|those)\b|identify (?:this|that)|read (?:this|that|the label)|"
    rf"(?:this|these) (?!(?:{_NOT_A_THING})\b)[a-z]+)",
    re.I)


# A private look: the frame and the question go to the local model on simrig, never the cloud,
# and the turn isn't kept (core/private_vision.py). Asked for in so many words -- or automatic
# while the headset's private library is unlocked (LiveSession's private_mode).
_PRIVATE_LOOK = re.compile(
    r"\b(?:privately|private look|look private(?:ly)?|"
    r"keep (?:it|this|that) (?:private|local|offline|off the cloud)|"
    r"(?:don'?t|do not) (?:send|upload|share) (?:it|this|that)(?: anywhere| to the cloud| online)?|"
    r"(?:with |use )?your (?:local|private|own) eyes|off the cloud)\b",
    re.I)


def wants_private_look(text: str) -> bool:
    return bool(_PRIVATE_LOOK.search(text or ""))


PRIVATE_NOT_SET_UP = "I can't look privately from here, sir, so I haven't looked. Nothing was sent anywhere."
PRIVATE_NO_FRAME = "I couldn't get a picture from the headset, sir. Nothing was sent anywhere."
# Said to the brain with a look that got no photo back. Without it he answered from the last
# photo still in the conversation and described the room he'd seen minutes before (2026-11-28,
# glasses).
NO_FRAME_NOTE = (" [The camera sent no photo for this question, so you can't see what he means. Say so "
                 "in a few words; don't describe an earlier photo as if it were what he's looking at now.]")


def wants_look(text: str) -> bool:
    return bool(_LOOK.search((text or "").replace("\u2019", "'")))


LOOK_TIMEOUT_S = 3.5
MAX_FRAME_BYTES = 4 * 1024 * 1024


# What whisper says to silence, room noise and breath. Only ever dropped when it is the
# WHOLE transcript -- "thank you" said on its own is also a real thing to say, but a lone
# "you" never is. ("Bye" stays: the VAD gate makes a phantom one rare, and a real one
# has to end the conversation.)
_PHANTOMS = {"you", "thank you for watching", "thanks for watching", "so", "uh", "um", "hmm"}


def clean_transcript(text: str) -> str:
    text = (text or "").strip()
    bare = re.sub(r"[^a-z' ]+", "", text.lower()).strip()
    if not bare or bare in _PHANTOMS:
        return ""
    return text


# Words a sentence doesn't end on: if the transcript stops on one of these, he paused mid-thought.
# (Only words that almost never end a sentence: "turn it on", "what's it for", "I don't know why"
# do end on their last word, and mustn't make him wait.)
_DANGLING = set((
    "the a an and or but because if of to with between from into than which whose "
    "my your his her our their its these those i i'm we we're you're they're um uh er"
).split())


def sounds_unfinished(text: str) -> bool:
    """Did he stop mid-sentence? Whisper ends a finished sentence with . ? or !; one that trails off
    ends on a comma, an ellipsis, a dash, or a word like 'the' or 'and'."""
    t = (text or "").strip()
    if not t:
        return False
    if t.endswith(("...", "…", "-", "—", ",")):
        return True
    if t.endswith((".", "?", "!")):
        return False
    last = re.sub(r"[^a-z']+", "", t.split()[-1].lower())
    return last in _DANGLING


@dataclass
class _Typed:
    """A typed turn from the headset; `via` names the button that sent it (None when typed)."""
    text: str
    via: str | None = None


def wav_seconds(wav: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except Exception:  # noqa: BLE001
        return 0.0


@dataclass
class _Turn:
    text: str
    cancel: threading.Event = field(default_factory=threading.Event)
    chunks: list = field(default_factory=list)      # (seq, text, start, end) on the playback clock
    reply: str | None = None                        # what handle_message persisted
    complete: bool = False                          # the brain finished its answer
    dropped: bool = False                           # some of the answer was never sent
    barged_at: float | None = None
    task: asyncio.Task | None = None
    private: bool = False                           # answered on simrig; never recorded


class LiveSession:
    """One open conversation. Feed it audio and control messages; it calls back with what
    to send. All the blocking work (transcribe, respond, synthesize, record, amend) runs in
    the default executor; everything else happens on the event loop."""

    def __init__(self, *, transcribe, respond, synthesize, send_json, send_bytes, record, amend,
                 vad=None, end_silence_ms: int = END_SILENCE_MS, idle_timeout: float = IDLE_TIMEOUT_S,
                 clock=time.monotonic, pop_card=None, respond_private=None, private_mode=None,
                 drain_commands=None, instant=None, look_timeout: float | None = None, match=None):
        self._transcribe = transcribe       # float32 samples -> text
        self._instant = instant             # text -> spoken reply if it was an instant edit (studio), else None
        # text -> (command, reply) | None. The Quest's commands by default; the phone and glasses
        # have their own (match_phone_command) -- "take me to..." means nothing to the headset.
        self._match = match or match_command
        self._respond = respond             # (text, on_text, cancel, image_jpeg|None) -> reply text
        self._pop_card = pop_card           # () -> {"kind": ..., ...} staged by show_content, or None
        self._drain_commands = drain_commands   # () -> headset commands the brain queued (headset_command)
        # (text, on_text, cancel, image_jpeg) -> reply, answered locally and NOT recorded
        self._respond_private = respond_private
        self._private_mode = private_mode or (lambda: False)     # () -> look privately by default?
        self._synthesize = synthesize       # text -> WAV bytes, or None for text-only
        self._send_json = send_json
        self._send_bytes = send_bytes
        self._record = record               # (user_text, reply) -> None, for turns outside respond
        self._amend = amend                 # (original, content) -> None
        self._endpointer = Endpointer(vad or StreamingVAD(), end_silence_ms)
        self._idle_timeout = idle_timeout
        self._clock = clock
        self.state = "idle"
        self._seq = 0
        self._playing_until = 0.0
        self._last_activity = clock()
        self._turn: _Turn | None = None
        self._utterances: asyncio.Queue = asyncio.Queue()
        self._last_button: tuple | None = None
        self._last_button_at = 0.0
        self._send_lock = asyncio.Lock()
        # Clear while he is speaking and until what he said has been dealt with: a reply
        # that was already on its way must not start talking over him.
        self._quiet = asyncio.Event()
        self._quiet.set()
        self._frames: dict[int, asyncio.Future] = {}
        # None: LOOK_TIMEOUT_S. The glasses need longer -- their camera wakes and joins its own
        # Wi-Fi before the first photo (routes/live.py).
        self._look_timeout = look_timeout
        self._look_id = 0
        self._tasks = [asyncio.create_task(self._consume()), asyncio.create_task(self._watch_idle())]

    # --- inputs ---------------------------------------------------------------------------

    async def control(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "start":
            await self.start()
        elif kind == "end":
            await self.end("client")
        elif kind == "played":
            self._played(msg.get("seq"))
        elif kind == "frame":
            future = self._frames.get(msg.get("id"))
            if future is not None and not future.done():
                try:
                    jpeg = base64.b64decode(msg.get("jpeg") or "")
                except (ValueError, TypeError):
                    jpeg = b""
                future.set_result(jpeg if 0 < len(jpeg) <= MAX_FRAME_BYTES else None)
        elif kind == "text":
            text = (msg.get("text") or "").strip()
            if text:
                via = str(msg.get("via") or "")[:40] or None
                if via:
                    logger.info("live voice: typed turn from the headset's %s button", via)
                if self.state == "idle":
                    await self.start()
                await self._utterances.put(_Typed(text, via))

    async def audio(self, pcm: bytes) -> None:
        if self.state == "idle" or not pcm:
            return
        samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], np.int16).astype(np.float32) / 32768.0
        for kind, audio in self._endpointer.feed(samples):
            if kind == "onset":
                self._last_activity = self._clock()
                self._quiet.clear()
                if self._speaking():
                    await self._barge()
                await self._send({"type": "hearing"})
            else:
                await self._utterances.put(audio)

    async def start(self) -> None:
        if self.state != "idle":
            return
        self._endpointer.reset()
        self._last_activity = self._clock()
        await self._set_state("listening")

    async def end(self, reason: str) -> None:
        if self.state == "idle":
            return
        turn = self._turn
        if turn is not None and turn.task is not None and not turn.task.done():
            turn.cancel.set()
        self._playing_until = 0.0
        self._quiet.set()
        await self._set_state("idle")
        await self._send({"type": "ended", "reason": reason})

    async def close(self) -> None:
        if self._turn is not None:
            self._turn.cancel.set()
            if self._turn.task is not None:
                self._tasks.append(self._turn.task)
        for task in self._tasks:
            task.cancel()
        self._tasks = []

    # --- the conversation -------------------------------------------------------------------

    async def _consume(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            item = await self._utterances.get()
            try:
                if self.state == "idle":
                    continue
                button = None
                if isinstance(item, (str, _Typed)):
                    text, button = (item, None) if isinstance(item, str) else (item.text, item.via)
                    if button:
                        # A button ("Look") pressed again within seconds is a double press,
                        # not a second question.
                        now = self._clock()
                        if self._last_button == (button, text) and now - self._last_button_at < BUTTON_REPEAT_S:
                            logger.info("live voice: ignored a repeat press of %s", button)
                            continue
                        self._last_button, self._last_button_at = (button, text), now
                else:
                    text = clean_transcript(await loop.run_in_executor(None, self._transcribe, item))
                    # A pause mid-sentence ("...might have broken the") isn't the end of what he's
                    # saying: give him a moment, and if he carries on, it's one turn, not two.
                    for _ in range(3):
                        if not text or not sounds_unfinished(text):
                            break
                        more = await self._continuation(loop)
                        if not more:
                            break
                        text = f"{text} {more}"
                if not text:
                    continue        # noise after all: whatever was going on carries on
                await self._send({"type": "heard", "text": text})
                prev = self._turn
                if prev is not None and prev.task is not None and not prev.task.done():
                    if button:
                        # A button press is a new request, not him adding to what he said: let
                        # the answer he's waiting for finish first (2026-10-11 a brushed "Look"
                        # cut off the answer to his actual question, twice).
                        await prev.task
                    else:
                        # He spoke again before the last answer was out -- he's added to it or
                        # changed his mind. Stop that answer; the new turn's history holds both.
                        if prev.barged_at is None:
                            await self._barge()
                        await prev.task
                if is_goodbye(text):
                    await self._goodbye(text)
                    continue
                command = self._match(text)
                if command is not None:
                    await self._command(text, *command)
                    continue
                if self._instant is not None:
                    try:
                        reply = await asyncio.get_running_loop().run_in_executor(None, self._instant, text)
                    except Exception:  # noqa: BLE001
                        logger.warning("live voice: instant handler failed", exc_info=True)
                        reply = None
                    if reply:
                        await self._command(text, None, reply)
                        continue
                self._turn = turn = _Turn(text)
                turn.task = asyncio.create_task(self._run_turn(turn))
            except Exception:  # noqa: BLE001
                logger.exception("live voice: failed to handle an utterance")
            finally:
                if self._utterances.empty() and not self._endpointer.speaking:
                    self._quiet.set()

    async def _continuation(self, loop) -> str | None:
        """After an unfinished-sounding utterance: if he starts speaking again within
        CONTINUE_WAIT_S, transcribe what he says next and return it (to join onto the first
        part); None if he stays quiet. Typed turns aren't taken -- they go back in the queue."""
        deadline = self._clock() + CONTINUE_WAIT_S
        while self._utterances.empty() and not self._endpointer.speaking:
            if self._clock() >= deadline or self.state == "idle":
                return None
            await asyncio.sleep(0.05)
        try:
            nxt = await asyncio.wait_for(self._utterances.get(), timeout=MAX_UTTERANCE_MS / 1000 + 5)
        except asyncio.TimeoutError:
            return None
        if isinstance(nxt, (str, _Typed)):
            await self._utterances.put(nxt)
            return None
        more = clean_transcript(await loop.run_in_executor(None, self._transcribe, nxt))
        if more:
            logger.info("live voice: joined a mid-sentence pause into one turn")
        return more or None

    async def _run_turn(self, turn: _Turn) -> None:
        loop = asyncio.get_running_loop()
        await self._set_state("thinking")
        queue: asyncio.Queue = asyncio.Queue()
        chunker = SpeechChunker(eager_first=True)
        streamed = []

        def feed(piece: str) -> None:
            streamed.append(piece)
            for chunk in chunker.feed(piece):
                queue.put_nowait(chunk)

        def on_text(piece: str) -> None:          # called from the brain's worker thread
            loop.call_soon_threadsafe(feed, piece)

        speaker = asyncio.create_task(self._speak(turn, queue))
        looks = wants_look(turn.text)
        turn.private = wants_private_look(turn.text) or (looks and self._private_flag())
        image = await self._look() if looks or turn.private else None
        try:
            if turn.private:
                # Never the cloud brain, not even as a fallback: a private question it can't
                # answer locally gets a plain "I couldn't", nothing else.
                if self._respond_private is None:
                    reply = PRIVATE_NOT_SET_UP
                elif image is None:
                    reply = PRIVATE_NO_FRAME
                else:
                    reply = await loop.run_in_executor(None, self._respond_private, turn.text, on_text,
                                                       turn.cancel, image)
            else:
                text = turn.text + (NO_FRAME_NOTE if looks and image is None else "")
                reply = await loop.run_in_executor(None, self._respond, text, on_text, turn.cancel, image)
        except Exception:  # noqa: BLE001
            logger.exception("live voice: the turn failed")
            reply = ("Sorry, sir, the private look failed. Nothing was sent anywhere." if turn.private
                     else "Sorry, sir, I lost that one. Could you say it again?")
        turn.reply = reply
        turn.complete = not turn.cancel.is_set()
        if not turn.cancel.is_set():
            if not streamed:
                for chunk in chunker.feed(reply or ""):
                    queue.put_nowait(chunk)
            for chunk in chunker.flush():
                queue.put_nowait(chunk)
        queue.put_nowait(None)
        if turn.complete and self._pop_card is not None:
            try:
                card = await loop.run_in_executor(None, self._pop_card)
            except Exception:  # noqa: BLE001
                logger.warning("live voice: couldn't read a staged card", exc_info=True)
                card = None
            if card:
                await self._send({"type": "card", **card})
        if self._drain_commands is not None:
            # Even when he talked over the end of the reply: the command was asked for and queued.
            try:
                commands = await loop.run_in_executor(None, self._drain_commands)
            except Exception:  # noqa: BLE001
                logger.warning("live voice: couldn't read queued headset commands", exc_info=True)
                commands = []
            for name in commands:
                logger.info("live voice: brain sent headset command %s", name)
                await self._send({"type": "command", "name": name})
        await speaker
        if turn.barged_at is not None:
            await self._trim_to_heard(turn)
        elif self.state != "idle":
            self._tasks.append(asyncio.create_task(self._settle(turn)))

    async def _speak(self, turn: _Turn, queue: asyncio.Queue) -> None:
        loop = asyncio.get_running_loop()
        while (chunk := await queue.get()) is not None:
            if turn.cancel.is_set():
                turn.dropped = True
                continue
            wav = None
            if self._synthesize is not None:
                try:
                    wav = await loop.run_in_executor(None, self._synthesize, chunk)
                except Exception:  # noqa: BLE001
                    logger.warning("live voice: a chunk failed to synthesise", exc_info=True)
            await self._until_quiet(turn)
            if turn.cancel.is_set() or self.state == "idle":
                turn.dropped = True
                continue
            await self._play(turn, chunk, wav)

    async def _until_quiet(self, turn: _Turn) -> None:
        """Hold a ready chunk while he is talking. Gives up as soon as the turn is
        cancelled -- the cancelling side may be waiting on this very turn to finish."""
        while not self._quiet.is_set() and not turn.cancel.is_set():
            try:
                await asyncio.wait_for(self._quiet.wait(), 0.1)
            except asyncio.TimeoutError:
                pass

    async def _play(self, turn: _Turn | None, chunk: str, wav: bytes | None) -> None:
        self._seq += 1
        now = self._clock()
        start = max(now, self._playing_until)
        end = start + (wav_seconds(wav) if wav else 0.0)
        self._playing_until = end
        if turn is not None:
            turn.chunks.append((self._seq, chunk, start, end))
        self._last_activity = now
        if self.state != "speaking":
            await self._set_state("speaking")
        async with self._send_lock:
            await self._send_json({"type": "say", "seq": self._seq, "text": Speaker.clean(chunk),
                                   "audio": wav is not None})
            if wav is not None:
                await self._send_bytes(wav)

    async def _settle(self, turn: _Turn) -> None:
        """Back to listening once the last of the reply has played."""
        await asyncio.sleep(max(0.0, self._playing_until - self._clock()))
        if self._turn is turn and self.state in ("speaking", "thinking"):
            await self._set_state("listening")

    def _speaking(self) -> bool:
        turn = self._turn
        generating = turn is not None and turn.task is not None and not turn.task.done()
        return generating and bool(turn.chunks) or self._clock() < self._playing_until

    async def _barge(self) -> None:
        """He talked over Jarvis: stop the audio and the answer behind it."""
        turn = self._turn
        now = self._clock()
        was_playing = now < self._playing_until
        self._playing_until = now
        if turn is not None and turn.barged_at is None and (was_playing or not turn.task.done()):
            turn.barged_at = now
            turn.cancel.set()
            if turn.task.done():
                await self._trim_to_heard(turn)
        if was_playing:
            await self._send({"type": "stop_audio"})
        await self._set_state("listening")

    def heard(self, turn: _Turn) -> str:
        """What of this turn's reply he actually heard, on the playback clock."""
        cut = turn.barged_at if turn.barged_at is not None else float("inf")
        said = []
        for _seq, text, start, end in turn.chunks:
            if end <= cut:
                said.append(text)
            elif start < cut:
                words = text.split()
                n = int(len(words) * (cut - start) / max(end - start, 1e-6))
                if n:
                    said.append(" ".join(words[:n]) + "—")
                break
            else:
                break
        return " ".join(said).strip()

    def _private_flag(self) -> bool:
        try:
            return bool(self._private_mode())
        except Exception:  # noqa: BLE001
            logger.warning("live voice: couldn't tell whether looks are private", exc_info=True)
            return True                 # unsure: keep it local rather than send it out

    async def _trim_to_heard(self, turn: _Turn) -> None:
        if not turn.reply or turn.private:      # a private turn was never recorded
            return
        heard = self.heard(turn)
        if turn.complete and not turn.dropped and turn.chunks and heard == " ".join(c[1] for c in turn.chunks):
            return       # he heard all of it after all
        if heard:
            content = f"{heard} [cut off here: the owner started talking]"
        elif turn.complete:
            # Answered (and possibly acted -- the fast path turns the lights on before it
            # replies) but never said aloud. Keep it, so Jarvis knows what he did.
            content = f"[not said aloud, the owner started talking: {turn.reply}]"
        else:
            content = "[interrupted before answering: the owner started talking]"
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, self._amend, turn.reply, content)
        except Exception:  # noqa: BLE001
            logger.warning("live voice: couldn't trim the record to what was heard", exc_info=True)

    def _played(self, seq) -> None:
        """The client finished chunk `seq`. If that was the last one sent, nothing is
        playing any more whatever the estimate said."""
        if seq == self._seq:
            self._playing_until = min(self._playing_until, self._clock())

    async def _look(self) -> bytes | None:
        """Ask the headset for one camera frame; None if it doesn't answer in time."""
        self._look_id += 1
        look_id = self._look_id
        future = asyncio.get_running_loop().create_future()
        self._frames[look_id] = future
        await self._send({"type": "look", "id": look_id})
        try:
            return await asyncio.wait_for(future, self._look_timeout or LOOK_TIMEOUT_S)
        except asyncio.TimeoutError:
            logger.info("live voice: the headset sent no frame in %.1fs; answering without one",
                        self._look_timeout or LOOK_TIMEOUT_S)
            return None
        finally:
            self._frames.pop(look_id, None)

    async def _command(self, text: str, name: str, reply: str) -> None:
        """A headset command: the headset acts on it, Jarvis acknowledges in a few words, and
        the exchange is kept in the conversation like any other."""
        loop = asyncio.get_running_loop()
        if name:        # None: already done server-side (an instant studio edit) -- just acknowledge
            await self._send({"type": "command", "name": name})
        try:
            await loop.run_in_executor(None, self._record, text, reply)
        except Exception:  # noqa: BLE001
            logger.warning("live voice: couldn't record a command", exc_info=True)
        wav = None
        if self._synthesize is not None:
            try:
                wav = await loop.run_in_executor(None, self._synthesize, reply)
            except Exception:  # noqa: BLE001
                logger.warning("live voice: command reply failed to synthesise", exc_info=True)
        self._turn = None
        await self._play(None, reply, wav)
        self._tasks.append(asyncio.create_task(self._settle(None)))

    async def _goodbye(self, text: str) -> None:
        loop = asyncio.get_running_loop()
        farewell = random.choice(FAREWELLS)
        try:
            await loop.run_in_executor(None, self._record, text, farewell)
        except Exception:  # noqa: BLE001
            logger.warning("live voice: couldn't record the goodbye", exc_info=True)
        wav = None
        if self._synthesize is not None:
            try:
                wav = await loop.run_in_executor(None, self._synthesize, farewell)
            except Exception:  # noqa: BLE001
                logger.warning("live voice: farewell failed to synthesise", exc_info=True)
        self._turn = None
        await self._play(None, farewell, wav)
        await self.end("goodbye")

    async def _watch_idle(self) -> None:
        while True:
            await asyncio.sleep(5)
            if (self.state == "listening" and not self._speaking() and not self._endpointer.speaking
                    and self._clock() - self._last_activity > self._idle_timeout):
                await self.end("silence")

    # --- sending ----------------------------------------------------------------------------

    async def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            await self._send({"type": "state", "state": state})

    async def _send(self, msg: dict) -> None:
        async with self._send_lock:
            try:
                await self._send_json(msg)
            except Exception:  # noqa: BLE001
                logger.debug("live voice: send failed (client gone?)", exc_info=True)
