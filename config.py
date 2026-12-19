# Copyright (C) @TheSmartBisnu
# Channel: https://t.me/itsSmartDev

from os import getenv
from time import time
from dotenv import load_dotenv

try:
    load_dotenv("config.env.local")
    load_dotenv("config.env")
except Exception:
    pass


def _parse_csv(raw: str) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def _parse_int_csv(raw: str) -> list[int]:
    result: list[int] = []
    for item in _parse_csv(raw):
        if item.lstrip("-").isdigit():
            result.append(int(item))
    return result


if not getenv("API_ID") or not getenv("API_ID").strip().isdigit():
    print("Error: API_ID must be set to a valid numeric Telegram API ID")
    exit(1)

if not getenv("API_HASH") or len(getenv("API_HASH").strip()) < 10:
    print("Error: API_HASH must be set to a valid Telegram API hash")
    exit(1)

if not getenv("BOT_TOKEN") or not getenv("BOT_TOKEN").count(":") == 1:
    print("Error: BOT_TOKEN must be in format '123456:abcdefghijklmnopqrstuvwxyz'")
    exit(1)

if (
    not getenv("SESSION_STRING")
    or getenv("SESSION_STRING") == "xxxxxxxxxxxxxxxxxxxxxxx"
    or getenv("SESSION_STRING") == "your_session_string_here"
):
    print("Error: SESSION_STRING must be set with a valid string")
    exit(1)


# PyroBlack (high-speed Pyrogram fork) setup
class PyroConf(object):
    API_ID = int(getenv("API_ID"))
    API_HASH = getenv("API_HASH").strip()
    BOT_TOKEN = getenv("BOT_TOKEN").strip()
    SESSION_STRING = getenv("SESSION_STRING").strip()
    BOT_START_TIME = time()

    # Optional additional upload bots & userbot accounts for /clonechat picker
    EXTRA_BOT_TOKENS = [
        tok for tok in _parse_csv(getenv("EXTRA_BOT_TOKENS", ""))
        if tok.count(":") == 1 and tok != BOT_TOKEN
    ]
    EXTRA_SESSION_STRINGS = [
        sess for sess in _parse_csv(getenv("EXTRA_SESSION_STRINGS", ""))
        if sess != SESSION_STRING
        and sess not in ("xxxxxxxxxxxxxxxxxxxxxxx", "your_session_string_here")
    ]

    BOT_TOKENS = [BOT_TOKEN, *EXTRA_BOT_TOKENS]
    SESSION_STRINGS = [SESSION_STRING, *EXTRA_SESSION_STRINGS]

    MAX_CONCURRENT_DOWNLOADS = int(getenv("MAX_CONCURRENT_DOWNLOADS", "1"))
    # PyroBlack persistent media-session pool concurrency (default 8; up to 16)
    MAX_CONCURRENT_TRANSMISSIONS = max(
        1, int(getenv("MAX_CONCURRENT_TRANSMISSIONS", "8"))
    )
    BATCH_SIZE = int(getenv("BATCH_SIZE", "1"))
    FLOOD_WAIT_DELAY = int(getenv("FLOOD_WAIT_DELAY", "10"))
    CLONE_DELAY = float(getenv("CLONE_DELAY", "2.0"))
    FORWARD_CHAT_ID = getenv("FORWARD_CHAT_ID", "").strip() or None
    OWNER_IDS = _parse_int_csv(getenv("OWNER_IDS", ""))
