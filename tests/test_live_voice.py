"""core/live_voice.py: the continuous, interruptible conversation behind the Quest headset.

No microphone, socket or model anywhere here: a fake VAD reads loudness off the samples,
and transcribe/respond/synthesize are plain functions, so every timing rule is exercised
exactly."""
import asyncio
import io
import threading
import time
import wave

import numpy as np
import pytest

from assistant.core import live_voice
from assistant.core.live_voice import Endpointer, LiveSession, clean_transcript, is_goodbye
from assistant.core.tts import SpeechChunker, split_for_speech


class LoudVAD:
    """Speech wherever the samples are loud."""

    def __call__(self, frame):
        return 0.9 if np.abs(frame).mean() > 0.1 else 0.0

    def reset(self):
        pass


def pcm(ms, loud):
    n = 16 * ms
    return (np.full(n, 0.5 if loud else 0.0, np.float32) * 32767).astype(np.int16).tobytes()


def wav_of(seconds):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * int(16000 * seconds))
    return buf.getvalue()


# --- streaming speech chunks -------------------------------------------------------------

def test_chunker_releases_a_sentence_only_once_the_next_one_has_started():
    c = SpeechChunker()
    assert c.feed("The kitchen lights are now on") == []
    assert c.feed(".") == []                      # "on." could still be "on.5" -- wait
    assert c.feed(" The") == ["The kitchen lights are now on."]
    assert c.feed(" fan is off.") == []
    assert c.flush() == ["The fan is off."]


def test_chunker_never_breaks_inside_a_price_or_after_an_abbreviation():
    c = SpeechChunker()
    out = []
    for piece in ["It costs $4", ".", "50 at the store on Main St", ". and Dr", ". Smith agrees with that plan. Next."]:
        out += c.feed(piece)
    out += c.flush()
    assert out[0] == "It costs $4.50 at the store on Main St. and Dr. Smith agrees with that plan."


def test_chunker_treats_a_line_break_as_a_seam():
    c = SpeechChunker()
    out = c.feed("Let me check the living room for you\n")
    out += c.feed("- The lamp is on and the fan is off.")
    out += c.flush()
    assert out == ["Let me check the living room for you.", "The lamp is on and the fan is off."]


def test_chunker_matches_split_for_speech_on_whole_text():
    text = ("Sure thing. The DHT22 needs three wires: power, ground and data. Put a 10k resistor "
            "between data and power. Use pin 2 for data.")
    c = SpeechChunker()
    out = []
    for i in range(0, len(text), 7):
        out += c.feed(text[i:i + 7])
    out += c.flush()
    assert " ".join(out) == " ".join(split_for_speech(text))


def test_chunker_breaks_a_runaway_sentence():
    c = SpeechChunker()
    out = c.feed("word " * 80)
    assert out and all(len(x) <= 240 for x in out)


# --- ending the conversation ----------------------------------------------------------------

def test_goodbye_phrases_jack_named_end_it():
    for said in ["We're done.", "Okay Jarvis, we're done. Thanks.", "I'll talk to you later.",
                 "Alright, talk to you later, Jarvis.", "Bye.", "That'll be all, thanks."]:
        assert is_goodbye(said), said


def test_ordinary_answers_do_not_end_it():
    for said in ["I'm done.", "That's it.", "We're done with the lights, now the fan.",
                 "Talk to you later about the sensor wiring?", "what time is it"]:
        assert not is_goodbye(said), said


def test_whisper_phantoms_are_dropped_but_real_short_replies_kept():
    assert clean_transcript(" you") == ""
    assert clean_transcript("Thanks for watching!") == ""
    assert clean_transcript("...") == ""
    assert clean_transcript("Thank you.") == "Thank you."
    assert clean_transcript("Yes.") == "Yes."


# --- deciding when he has finished ------------------------------------------------------------

def feed_ms(ep, ms, loud):
    samples = np.frombuffer(pcm(ms, loud), np.int16).astype(np.float32) / 32768
    return ep.feed(samples)


def test_endpointer_onset_then_utterance_after_the_quiet():
    ep = Endpointer(LoudVAD(), end_silence_ms=600)
    events = feed_ms(ep, 200, False) + feed_ms(ep, 1000, True)
    assert [e[0] for e in events] == ["onset"]
    assert ep.speaking
    events = feed_ms(ep, 400, False)
    assert events == []                       # a pause, not the end
    events = feed_ms(ep, 300, False)
    assert [e[0] for e in events] == ["utterance"]
    audio = events[0][1]
    # The speech, with preroll in front and a short tail kept.
    assert 1.0 <= len(audio) / 16000 <= 1.0 + 0.3 + 0.25


def test_endpointer_ignores_a_cough():
    ep = Endpointer(LoudVAD(), end_silence_ms=600)
    events = feed_ms(ep, 150, True) + feed_ms(ep, 1500, False)
    assert events == []
    assert not ep.speaking


# --- the session ---------------------------------------------------------------------------------

class Harness:
    def __init__(self, respond, synth_seconds=0.05, clock=None, pop_card=None, **session_kw):
        self.sent = []
        self.audio = []
        self.recorded = []
        self.amended = []
        self.transcripts = []
        self.respond = respond

        async def send_json(msg):
            self.sent.append(msg)

        async def send_bytes(data):
            self.audio.append(data)

        self.session = LiveSession(
            transcribe=lambda samples: self.transcripts.pop(0) if self.transcripts else "",
            respond=respond, synthesize=lambda text: wav_of(synth_seconds),
            send_json=send_json, send_bytes=send_bytes,
            record=lambda u, r: self.recorded.append((u, r)),
            amend=lambda original, content: self.amended.append((original, content)),
            vad=LoudVAD(), end_silence_ms=300, pop_card=pop_card, **({"clock": clock} if clock else {}),
            **session_kw,
        )

    def says(self):
        return [m["text"] for m in self.sent if m["type"] == "say"]

    def types(self):
        return [m["type"] for m in self.sent]


async def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        await asyncio.sleep(0.01)


def test_a_turn_streams_and_speaks_sentence_by_sentence():
    async def run():
        def respond(text, on_text, cancel, image=None):
            assert text == "what pins does the sensor need"
            for piece in ["It needs three wires", ": power, ground and data. ", "Use pin 2 for the data line."]:
                on_text(piece)
            return "It needs three wires: power, ground and data. Use pin 2 for the data line."

        h = Harness(respond)
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "what pins does the sensor need"})
        await wait_for(lambda: len(h.audio) == 2)
        # The first chunk ends at the first pause, so speech starts before the sentence is done.
        assert h.says() == ["It needs three wires:", "power, ground and data. Use pin 2 for the data line."]
        assert {"type": "state", "state": "thinking"} in h.sent
        assert {"type": "state", "state": "speaking"} in h.sent
        await wait_for(lambda: h.session.state == "listening")
        assert h.amended == []
        await h.session.close()
    asyncio.run(run())


def test_a_reply_that_did_not_stream_is_still_spoken():
    async def run():
        h = Harness(lambda text, on_text, cancel, image=None: "The living room lights are on now, sir.")
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "lights on"})
        await wait_for(lambda: len(h.audio) == 1)
        assert h.says() == ["The living room lights are on now, sir."]
        await h.session.close()
    asyncio.run(run())


def test_spoken_audio_goes_through_vad_and_transcription():
    async def run():
        h = Harness(lambda text, on_text, cancel, image=None: "It is half past three in the afternoon, sir.")
        h.transcripts = ["what time is it"]
        await h.session.control({"type": "start"})
        await h.session.audio(pcm(100, False) + pcm(800, True))
        assert "hearing" in h.types()
        await h.session.audio(pcm(400, False))
        await wait_for(lambda: len(h.audio) == 1)
        assert {"type": "heard", "text": "what time is it"} in h.sent
        await h.session.close()
    asyncio.run(run())


def test_audio_is_ignored_until_the_gesture_starts_the_conversation():
    async def run():
        h = Harness(lambda *a: "nope")
        h.transcripts = ["hello"]
        await h.session.audio(pcm(800, True) + pcm(400, False))
        await asyncio.sleep(0.05)
        assert h.sent == []
        await h.session.close()
    asyncio.run(run())


def test_saying_were_done_says_goodbye_records_it_and_ends():
    async def run():
        h = Harness(lambda *a: (_ for _ in ()).throw(AssertionError("goodbye must not reach the brain")))
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "Okay, we're done. Thanks."})
        await wait_for(lambda: h.session.state == "idle")
        assert h.says() and h.says()[0] in live_voice.FAREWELLS
        assert h.sent[-1] == {"type": "ended", "reason": "goodbye"}
        assert h.recorded == [("Okay, we're done. Thanks.", h.says()[0])]
        await h.session.close()
    asyncio.run(run())


def test_talking_over_jarvis_stops_him_and_keeps_only_what_was_heard():
    async def run():
        now = [1000.0]
        release = threading.Event()

        def respond(text, on_text, cancel, image=None):
            on_text("The forecast for tomorrow is sunny with a high of seventy two. ")
            on_text("In the evening there is a chance of storms rolling in from the west. ")
            cancel.wait(3)          # still writing when he cuts in
            release.set()
            return "The forecast for tomorrow is sunny with a high of seventy two."

        h = Harness(respond, synth_seconds=4.0, clock=lambda: now[0])
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "what's the weather tomorrow"})
        await wait_for(lambda: len(h.audio) == 1)
        now[0] += 2.0                                   # halfway through the first sentence
        await h.session.audio(pcm(400, True))           # he talks over it
        assert {"type": "stop_audio"} in h.sent
        await wait_for(lambda: release.is_set() and h.amended)
        original, content = h.amended[0]
        assert original == "The forecast for tomorrow is sunny with a high of seventy two."
        assert content.startswith("The forecast for tomorrow is sunny—")
        assert content.endswith("[cut off here: the owner started talking]")
        await h.session.close()
    asyncio.run(run())


def test_speaking_again_while_jarvis_thinks_replaces_the_question():
    async def run():
        calls = []

        def respond(text, on_text, cancel, image=None):
            calls.append(text)
            if len(calls) == 1:
                cancel.wait(3)
                return "[interrupted before answering]"
            return "Tomorrow and Sunday both look sunny, sir."

        h = Harness(respond)
        h.transcripts = ["and Sunday too"]
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "what's the weather tomorrow"})
        await wait_for(lambda: h.session.state == "thinking")
        await h.session.audio(pcm(500, True) + pcm(400, False))
        await wait_for(lambda: len(h.audio) == 1)
        assert calls == ["what's the weather tomorrow", "and Sunday too"]
        assert h.says() == ["Tomorrow and Sunday both look sunny, sir."]
        assert h.amended == [("[interrupted before answering]",
                              "[interrupted before answering: the owner started talking]")]
        assert {"type": "stop_audio"} not in h.sent     # nothing was playing
        await h.session.close()
    asyncio.run(run())


def test_a_noise_while_thinking_does_not_cancel_the_answer():
    async def run():
        h = Harness(lambda text, on_text, cancel, image=None: (time.sleep(0.2), "Done, sir. The fan is now off.")[1])
        h.transcripts = [""]                            # the "speech" transcribes to nothing
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "fan off"})
        await h.session.audio(pcm(500, True) + pcm(400, False))
        await wait_for(lambda: len(h.audio) == 1)
        assert h.amended == []
        await h.session.close()
    asyncio.run(run())


def test_the_conversation_closes_itself_after_a_long_silence():
    async def run():
        now = [0.0]
        h = Harness(lambda *a: "x", clock=lambda: now[0])
        h.session._idle_timeout = 10
        await h.session.control({"type": "start"})
        now[0] = 11
        orig = asyncio.sleep

        async def fast_sleep(s):
            await orig(0)
        live_voice.asyncio.sleep = fast_sleep
        try:
            await wait_for(lambda: h.session.state == "idle")
        finally:
            live_voice.asyncio.sleep = orig
        assert h.sent[-1] == {"type": "ended", "reason": "silence"}
        await h.session.close()
    asyncio.run(run())


def eager(text, step=5):
    c = SpeechChunker(eager_first=True)
    out = []
    for i in range(0, len(text), step):
        out += c.feed(text[i:i + step])
    return out + c.flush()


def test_the_first_chunk_can_end_at_a_pause_so_speech_starts_sooner():
    out = eager("1N4148 is the standard choice, sir — cheap, fast enough, and rated well beyond any "
                "relay coil voltage. If it is a bigger coil, use a 1N4007.")
    assert out[0] == "1N4148 is the standard choice, sir —"
    # Only the first: the rest keep whole-sentence seams.
    assert out[1] == "cheap, fast enough, and rated well beyond any relay coil voltage."


def test_an_eager_cut_never_strands_a_trailing_sir():
    out = eager("It absorbs the voltage spike when the coil de-energizes, sir. A relay coil's field collapses.")
    assert out[0] == "It absorbs the voltage spike when the coil de-energizes, sir."


def test_an_eager_cut_waits_for_the_word_after_the_comma():
    c = SpeechChunker(eager_first=True)
    assert c.feed("The garage door is closed now, s") == []      # "sir" or "so"? not yet known
    assert c.feed("o the house is secure. ") == ["The garage door is closed now,"]



# --- headset commands, looking, cards --------------------------------------------------------

def test_desk_commands_are_handled_without_the_brain():
    async def run():
        h = Harness(lambda *a: (_ for _ in ()).throw(AssertionError("a command must not reach the brain")))
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "Jarvis, set my desk here."})
        await wait_for(lambda: len(h.audio) == 1)
        assert {"type": "command", "name": "desk_here"} in h.sent
        assert h.says() == ["Desk set, sir."]
        assert h.recorded == [("Jarvis, set my desk here.", "Desk set, sir.")]
        await wait_for(lambda: h.session.state == "listening")
        await h.session.close()
    asyncio.run(run())


def test_command_matching_is_whole_utterance_only():
    assert live_voice.match_command("Let me draw my desk")[0] == "desk_draw"
    assert live_voice.match_command("show me the board please")[0] == "board_show"
    assert live_voice.match_command("set my desk here and turn on the lights") is None
    assert live_voice.match_command("what is on my desk") is None


def test_look_wording():
    for said in ["What pins does this sensor need?", "What is this?", "Look at this",
                 "Get me the pinout to hook up this arduino", "how do I wire these LEDs"]:
        assert live_voice.wants_look(said), said
    for said in ["What are you doing this weekend?", "This is great", "tell me about this project",
                 "turn on the lights"]:
        assert not live_voice.wants_look(said), said


def test_a_visual_question_gets_one_camera_frame():
    async def run():
        seen = []

        def respond(text, on_text, cancel, image=None):
            seen.append(image)
            return "That's a DHT22, sir. Three pins matter."

        h = Harness(respond)
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "What pins does this sensor need?"})
        await wait_for(lambda: any(m["type"] == "look" for m in h.sent))
        look = next(m for m in h.sent if m["type"] == "look")
        jpeg = bytes([0xFF, 0xD8]) + b"fake-jpeg" + bytes([0xFF, 0xD9])
        import base64
        await h.session.control({"type": "frame", "id": look["id"], "jpeg": base64.b64encode(jpeg).decode()})
        await wait_for(lambda: len(h.audio) == 1)
        assert seen == [jpeg]
        await h.session.close()
    asyncio.run(run())


def test_no_frame_in_time_means_answering_without_one(monkeypatch):
    monkeypatch.setattr(live_voice, "LOOK_TIMEOUT_S", 0.1)

    async def run():
        seen = []
        h = Harness(lambda text, on_text, cancel, image=None: seen.append(image) or "I can't see it from here, sir.")
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "What is this?"})
        await wait_for(lambda: len(h.audio) == 1)
        assert seen == [None]
        await h.session.close()
    asyncio.run(run())


def test_a_look_with_no_frame_tells_the_brain_it_cant_see(monkeypatch):
    monkeypatch.setattr(live_voice, "LOOK_TIMEOUT_S", 0.1)

    async def run():
        asked = []
        h = Harness(lambda text, on_text, cancel, image=None: asked.append(text) or "I can't see it, sir.")
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "What is this?"})
        await wait_for(lambda: len(h.audio) == 1)
        assert asked == ["What is this?" + live_voice.NO_FRAME_NOTE]
        await h.session.close()
    asyncio.run(run())


@pytest.mark.parametrize("said,command", [
    ("Take me to Home Depot", "navigate:home depot"),
    ("navigate to 123 Main Street", "navigate:123 main street"),
    ("Jarvis, get me directions to the Short Pump mall.", "navigate:short pump mall"),
    ("directions to Short Pump mall please", "navigate:short pump mall"),
    ("stop navigation", "navigate_stop"),
    ("Take me home", "navigate:home"),
    ("let's head home jarvis", "navigate:home"),
    ("take me to work", "navigate:work"),
    ("take it", "navigate_faster"),
    ("yes, take the faster route", "navigate_faster"),
    ("switch routes", "navigate_faster"),
    ("keep my route", "navigate_keep"),
    ("no thanks", "navigate_keep"),
    ("take it easy on the turns", None),
    ("cancel the directions", "navigate_stop"),
    ("what's the weather", None),
    ("take a photo", "photo"),
    ("Jarvis, take a picture of this", "photo"),
    ("snap that", "photo"),
    ("what's in this photo", None),
    ("start recording", "video_start"),
    ("record a video please", "video_start"),
    ("take a video of this", "video_start"),
    ("film this", "video_start"),
    ("stop recording", "video_stop"),
    ("stop the video", "video_stop"),
    ("that's a wrap", "video_stop"),
    ("stop the music", None),
])
def test_phone_commands(said, command):
    got = live_voice.match_phone_command(said)
    assert (got[0] if got else None) == command


def test_the_quest_doesnt_take_phone_commands():
    assert live_voice.match_command("take me to Home Depot") is None


def test_a_card_staged_by_show_content_is_sent_after_the_turn():
    async def run():
        cards = [{"kind": "text", "title": "DHT22 pinout", "body": "1 VCC  2 DATA  4 GND"}]
        h = Harness(lambda text, on_text, cancel, image=None: "Pinout's up in front of you, sir.",
                    pop_card=lambda: cards.pop(0) if cards else None)
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "show me the pinout"})
        await wait_for(lambda: any(m["type"] == "card" for m in h.sent))
        card = next(m for m in h.sent if m["type"] == "card")
        assert card == {"type": "card", "kind": "text", "title": "DHT22 pinout", "body": "1 VCC  2 DATA  4 GND"}
        await h.session.close()
    asyncio.run(run())


def test_reset_board_command():
    assert live_voice.match_command("Jarvis, reset the board")[0] == "board_reset"
    assert live_voice.match_command("tidy up the panels")[0] == "board_reset"


def test_scan_room_command():
    assert live_voice.match_command("Jarvis, scan my room")[0] == "scan_room"
    assert live_voice.match_command("map the room please")[0] == "scan_room"
    assert live_voice.match_command("is there a room scan on file") is None


def test_desktop_commands():
    assert live_voice.match_command("Jarvis, show my desktop")[0] == "desktop_show"
    assert live_voice.match_command("open my computer please")[0] == "desktop_show"
    assert live_voice.match_command("close the desktop")[0] == "desktop_hide"
    assert live_voice.match_command("why is my computer slow") is None


def test_media_commands():
    assert live_voice.match_command("Jarvis, show me my videos")[0] == "media_show"
    assert live_voice.match_command("let's watch some tv")[0] == "media_live"
    assert live_voice.match_command("close the video")[0] == "media_hide"
    assert live_voice.match_command("open YouTube") == ("open_app:youtube", "Opening Youtube, sir.")
    assert live_voice.match_command("Jarvis, launch Netflix please")[0] == "open_app:netflix"
    assert live_voice.match_command("what should I watch on Netflix") is None


def test_taking_the_hands_back_from_an_app_window():
    assert live_voice.match_command("back to Jarvis")[0] == "focus_jarvis"
    assert live_voice.match_command("okay, go back to Jarvis please")[0] == "focus_jarvis"
    assert live_voice.match_command("give me control back")[0] == "focus_jarvis"
    assert live_voice.match_command("Jarvis, take control")[0] == "focus_jarvis"
    assert live_voice.match_command("I'll get back to you on that") is None


def test_pausing_and_resuming_whatever_is_playing():
    assert live_voice.match_command("pause")[0] == "media_pause"
    assert live_voice.match_command("Jarvis, pause the movie")[0] == "media_pause"
    assert live_voice.match_command("pause it please")[0] == "media_pause"
    assert live_voice.match_command("resume")[0] == "media_resume"
    assert live_voice.match_command("okay play the show")[0] == "media_resume"
    assert live_voice.match_command("unpause")[0] == "media_resume"
    assert live_voice.match_command("stop the movie")[0] == "media_hide"     # stop still closes it
    assert live_voice.match_command("play some music in the kitchen") is None
    assert live_voice.match_command("should I pause my workout") is None


def test_document_and_model_commands():
    assert live_voice.match_command("next page")[0] == "doc_next"
    assert live_voice.match_command("go back a page")[0] == "doc_prev"
    assert live_voice.match_command("go to page 12") == ("doc_page:12", "Page 12.")
    assert live_voice.match_command("close the diagram")[0] == "doc_close"
    assert live_voice.match_command("show my 3d models")[0] == "models_show"
    assert live_voice.match_command("close the model")[0] == "models_hide"
    assert live_voice.match_command("design me a wall hook for the headset") is None   # the brain's (design_3d)


def test_grid_commands():
    assert live_voice.match_command("show the grid")[0] == "grid_show"
    assert live_voice.match_command("Jarvis, pull up my work agents")[0] == "grid_show"
    assert live_voice.match_command("ask VOLTA for a wiring diagram") is None      # the brain's (grid tools)


def test_lamp_pin_commands():
    assert live_voice.match_command("pin my lights")[0] == "lamps_pick"
    assert live_voice.match_command("Jarvis, open the lamp pins")[0] == "lamps_pick"
    assert live_voice.match_command("turn on the lamp") is None            # that's the brain's (or the fast path's)


def test_day_wall_commands():
    assert live_voice.match_command("show my day")[0] == "day_show"
    assert live_voice.match_command("Jarvis, pull up my schedule")[0] == "day_show"
    assert live_voice.match_command("what does my day look like")[0] == "day_show"
    assert live_voice.match_command("hide the agenda")[0] == "day_hide"
    assert live_voice.match_command("what's on my agenda for Tuesday") is None    # a question for the brain


def test_canvas_commands():
    assert live_voice.match_command("Show me the canvas")[0] == "canvas_show"
    assert live_voice.match_command("Jarvis, show me what you've been making")[0] == "canvas_show"
    assert live_voice.match_command("hide the canvas please")[0] == "canvas_hide"
    assert live_voice.match_command("paint me a canvas of a lighthouse") is None


# --- private looks: the local model on simrig, never the cloud, never kept ------------------------

def _never_the_cloud(text, on_text, cancel, image=None):
    raise AssertionError("a private look must not reach the cloud brain")


async def _send_frame(h, jpeg):
    import base64
    await wait_for(lambda: any(m["type"] == "look" for m in h.sent))
    look = next(m for m in h.sent if m["type"] == "look")
    await h.session.control({"type": "frame", "id": look["id"], "jpeg": base64.b64encode(jpeg).decode()})


JPEG = bytes([0xFF, 0xD8]) + b"private-frame" + bytes([0xFF, 0xD9])


def test_private_look_wording():
    for said in ("Look privately, what is this?", "privately, what am I holding", "keep this private, read the label",
                 "don't send this anywhere, what does it say", "use your local eyes on this"):
        assert live_voice.wants_private_look(said), said
    for said in ("what is this", "is it raining locally", "send this to Nadia", "look at this"):
        assert not live_voice.wants_private_look(said), said


def test_a_private_look_is_answered_locally_and_never_recorded():
    async def run():
        seen = []

        def private(text, on_text, cancel, image):
            seen.append((text, image))
            on_text("It's a prescription bottle, sir. ")
            return "It's a prescription bottle, sir."

        h = Harness(_never_the_cloud, respond_private=private)
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "Look privately, what is this?"})
        await _send_frame(h, JPEG)
        await wait_for(lambda: len(h.audio) == 1)
        assert seen == [("Look privately, what is this?", JPEG)]
        assert h.says() == ["It's a prescription bottle, sir."]
        await asyncio.sleep(0.2)
        assert h.recorded == [] and h.amended == []
        await h.session.close()
    asyncio.run(run())


def test_every_look_is_private_while_private_mode_is_on():
    async def run():
        seen = []
        h = Harness(_never_the_cloud, respond_private=lambda t, o, c, i: seen.append(i) or "A watch, sir.",
                    private_mode=lambda: True)
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "What is this?"})
        await _send_frame(h, JPEG)
        await wait_for(lambda: len(h.audio) == 1)
        assert seen == [JPEG]
        await h.session.close()
    asyncio.run(run())


def test_private_mode_only_takes_looks_not_every_question():
    async def run():
        h = Harness(lambda text, on_text, cancel, image=None: "Seventy two and sunny, sir.",
                    respond_private=lambda *a: (_ for _ in ()).throw(AssertionError("not a look")),
                    private_mode=lambda: True)
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "what's the weather tomorrow"})
        await wait_for(lambda: len(h.audio) == 1)
        assert not any(m["type"] == "look" for m in h.sent)
        await h.session.close()
    asyncio.run(run())


def test_without_a_local_path_a_private_look_is_refused_not_sent_out():
    async def run():
        h = Harness(_never_the_cloud)
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "privately, what does this say"})
        await _send_frame(h, JPEG)
        await wait_for(lambda: " ".join(h.says()) == live_voice.PRIVATE_NOT_SET_UP)
        await h.session.close()
    asyncio.run(run())


def test_unsure_whether_private_means_private():
    async def run():
        seen = []

        def broken_mode():
            raise RuntimeError("lock state unavailable")

        h = Harness(_never_the_cloud, respond_private=lambda t, o, c, i: seen.append(i) or "A key, sir.",
                    private_mode=broken_mode)
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "What is this?"})
        await _send_frame(h, JPEG)
        await wait_for(lambda: len(h.audio) == 1)
        assert seen == [JPEG]
        await h.session.close()
    asyncio.run(run())


def test_a_private_look_with_no_frame_says_so(monkeypatch):
    monkeypatch.setattr(live_voice, "LOOK_TIMEOUT_S", 0.1)

    async def run():
        h = Harness(_never_the_cloud, respond_private=lambda *a: (_ for _ in ()).throw(AssertionError("no frame")))
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "look privately at this"})
        await wait_for(lambda: " ".join(h.says()) == live_voice.PRIVATE_NO_FRAME)
        await h.session.close()
    asyncio.run(run())


def test_a_sentence_that_trails_off_is_unfinished():
    assert live_voice.sounds_unfinished("I think the work we did last night might have broken the")
    assert live_voice.sounds_unfinished("connection between you and")
    assert live_voice.sounds_unfinished("So I was thinking,")
    assert live_voice.sounds_unfinished("and then...")
    for done in ("Turn the kitchen light on", "Turn the kitchen light on.", "What am I looking at?",
                 "I need the Simrig", "what's it for", "I don't know why", ""):
        assert not live_voice.sounds_unfinished(done), done


def test_a_pause_mid_sentence_becomes_one_turn():
    async def go():
        session, sent = _session_for_continuation()
        await session._utterances.put(b"second-part")
        more = await session._continuation(asyncio.get_running_loop())
        assert more == "connection between you and Home Assistant."

    asyncio.run(go())


def test_no_continuation_when_he_stays_quiet(monkeypatch):
    monkeypatch.setattr(live_voice, "CONTINUE_WAIT_S", 0.1)

    async def go():
        session, _ = _session_for_continuation()
        assert await session._continuation(asyncio.get_running_loop()) is None

    asyncio.run(go())


def test_a_typed_turn_is_not_taken_as_the_rest_of_a_sentence():
    async def go():
        session, _ = _session_for_continuation()
        await session._utterances.put(live_voice._Typed("What am I looking at?", "dock-look"))
        assert await session._continuation(asyncio.get_running_loop()) is None
        assert isinstance(session._utterances.get_nowait(), live_voice._Typed)   # put back, not lost

    asyncio.run(go())


def _session_for_continuation():
    session = live_voice.LiveSession.__new__(live_voice.LiveSession)
    session._utterances = asyncio.Queue()
    session._clock = __import__("time").monotonic
    session.state = "listening"
    session._endpointer = type("E", (), {"speaking": False})()
    session._transcribe = lambda audio: "connection between you and Home Assistant."
    return session, []


def test_a_button_press_waits_for_the_answer_instead_of_cutting_it_off():
    async def run():
        asked = []

        def respond(text, on_text, cancel, image=None):
            asked.append(text)
            if text == "is home assistant broken":
                time.sleep(0.3)                      # the answer he's waiting for, still coming
            return f"Answer to {text}."

        h = Harness(respond)
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "is home assistant broken"})
        await asyncio.sleep(0.05)
        await h.session.control({"type": "text", "text": "tell me about this", "via": "dock-look"})
        await wait_for(lambda: len(asked) == 2 and len(h.audio) == 2)
        assert h.says() == ["Answer to is home assistant broken.", "Answer to tell me about this."]
        assert h.amended == []                       # nothing was cut off
        await h.session.close()
    asyncio.run(run())


def test_a_repeat_press_of_the_same_button_is_ignored():
    async def run():
        asked = []
        h = Harness(lambda text, on_text, cancel, image=None: asked.append(text) or "Sure, sir.")
        await h.session.control({"type": "start"})
        for _ in range(3):
            await h.session.control({"type": "text", "text": "tell me about this", "via": "dock-look"})
        await wait_for(lambda: len(h.audio) >= 1)
        await asyncio.sleep(0.2)
        assert asked == ["tell me about this"]
        await h.session.close()
    asyncio.run(run())


def test_a_spoken_sentence_with_a_pause_in_it_is_one_turn():
    async def run():
        asked = []
        h = Harness(lambda text, on_text, cancel, image=None: asked.append(text) or "I'll check, sir.")
        h.transcripts = ["I think the work last night broke the", "connection to Home Assistant."]
        await h.session.control({"type": "start"})
        await h.session.audio(pcm(800, True) + pcm(400, False))      # first part, then a pause
        await asyncio.sleep(0.3)
        await h.session.audio(pcm(800, True) + pcm(400, False))      # he carries on
        await wait_for(lambda: len(h.audio) == 1)
        assert asked == ["I think the work last night broke the connection to Home Assistant."]
        await h.session.close()
    asyncio.run(run())


def test_gimbal_commands():
    for said in ("track my head", "start tracking my head", "head control on", "take control of the gimbal"):
        assert live_voice.match_command(said)[0] == "gimbal_on", said
    for said in ("stop tracking", "head control off", "release the gimbal", "stop following my head"):
        assert live_voice.match_command(said)[0] == "gimbal_off", said
    for said in ("recenter", "re-center the gimbal", "centre the camera"):
        assert live_voice.match_command(said)[0] == "gimbal_center", said
    assert live_voice.match_command("what does a gimbal do") is None


def test_rover_builder_commands():
    assert live_voice.match_command("open the rover builder")[0] == "rover_open"
    assert live_voice.match_command("let's build a rover")[0] == "rover_open"
    assert live_voice.match_command("close the rover builder")[0] == "rover_close"
    assert live_voice.match_command("find part 18 inch channel")[0] == "rover_find:18 inch channel"
    assert live_voice.match_command("find me a part dual side mount")[0] == "rover_find:dual side mount"
    assert live_voice.match_command("save the rover")[0] == "rover_save"
    assert live_voice.match_command("show me the bill of materials")[0] == "rover_bom"
    assert live_voice.match_command("what's a rover") is None


def test_pointer_commands():
    for said in ("pointers off", "turn off the pointers", "turn the lasers off", "hands only", "hide the rays"):
        assert live_voice.match_command(said)[0] == "pointers_off", said
    for said in ("pointers on", "turn the pointers back on", "show the rays"):
        assert live_voice.match_command(said)[0] == "pointers_on", said


def test_mat_commands():
    assert live_voice.match_command("set up a mat")[0] == "mat_setup"
    assert live_voice.match_command("set up the build mat")[0] == "mat_setup:build"
    assert live_voice.match_command("set up my mouse pad")[0] == "mat_setup"
    assert live_voice.match_command("show my mats")[0] == "mat_show"
    assert live_voice.match_command("forget my mats")[0] == "mat_forget"
    assert live_voice.match_command("cancel the mat setup")[0] == "mat_cancel"


def test_mat_and_drawing_phrases_from_the_first_try():
    # 2026-10-13: "set the mat" fell through to the brain, which said it couldn't.
    assert live_voice.match_command("set the mat")[0] == "mat_setup"
    assert live_voice.match_command("set my desk here")[0] == "desk_here"
    assert live_voice.match_command("stop drawing")[0] == "desk_draw_cancel"


# --- 2026-10-13: "set the matte", and "I can't trigger that one myself" --------------------

def test_mat_commands_survive_speech_to_texts_spellings():
    assert live_voice.match_command("Set the map.")[0] == "mat_setup"
    assert live_voice.match_command("Let's set the matte.")[0] == "mat_setup"
    assert live_voice.match_command("set up the build matt") == (
        "mat_setup:build", "Rest a fingertip on the front-left corner of the mat, sir.")
    assert live_voice.match_command("show my mattes")[0] == "mat_show"
    assert live_voice.match_command("forget my matts")[0] == "mat_forget"
    assert live_voice.match_command("matte black or gloss for the print") is None


def test_a_command_the_brain_queued_is_sent_after_the_turn():
    async def run():
        queued = [["mat_setup:build"]]
        h = Harness(lambda text, on_text, cancel, image=None: "Setting up the build mat, sir.",
                    drain_commands=lambda: queued.pop(0) if queued else [])
        await h.session.control({"type": "start"})
        await h.session.control({"type": "text", "text": "can we get the build mat going"})
        await wait_for(lambda: any(m["type"] == "command" for m in h.sent))
        assert [m for m in h.sent if m["type"] == "command"] == [{"type": "command", "name": "mat_setup:build"}]
        await h.session.close()
    asyncio.run(run())
