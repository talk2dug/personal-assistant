"""Entrypoint for the web UI (jarvis-web.service) — separate process from main.py's
Telegram bot, sharing config/db but running independently."""
import logging

import uvicorn

from .config import load_config
from .core import business_db, cellular, db, media_scan, pipelines, ui_content, vision, radio
from .core.setup import (
    build_airbnb_context, build_business_context, build_calendar_context, build_ccxt_context,
    build_era_context, build_git_ops_context, build_gpu_bridge, build_cellular_context, build_home_assistant_context,
    build_kroger_context, build_letterstream_context, build_llm, build_local_llm_context,
    build_mail_context, build_obsidian_context, build_omada_context, build_personal_context,
    build_recipe_context, build_ticketmaster_context,
)
from .core.stt import Transcriber
from .core.tts import Speaker
from .web.app import create_app

from .core.logging_setup import setup_logging

setup_logging("jarvis-web")
logger = logging.getLogger(__name__)


def _seed_cameras(cfg) -> None:
    """Same seeding as main.py -- add_camera is an upsert, so both processes doing this
    at startup is harmless (identical to how both already upsert users)."""
    for cam in cfg.cameras or []:
        try:
            vision.add_camera(
                cfg.db_path, cam["key"], cam["name"], cam["url"],
                kind=cam.get("kind", "mjpeg"), location=cam.get("location", ""),
                motion_threshold=cam.get("motion_threshold", 0.012),
                recordable=cam.get("recordable", True),
            )
        except Exception:
            logger.exception("failed to seed camera %r from config", cam.get("key"))


def main() -> None:
    cfg = load_config()
    db.init_db(cfg.db_path)
    # The catalogue is written by scripts/scan_network_media.py, which may never have
    # run on a fresh install — create the tables here so the Media page returns empty
    # results rather than a 500.
    media_scan.init_media_db(cfg.db_path)
    # review_items is the Review page's single decision queue -- pending_actions (Kroger/
    # CCXT/mail/HA/git confirmations) get a linked row there regardless of whether the
    # business feature itself is configured, so this can't stay gated behind that flag.
    business_db.init_business_db(cfg.db_path)
    # show_camera/list_cameras/add_camera are always-on tools (see engine.py's CAMERA_TOOLS),
    # not behind a build_*_context flag, so the cameras table must exist unconditionally too.
    vision.init_vision_db(cfg.db_path)
    cellular.init_cellular_db(cfg.db_path)
    pipelines.init_pipelines(cfg.db_path)
    ui_content.init_ui_content_db(cfg.db_path)
    # The radio-awareness tools (engine.py's RADIO_TOOLS) are always on, so their tables
    # must exist unconditionally too; the worker that fills them is a separate service.
    radio.init_radio_db(cfg.db_path)
    _seed_cameras(cfg)
    for u in cfg.users:
        db.upsert_user(cfg.db_path, u.telegram_chat_id, u.display_name, u.role)

    owner = next((u for u in cfg.users if u.role == "owner"), None)
    owner_row = db.get_user_by_chat_id(cfg.db_path, owner.telegram_chat_id) if owner else None
    llm = build_llm(cfg, owner_user_id=owner_row["id"] if owner_row else None)
    era = build_era_context(cfg)
    calendar = build_calendar_context(cfg)
    mail = build_mail_context(cfg)
    obsidian = build_obsidian_context(cfg)
    home_assistant = build_home_assistant_context(cfg)
    # The bridge is built here so the chat tools work from the web UI too ("I'm racing"),
    # but no worker is started: JarvisCore owns the single queue drainer. Claiming is
    # cross-process safe, so a synchronous job from here still can't collide with it.
    bridge = build_gpu_bridge(cfg)
    business = build_business_context(cfg, owner_row["id"] if owner_row else None, llm=llm, bridge=bridge)
    airbnb = build_airbnb_context(cfg)
    ticketmaster = build_ticketmaster_context(cfg)
    kroger = build_kroger_context(cfg)
    ccxt = build_ccxt_context(cfg)
    # Built before Personal so its LetterStreamTools/Kroger clients can be handed into
    # PersonalClient -- LetterStream for the credit dispute tracker's draft_dispute_letter/
    # track_dispute_letter, Kroger for sync_kroger_purchases -- see build_personal_context's
    # docstring.
    letterstream = build_letterstream_context(cfg)
    personal = build_personal_context(
        cfg, owner_row["id"] if owner_row else None, letterstream=letterstream, kroger=kroger)
    git_ops = build_git_ops_context(cfg)
    omada = build_omada_context(cfg)
    recipe = build_recipe_context(cfg)

    cellular_ctx = build_cellular_context(cfg)
    local_llm = build_local_llm_context(cfg)
    stt = Transcriber(model_size=cfg.stt_model_size)
    speaker = Speaker(voice_path=cfg.piper_voice_path, orpheus_url=cfg.orpheus_url,
                      orpheus_voice=cfg.orpheus_voice,
                      orpheus_timeout=cfg.orpheus_timeout_seconds)

    app = create_app(
        cfg, llm, era, calendar, stt=stt, mail=mail, obsidian=obsidian, home_assistant=home_assistant,
        business=business, personal=personal, bridge=bridge, speaker=speaker, static_dir="web/dist",
        airbnb=airbnb, ticketmaster=ticketmaster, kroger=kroger, ccxt=ccxt, letterstream=letterstream,
        git_ops=git_ops, omada=omada, recipe=recipe, cellular_ctx=cellular_ctx, local_llm=local_llm,
    )

    logger.info("Jarvis web UI starting on port %d", cfg.web_port)
    # Exits if the port dies while the process lives on (WinError 64), so the service restarts it.
    from .core import port_watchdog
    port_watchdog.start(cfg.web_port)
    uvicorn.run(app, host="0.0.0.0", port=cfg.web_port)


if __name__ == "__main__":
    main()
