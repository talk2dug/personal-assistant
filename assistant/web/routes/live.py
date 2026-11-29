"""The live voice WebSocket: a continuous conversation with Jarvis (core/live_voice.py).

Built for the Quest 3 headset; any client that can stream 16 kHz PCM and play WAVs can use
it. Who is talking is settled before the socket is accepted, and only the owner gets in:
a paired device's own token (core/paired_devices.py), or a logged-in owner web session for
testing from a browser. The shared Pi terminal key is deliberately NOT accepted -- those
terminals stand in rooms where anyone can talk, which is why their /turn gates on camera
presence; a live session runs as the owner with nothing gating it.
"""
import asyncio
import functools
import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

import numpy as np

from ...core import db, headset_commands, paired_devices, studio_voice, ui_content
from ...core.engine import handle_message
from ...core.live_voice import LiveSession, load_vad, match_phone_command

logger = logging.getLogger(__name__)
router = APIRouter(tags=["live"])

# Close codes the client can act on (4000-4999 are the application's own).
UNAUTHORIZED = 4401
UNAVAILABLE = 4503


def _headset_device(ws: WebSocket) -> int | None:
    token = ws.headers.get("authorization", "").removeprefix("Bearer ").strip() or ws.query_params.get("token", "")
    device = paired_devices.resolve_token(ws.app.state.cfg.db_path, token) if token else None
    return device["device_id"] if device else None


def _owner_id(ws: WebSocket) -> tuple[int | None, str]:
    """(user id, who) for an owner credential, else (None, why)."""
    cfg = ws.app.state.cfg
    token = ws.headers.get("authorization", "").removeprefix("Bearer ").strip() or ws.query_params.get("token", "")
    if token:
        device = paired_devices.resolve_token(cfg.db_path, token)
        if device is None:
            return None, "unknown or revoked device token"
        user = db.get_user_by_id(cfg.db_path, device["user_id"])
        if user is None or user["role"] != "owner":
            return None, "device is not paired to the owner"
        return user["id"], device["name"]
    user_id = ws.scope.get("session", {}).get("user_id") if "session" in ws.scope else None
    if user_id is not None:
        user = db.get_user_by_id(cfg.db_path, user_id)
        if user is not None and user["role"] == "owner":
            return user["id"], "web session"
    return None, "no credential"


def _owner_contexts(state) -> dict:
    """Everything an owner turn gets -- the same set chat.py hands the owner."""
    return {
        "era": state.era, "calendar": state.calendar, "mail": state.mail, "obsidian": state.obsidian,
        "home_assistant": state.home_assistant, "business": state.business, "personal": state.personal,
        "airbnb": state.airbnb, "ticketmaster": state.ticketmaster, "kroger": state.kroger,
        "ccxt": state.ccxt, "letterstream": state.letterstream, "git_ops": state.git_ops,
        "omada": state.omada, "recipe": state.recipe, "cellular_ctx": state.cellular_ctx,
        "local_llm": state.local_llm,
    }


_VIEWING = {
    # The Jarvis iPhone app (ios_app/), on its own screen.
    "iphone": ("his iPhone, in the Jarvis app. He may be talking or typing. Anything you put up with "
               "show_content appears as a card on his phone screen, so put lists, numbers and details "
               "there and keep what you say short. The headset commands (desk, board, canvas, studio, "
               "mats, media, rover) do nothing here -- don't run them. Turn-by-turn driving "
               "directions do work: headset_command navigate with the destination as arg (a place "
               "name or address; the phone finds it with Apple Maps near him) starts them, "
               "navigate_stop ends them; when the phone offers a faster route in traffic, "
               "navigate_faster takes it and navigate_keep turns it down. When a question is about "
               "something in front of him, a photo from the phone's back camera is attached"),
    # The same app paired with his Meta Ray-Ban Display glasses: voice in his ear, the camera
    # on his face, a small display.
    "glasses": ("his Meta Ray-Ban Display glasses, through the Jarvis iPhone app. You speak in his ear "
                "and he can't easily read long text, so answer in a sentence or two. A card from "
                "show_content shows on the glasses' small display -- keep its title and body very "
                "short. The headset commands (desk, board, canvas, studio, mats, media, rover) do "
                "nothing here -- don't run them. Turn-by-turn driving directions do work, spoken in "
                "his ear with the next turn on the display: headset_command navigate with the "
                "destination as arg (a place name or address; the phone finds it with Apple Maps "
                "near him) starts them, navigate_stop ends them; when the phone offers a faster "
                "route in traffic, navigate_faster takes it and navigate_keep turns it down. When a "
                "question is about something in front of him, a photo from the glasses' camera is attached"),
}


# The glasses' camera starts cold for each look: the session wakes it and the phone joins the
# glasses' own Wi-Fi before a photo can come back (ios_app/Jarvis/Glasses.swift).
GLASSES_LOOK_TIMEOUT_S = 15.0


@router.websocket("/api/live")
async def live(ws: WebSocket):
    user_id, who = _owner_id(ws)
    if user_id is None:
        logger.warning("live voice: refused a connection (%s)", who)
        await ws.close(code=UNAUTHORIZED)
        return
    state = ws.app.state
    cfg = state.cfg
    stt = getattr(state, "stt", None)
    if stt is None or not hasattr(stt, "transcribe_pcm"):
        await ws.close(code=UNAVAILABLE)
        return
    await ws.accept()
    logger.info("live voice: %s connected", who)

    speaker = getattr(state, "speaker", None)
    synthesize = speaker.synthesize if speaker is not None and speaker.available() else None

    def warm():
        # Everything the first answer would otherwise wait on, loaded while he's still
        # putting the headset on: measured ~1 s for whisper and ~3 s for Piper, cold.
        load_vad()
        try:
            stt.transcribe_pcm(np.zeros(8000, np.float32))
        except Exception:  # noqa: BLE001
            logger.warning("live voice: speech-to-text failed to warm", exc_info=True)
        if synthesize is not None:
            speaker.prepare()

    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, warm)

    # Tells the brain where he is, so a card goes up instead of a paragraph being read out.
    # The Quest sends no `client`; the iPhone app (ios_app/) says which surface it is.
    viewing = _VIEWING.get(ws.query_params.get("client", "")) or ("his Quest 3 headset, in mixed reality. Anything you put up with show_content "
               "appears as a card floating in front of him. The headset itself catches these when he "
               "says them plainly; when it didn't (speech-to-text garbles 'mat' as 'matte'/'Matt'/'map', "
               "or he words it differently) run it with headset_command -- never tell him you can't: 'set my desk here', 'draw my desk', 'forget my desk', "
               "'show/hide the board', 'reset the board', 'show/hide the canvas', 'show/hide my desktop' (this PC's screen, with keyboard), 'show my day' / 'hide my day' (today as a timeline he can hang on a wall), 'pin my lights' (switches he places by the real lamps), show_document (a PDF or drawing opens on a page viewer in front of him -- find the real document first), design_3d (a 3D object you write in OpenSCAD appears on his 3D viewer; STL saved for printing), show_3d_model with a query (his own collection of thousands of STL/3MF/OBJ files -- find_3d_models searches it), 'open the studio' / 'close the studio' (his Design Studio bench: Tinkercad-style design at 1:1 on his desk -- he grabs, moves, groups and makes holes with his hands, and you edit the SAME design with the studio_* tools while he watches; for anything made of parts -- boxes, enclosures, brackets, mounts for a Pi/ESP32, braces, drilled or screw holes -- use the studio rather than design_3d, and keep design_3d for freeform one-offs; 'this'/'these' means what he has selected (studio_state); before printing read studio_print's plan to him and wait for yes), 'set up the mat' / 'set up the build mat' (he rests a fingertip still for a second on three corners in turn -- front-left, front-right, back-left -- of one of his white desk mats; a label on the mat says which corner is next, and you can't see it from here, so if he says nothing's happening tell him to move his fingertip onto the next corner and hold it still, or run mat_setup again). What a saved mat does TODAY, and nothing more: the rover builder opens on the nearest one. There is no 'activate', nothing turns on when he walks up to one. 'show my mats' outlines them, 'forget my mats' clears them all, 'pointers off' / 'pointers on' (hands only, no rays), 'open the rover builder' / 'find part ...' / 'show the bill of materials' (the Actobotics rover workbench), 'track my head' / 'stop tracking' / 'recenter' (his head drives the gimbal on his gimbal Pi and its camera opens in front of his eyes -- the headset does this itself, no tool needed), 'show the grid' (his ARES//GRID agents' UI from the work Mac; talk to those agents for him with the grid_* tools -- and when he's looking at a device, tell the agent what it is), 'show my media' / 'watch live TV' (live channels play inside the headset), 'open YouTube/Prime/Netflix/Pluto/Twitch' (plays in a browser screen inside the headset app, so he keeps his hands and you; ESPN and Bigscreen open their own apps, which take his hands until closed), 'pause' / 'resume' (whatever is playing), 'look privately' (answered by a local model and never shown to you), and if he asks you to make, draw or imagine a picture, call generate_media with kind 'image' and canvas true -- it renders onto the canvas in front of him in about half a minute, 'scan my room', 'come here', and 'we're done' to end "
               "the conversation; he starts talking by pinching your orb or pressing A/X. When a "
               "question is about something in front of him, a photo from the headset camera is "
               "attached")

    # Where he is in the apartment (RoomScale.cs sends {"type": "where", "room", "near"} as it changes).
    where = {"room": "", "near": []}

    def place() -> str:
        if not where["room"] and not where["near"]:
            return ""
        room = f"He's in the {where['room']}" if where["room"] else "He's in a room he hasn't named"
        near = f", standing by his {', '.join(where['near'])}" if where["near"] else ""
        return f". {room}{near} -- answer for where he is (his printers are in the living room)"

    def respond(text, on_text, cancel, image=None):
        return handle_message(
            cfg.db_path, state.llm, user_id, text, tz_name=cfg.timezone, voice_brief=True,
            on_text=on_text, cancel=cancel, image_bytes=image,
            viewing_context=viewing + place() + (" -- the attached photo is what he is looking at through it right now"
                                                 if image else ""),
            **_owner_contexts(state))

    def record(user_text, reply):
        db.add_message(cfg.db_path, user_id, "user", user_text)
        db.add_message(cfg.db_path, user_id, "assistant", reply)

    # Private looks: simrig's local vision model, nothing kept (core/private_vision.py).
    device_id = _headset_device(ws)
    vision_host = getattr(cfg, "gpu_bridge_host", None) or "http://192.168.0.139:11434"

    def respond_private(text, on_text, cancel, image):
        from ...core import private_vision
        try:
            return private_vision.answer(cfg.db_path, vision_host, text, image, on_text=on_text, cancel=cancel,
                                         model=getattr(cfg, "local_llm_model", None) or private_vision.MODEL)
        except private_vision.Unavailable as e:
            return f"I can't look privately right now, sir: {e}. I haven't sent it anywhere."

    def private_mode():
        from ...core import private_media
        return private_media.locks.unlocked(device_id, touch=False)

    session = LiveSession(
        transcribe=stt.transcribe_pcm, respond=respond, synthesize=synthesize,
        send_json=ws.send_json, send_bytes=ws.send_bytes, record=record,
        amend=functools.partial(db.amend_assistant_message, cfg.db_path, user_id),
        pop_card=functools.partial(ui_content.pop_pending_content, cfg.db_path, user_id),
        drain_commands=functools.partial(headset_commands.drain, user_id),
        instant=functools.partial(studio_voice.handle, cfg),
        respond_private=respond_private, private_mode=private_mode,
        end_silence_ms=getattr(cfg, "live_end_silence_ms", 600),
        idle_timeout=getattr(cfg, "live_idle_timeout_seconds", 600),
        look_timeout=GLASSES_LOOK_TIMEOUT_S if ws.query_params.get("client") == "glasses" else None,
        match=match_phone_command if ws.query_params.get("client") in _VIEWING else None,
    )
    await ws.send_json({"type": "ready", "who": who, "sample_rate": 16000, "voice": synthesize is not None})
    headset_commands.connected(user_id)
    try:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break
            if message.get("bytes"):
                await session.audio(message["bytes"])
            elif message.get("text"):
                try:
                    msg = json.loads(message["text"])
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and msg.get("type") == "where":
                    room = str(msg.get("room") or "")[:40]
                    near = [str(n)[:40] for n in (msg.get("near") or [])][:8]
                    if room != where["room"] or near != where["near"]:
                        logger.info("live voice: he's in %s%s", room or "an unnamed room", f", by {near}" if near else "")
                    where.update(room=room, near=near)
                elif isinstance(msg, dict):
                    await session.control(msg)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        logger.exception("live voice: connection failed")
    finally:
        headset_commands.disconnected(user_id)
        await session.close()
        logger.info("live voice: %s disconnected", who)
