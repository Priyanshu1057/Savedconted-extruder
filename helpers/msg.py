# Copyright (C) @TheSmartBisnu
# Channel: https://t.me/itsSmartDev

import re
from typing import Union

from pyrogram.utils import get_channel_id

try:
    from pyrogram.types import LinkPreviewOptions as _LinkPreviewOptions
except ImportError:
    _LinkPreviewOptions = None


def link_preview_kwargs(disabled: bool = True) -> dict:
    """Return PyroBlack / Kurigram (LinkPreviewOptions) or legacy Pyrogram (disable_web_page_preview) kwargs."""
    if _LinkPreviewOptions is not None:
        return {"link_preview_options": _LinkPreviewOptions(is_disabled=disabled)}
    return {"disable_web_page_preview": disabled}


STORY_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t(?:elegram)?\.(?:org|me|dog)/)([\w]+)/s/(\d+)/?$",
    re.IGNORECASE,
)

PRIVATE_CHAT_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t(?:elegram)?\.(?:org|me|dog))/c/(\d+)(?:/\d+)*/?$",
    re.IGNORECASE,
)

INVITE_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t(?:elegram)?\.(?:org|me|dog))/(?:\+|joinchat/)[\w-]+/?$",
    re.IGNORECASE,
)

PUBLIC_CHAT_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t(?:elegram)?\.(?:org|me|dog))/([A-Za-z][A-Za-z0-9_]{3,31})(?:/\d+)*/?$",
    re.IGNORECASE,
)


def is_story_link(link: str) -> bool:
    if not link:
        return False
    return STORY_LINK_RE.match(link.strip()) is not None


def get_raw_text(text, entities):
    return (text or ""), (entities or [])


def parse_chat_reference(raw: str) -> Union[int, str]:
    """Parse @username, -100id, t.me/c/<id>/..., t.me/<username>/..., or invite links."""
    if not raw or not raw.strip():
        raise ValueError("Please send a valid @username, -100 chat ID, or t.me link.")

    cleaned = raw.strip().split("?", 1)[0].strip()

    # Numeric chat ID (e.g., -10019847261 or 19847261)
    if cleaned.lstrip("-").isdigit():
        return int(cleaned)

    # @username
    if cleaned.startswith("@"):
        username = cleaned[1:].strip()
        if not re.match(r"^[A-Za-z][A-Za-z0-9_]{3,31}$", username):
            raise ValueError(f"Invalid Telegram username: {cleaned}")
        return username

    # Invite link (https://t.me/+... or https://t.me/joinchat/...)
    if INVITE_LINK_RE.match(cleaned):
        if not cleaned.startswith("http"):
            return f"https://{cleaned}"
        return cleaned

    # Private supergroup / channel / forum link (https://t.me/c/19847261/1)
    priv_match = PRIVATE_CHAT_LINK_RE.match(cleaned)
    if priv_match:
        return get_channel_id(int(priv_match.group(1)))

    # Public channel / group link (https://t.me/mychannel or https://t.me/mychannel/12)
    pub_match = PUBLIC_CHAT_LINK_RE.match(cleaned)
    if pub_match:
        username = pub_match.group(1)
        if username.lower() in ("c", "s", "m", "addstickers", "addemoji", "joinchat"):
            raise ValueError(f"Unsupported Telegram link format: {cleaned}")
        return username

    # Bare username without @
    if re.match(r"^[A-Za-z][A-Za-z0-9_]{3,31}$", cleaned):
        return cleaned

    raise ValueError(
        "Unrecognized chat reference. Send @username, -100id, or a t.me link."
    )


def getStoryChatMsgID(link: str):
    if not link:
        raise ValueError("Please send a valid Telegram story URL.")

    cleaned = link.split("?", 1)[0].strip()
    match = STORY_LINK_RE.match(cleaned)
    if not match:
        raise ValueError(
            "Invalid story URL. Expected format: https://t.me/<username>/s/<story_id>"
        )

    chat_username = match.group(1)
    try:
        story_id = int(match.group(2))
    except (ValueError, TypeError):
        raise ValueError("Invalid story URL. Story ID must be numeric.")

    return chat_username, story_id


def getChatMsgID(link: str):
    linkps = link.split("/")
    chat_id, message_thread_id, message_id = None, None, None

    try:
        if len(linkps) == 7 and linkps[3] == "c":
            chat_id = get_channel_id(int(linkps[4]))
            message_thread_id = int(linkps[5])
            message_id = int(linkps[6])
        elif len(linkps) == 6:
            if linkps[3] == "c":
                chat_id = get_channel_id(int(linkps[4]))
                message_id = int(linkps[5])
            else:
                chat_id = linkps[3]
                message_thread_id = int(linkps[4])
                message_id = int(linkps[5])
        elif len(linkps) == 5:
            chat_id = linkps[3]
            if chat_id == "m":
                raise ValueError("Invalid ClientType used to parse this message link")
            message_id = int(linkps[4])
    except (ValueError, TypeError):
        raise ValueError("Invalid post URL. Must end with a numeric ID.")

    if not chat_id or not message_id:
        raise ValueError("Please send a valid Telegram post URL.")

    return chat_id, message_id


def get_file_name(message_id: int, chat_message) -> str:
    if chat_message.document:
        return chat_message.document.file_name or f"{message_id}"
    elif chat_message.video:
        return chat_message.video.file_name or f"{message_id}.mp4"
    elif chat_message.audio:
        return chat_message.audio.file_name or f"{message_id}.mp3"
    elif chat_message.voice:
        return f"{message_id}.ogg"
    elif chat_message.video_note:
        return f"{message_id}.mp4"
    elif chat_message.animation:
        return chat_message.animation.file_name or f"{message_id}.gif"
    elif chat_message.sticker:
        if chat_message.sticker.is_animated:
            return f"{message_id}.tgs"
        elif chat_message.sticker.is_video:
            return f"{message_id}.webm"
        else:
            return f"{message_id}.webp"
    elif chat_message.photo:
        return f"{message_id}.jpg"
    else:
        return f"{message_id}"


def get_story_file_name(story_id: int, story, chat_username: str = None) -> str:
    prefix = f"{chat_username}_" if chat_username else ""
    if getattr(story, "video", None):
        return f"{prefix}story_{story_id}.mp4"
    if getattr(story, "photo", None):
        return f"{prefix}story_{story_id}.jpg"
    return f"{prefix}story_{story_id}"
