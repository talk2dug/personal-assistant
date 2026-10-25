"""Talk to Jarvis's live voice endpoint (/api/live) with synthesized speech, and time it.

Stands in for the Quest headset until the app exists, and is how the latency target
("first word ~2-3 s after he stops talking, down from ~7") gets measured instead of
assumed. Speech is made with Piper on this machine, streamed in real time as 20 ms PCM
frames exactly as a headset mic would send it, with silence after so the server's own
end-of-speech detection decides when the question is over.

    python scripts/live_voice_probe.py "what pins does a DHT22 need on an Arduino?"
    python scripts/live_voice_probe.py --barge "tell me about the solar system"
    python scripts/live_voice_probe.py --goodbye

Run on the Jarvis box: it pairs itself with a temporary device token (revoked at exit)
straight through the database, so no approval step is needed.
"""
import argparse
import asyncio
import io
import json
import os
import sys
import time
import wave

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from assistant.core import db, paired_devices  # noqa: E402
from assistant.core.tts import Speaker  # noqa: E402

FRAME = 320  # 20 ms at 16 kHz


def speech(speaker: Speaker, text: str) -> np.ndarray:
    wav = speaker.synthesize(text)
    with wave.open(io.BytesIO(wav)) as w:
        rate = w.getframerate()
        a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)
    n = int(len(a) * 16000 / rate)
    a = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a)
    # Trim the voice's own leading/trailing silence so "end of speech" is the last word.
    loud = np.flatnonzero(np.abs(a) > 300)
    return a[loud[0]:loud[-1] + 1].astype(np.int16) if len(loud) else a.astype(np.int16)


async def stream(ws, samples: np.ndarray, then_silence: float = 0.0):
    t0 = time.perf_counter()
    pcm = np.concatenate([samples, np.zeros(int(16000 * then_silence), np.int16)])
    for i in range(0, len(pcm), FRAME):
        await ws.send(pcm[i:i + FRAME].tobytes())
        # real time, like a microphone
        await asyncio.sleep(max(0.0, t0 + (i + FRAME) / 16000 - time.perf_counter()))


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="?", default="Jarvis, what pins does a DHT twenty two sensor need on an Arduino?")
    ap.add_argument("--barge", action="store_true", help="talk over the answer once it starts")
    ap.add_argument("--goodbye", action="store_true", help="just say we're done")
    ap.add_argument("--url", default="ws://127.0.0.1:8080/api/live")
    ap.add_argument("--out", default=None, help="save Jarvis's reply audio here")
    args = ap.parse_args()

    from websockets.asyncio.client import connect
    from assistant.config import load_config

    cfg = load_config("config.json")
    owner = next(u for u in cfg.users if u.role == "owner")
    owner_id = db.get_user_by_chat_id(cfg.db_path, owner.telegram_chat_id)["id"]
    token = paired_devices.issue_token(cfg.db_path, owner_id, "latency probe")
    device_id = paired_devices.resolve_token(cfg.db_path, token)["device_id"]
    speaker = Speaker(voice_path=cfg.piper_voice_path)    # Piper only: keep simrig out of it

    said = "Okay, we're done. Talk to you later." if args.goodbye else args.question
    question = speech(speaker, said)
    marks, replies, audio = {}, [], []
    try:
        async with connect(args.url, additional_headers={"Authorization": f"Bearer {token}"},
                           max_size=None) as ws:
            print("<-", json.loads(await ws.recv()))
            await ws.send(json.dumps({"type": "start"}))

            async def listen():
                while True:
                    msg = await ws.recv()
                    now = time.perf_counter()
                    if isinstance(msg, bytes):
                        audio.append(msg)
                        marks.setdefault("first_audio", now)
                        continue
                    m = json.loads(msg)
                    t = f"+{now - marks['spoke_end']:.2f}s" if "spoke_end" in marks else ""
                    print("<-", t, m)
                    if m["type"] == "heard":
                        marks.setdefault("heard", now)
                    elif m["type"] == "say":
                        marks.setdefault("first_say", now)
                        replies.append(m["text"])
                    elif m["type"] == "stop_audio":
                        marks["stopped"] = now
                    elif m["type"] == "ended":
                        return
                    elif m["type"] == "state" and m["state"] == "listening" and "first_say" in marks:
                        marks.setdefault("done", now)

            listener = asyncio.create_task(listen())
            await stream(ws, np.zeros(8000, np.int16))          # half a second of room tone
            await stream(ws, question)
            marks["spoke_end"] = time.perf_counter()
            if args.barge:
                while "first_audio" not in marks:
                    await stream(ws, np.zeros(1600, np.int16))
                await stream(ws, np.zeros(16000, np.int16))     # let him get a second in
                marks["barge"] = time.perf_counter()
                await stream(ws, speech(speaker, "Actually, never mind that."), then_silence=1.5)
            else:
                deadline = time.perf_counter() + 90
                while not listener.done() and "done" not in marks and time.perf_counter() < deadline:
                    await stream(ws, np.zeros(1600, np.int16))  # a live mic keeps sending
            if not args.goodbye:
                await asyncio.sleep(1.0)
                await ws.send(json.dumps({"type": "end"}))
            await asyncio.wait_for(listener, 30)
    finally:
        paired_devices.revoke(cfg.db_path, owner_id, device_id)

    end = marks["spoke_end"]
    print()
    print(f"said: {said!r}")
    for key in ("heard", "first_say", "first_audio", "stopped", "done"):
        if key in marks:
            base = marks["barge"] if key == "stopped" else end
            print(f"  {key:12s} {marks[key] - base:6.2f} s after {'the barge' if key == 'stopped' else 'speech ended'}")
    print("reply:", " ".join(replies))
    if args.out:
        root, ext = os.path.splitext(args.out)
        for i, chunk in enumerate(audio):
            with open(f"{root}_{i + 1}{ext or '.wav'}", "wb") as f:
                f.write(chunk)


if __name__ == "__main__":
    asyncio.run(main())
