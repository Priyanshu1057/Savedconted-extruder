# Full /clonechat workflow:
# Step 1: Select Upload Bot & Userbot Account
# Step 2: Send Source Chat Link / ID -> Auto-detect Forum Topics
# Step 3: Interactive Topic Selection ([OK] toggles, Select All, Done ->)
# Step 4: Target Group Admin Check -> Clone Name, Bio, DP, Topics & All Files into Exact Topics

from __future__ import annotations

import asyncio
from bisect import bisect_left
from collections import deque
import inspect
import math
import os
import random
import re
from dataclasses import dataclass, field
from time import time
from typing import Callable, Optional

from pyrogram import Client, filters, raw
from pyrogram.enums import ChatType
from pyrogram.errors import BadRequest, ChatNotModified, FloodWait, MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaAudio,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)

try:
    from pyrogram.types import InputPollOption as _InputPollOption
except ImportError:
    _InputPollOption = None

try:
    from pyrogram.types import PollOption as _PollOption
except ImportError:
    _PollOption = None

from config import PyroConf
from helpers.clients import ClientPool
from helpers.files import (
    cleanup_download,
    get_download_path,
    get_readable_file_size,
    get_readable_time,
)
from helpers.forward import TargetPermissionReport, check_clone_target_permissions
from helpers.msg import (
    get_file_name,
    get_raw_text,
    link_preview_kwargs,
    parse_chat_reference,
)
from helpers.utils import get_media_info, get_video_thumbnail
from logger import LOGGER

TOPICS_PER_PAGE = 14


@dataclass
class TopicInfo:
    topic_id: int
    title: str
    icon_color: Optional[int] = None
    icon_emoji_id: Optional[int] = None
    is_closed: bool = False
    is_general: bool = False


@dataclass
class TopicProgress:
    topic_id: int
    title: str
    status: str = "waiting"  # waiting | running | done | empty | failed
    uploaded_count: int = 0
    already_present_count: int = 0
    reordered_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    total_items: int = 0


@dataclass
class FailedFileEntry:
    """Record of a file/message that failed to update in the target, with direct source link."""
    topic_title: str
    msg_id: int
    file_name: str
    source_link: str
    reason: str = ""


@dataclass
class TransferStatus:
    """Live telemetry for the detailed downloading/uploading progress screen."""
    stage: str = "initializing"  # initializing | metadata | creating_topics | scanning | analyzing | reordering | downloading | uploading | sending_text | album_downloading | album_uploading | finishing
    topic_title: str = ""
    msg_id: int = 0
    item_index: int = 0
    item_total: int = 0
    media_type: str = ""
    file_name: str = ""
    current_bytes: int = 0
    total_bytes: int = 0
    speed_bps: float = 0.0
    eta_seconds: int = 0
    album_pos: int = 0
    album_total: int = 0
    stage_started_at: float = 0.0
    total_downloaded_bytes: int = 0
    total_uploaded_bytes: int = 0
    detail_note: str = ""
    failed_files: list[FailedFileEntry] = field(default_factory=list)


@dataclass
class CloneSession:
    user_id: int
    chat_id: int
    state: str = "SELECT_BOT"  # SELECT_BOT | SELECT_USER | AWAITING_SOURCE | SELECT_TOPICS | AWAITING_TARGET | READY_CONFIRM | RUNNING
    upload_bot_idx: Optional[int] = None
    userbot_idx: Optional[int] = None
    bot_picker_msg_id: Optional[int] = None
    user_picker_msg_id: Optional[int] = None
    wizard_msg_id: Optional[int] = None

    source_chat_id: Optional[int] = None
    source_username: str = ""
    source_title: str = ""
    source_description: str = ""
    source_is_forum: bool = False
    source_has_photo: bool = False
    source_photo_file_id: Optional[str] = None
    source_topics: list[TopicInfo] = field(default_factory=list)
    selected_topic_ids: set[int] = field(default_factory=set)
    topic_page: int = 0

    target_chat_id: Optional[int] = None
    target_title: str = ""
    target_is_forum: bool = False
    target_report: Optional[TargetPermissionReport] = None

    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    running_task: Optional[asyncio.Task] = None


# Active /clonechat wizard sessions indexed by Telegram user_id
CLONE_SESSIONS: dict[int, CloneSession] = {}


def is_authorized_user(user_id: int) -> bool:
    if not PyroConf.OWNER_IDS:
        return True
    return user_id in PyroConf.OWNER_IDS


def has_pending_clone_input(user_id: int) -> bool:
    session = CLONE_SESSIONS.get(user_id)
    if not session:
        return False
    return session.state in ("AWAITING_SOURCE", "AWAITING_TARGET")


BOT_MAX_UPLOAD_BYTES = 2000 * 1024 * 1024  # 2,000 MiB Telegram MTProto bot upload cap
PREMIUM_MAX_UPLOAD_BYTES = 4000 * 1024 * 1024  # 4,000 MiB Telegram Premium userbot cap
BOT_MAX_CAPTION_LEN = 1024
BOT_MAX_TEXT_LEN = 4096
MAX_MEDIA_GROUP_ITEMS = 10
MAX_FLOODWAIT_RETRIES = 6
FILE_REFERENCE_REFRESH_SECONDS = 45 * 60  # Proactively refresh message file_references before Telegram's ~1-2h expiry
MAX_FILE_REFERENCE_RETRIES = 3


def is_service_or_empty_message(msg) -> bool:
    """Return True if a message is a service/system notice or contains no clonable payload."""
    if msg is None:
        return True
    if getattr(msg, "empty", False):
        return True
    if getattr(msg, "service", None):
        return True
    cls_name = type(msg).__name__
    if cls_name in ("MessageService", "MessageEmpty"):
        return True
    if getattr(msg, "action", None) is not None and not getattr(msg, "text", None):
        return True

    has_media = any(
        getattr(msg, attr, None)
        for attr in (
            "photo",
            "video",
            "audio",
            "document",
            "voice",
            "video_note",
            "animation",
            "sticker",
            "poll",
            "location",
            "venue",
            "contact",
            "dice",
            "media",
        )
    )
    has_text = bool(
        getattr(msg, "text", None)
        or getattr(msg, "caption", None)
        or getattr(msg, "message", None)
    )
    return not (has_media or has_text)


def _resolve_message_topic_id(msg) -> int:
    """Resolve the forum topic ID for a high-level Kurigram/Pyrogram or raw MTProto message."""
    tid = getattr(msg, "message_thread_id", None)
    if isinstance(tid, int) and tid > 0:
        return tid

    topic_obj = getattr(msg, "topic", None)
    topic_obj_id = getattr(topic_obj, "id", None)
    if isinstance(topic_obj_id, int) and topic_obj_id > 0:
        return topic_obj_id

    reply_top = getattr(msg, "reply_to_top_message_id", None)
    if isinstance(reply_top, int) and reply_top > 0:
        return reply_top

    reply_to = getattr(msg, "reply_to", None)
    if reply_to is not None:
        raw_top = getattr(reply_to, "reply_to_top_id", None)
        if isinstance(raw_top, int) and raw_top > 0:
            return raw_top
        if bool(getattr(reply_to, "forum_topic", False)):
            raw_reply_id = getattr(reply_to, "reply_to_msg_id", None)
            if isinstance(raw_reply_id, int) and raw_reply_id > 0:
                return raw_reply_id

    if bool(getattr(msg, "is_topic_message", False)):
        reply_msg_id = getattr(msg, "reply_to_message_id", None)
        if isinstance(reply_msg_id, int) and reply_msg_id > 0:
            return reply_msg_id

    return 1


def _split_text_chunks(text: str, max_len: int) -> list[str]:
    """Split text into chunks <= max_len, preferring newline/space boundaries."""
    if not text:
        return []
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    remaining = text
    while len(remaining) > max_len:
        cut = remaining.rfind("\n", 0, max_len + 1)
        if cut < max_len // 2:
            cut = remaining.rfind(" ", 0, max_len + 1)
        if cut <= 0:
            cut = max_len
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks


def _partition_media_group_batches(group_msgs: list[Message]) -> list[list[Message]]:
    """Split an album into Telegram-valid batches of compatible media types (<=10 per batch)."""
    batches: list[list[Message]] = []
    current_kind: Optional[str] = None
    current_batch: list[Message] = []

    def _kind(m: Message) -> str:
        if getattr(m, "photo", None) or getattr(m, "video", None):
            return "visual"
        if getattr(m, "audio", None):
            return "audio"
        if getattr(m, "document", None):
            return "document"
        return "other"

    for m in group_msgs:
        k = _kind(m)
        if k == "other":
            if current_batch:
                batches.append(current_batch)
                current_batch = []
                current_kind = None
            batches.append([m])
            continue

        if current_batch and (k != current_kind or len(current_batch) >= MAX_MEDIA_GROUP_ITEMS):
            batches.append(current_batch)
            current_batch = []
        current_kind = k
        current_batch.append(m)

    if current_batch:
        batches.append(current_batch)
    return batches


async def _call_with_floodwait(
    coro_factory: Callable,
    max_retries: int = MAX_FLOODWAIT_RETRIES,
    cancel_event: Optional[asyncio.Event] = None,
):
    """Execute an async Telegram API call with bounded FloodWait retries."""
    for attempt in range(max_retries):
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError()
        try:
            return await coro_factory()
        except FloodWait as e:
            wait_s = int(getattr(e, "value", 0) or 0)
            if attempt >= max_retries - 1:
                raise
            await asyncio.sleep(max(1, wait_s + 1))
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError()
    return await coro_factory()


def calculate_clone_percent(
    meta_done: bool,
    topics_created: int,
    total_topics: int,
    topic_progress: list[TopicProgress],
) -> int:
    """Compute smooth 0-100% progress across Meta (10%), Topics (10%), and Files (80%)."""
    score = 0.0
    if meta_done:
        score += 10.0

    if total_topics > 0:
        score += 10.0 * min(1.0, topics_created / total_topics)
    else:
        score += 10.0

    if topic_progress:
        per_topic_weight = 80.0 / len(topic_progress)
        for tp in topic_progress:
            if tp.status in ("done", "empty", "failed"):
                score += per_topic_weight
            elif tp.status == "running" and tp.total_items > 0:
                done_items = (
                    tp.uploaded_count
                    + tp.reordered_count
                    + tp.already_present_count
                    + tp.skipped_count
                    + tp.failed_count
                )
                score += per_topic_weight * min(1.0, done_items / tp.total_items)
    return min(100, max(0, int(round(score))))


def render_progress_bar(percent: float, width: int = 16) -> str:
    """Render a compact visual progress bar clamped to [0, 100]."""
    clamped = max(0.0, min(100.0, float(percent)))
    filled = int(round((clamped / 100.0) * width))
    return f"[{'█' * filled}{'░' * (width - filled)}]"


def _detect_media_label(msg) -> str:
    """Return human-readable Telegram payload type for the live transfer screen."""
    for attr, label in (
        ("video", "Video"),
        ("document", "Document"),
        ("photo", "Photo"),
        ("audio", "Audio"),
        ("voice", "Voice"),
        ("video_note", "Video Note"),
        ("animation", "Animation"),
        ("sticker", "Sticker"),
        ("poll", "Poll"),
        ("venue", "Venue"),
        ("location", "Location"),
        ("contact", "Contact"),
        ("dice", "Dice"),
    ):
        if getattr(msg, attr, None):
            return label
    return "Text"


def _extract_message_display_name(msg) -> str:
    """Return a clean human-readable filename/label for a source message."""
    for attr in ("video", "document", "audio", "animation", "voice"):
        media_obj = getattr(msg, attr, None)
        fname = getattr(media_obj, "file_name", None) if media_obj else None
        if fname:
            return str(fname).replace("`", "'").strip()
    mid = int(getattr(msg, "id", 0) or 0)
    label = _detect_media_label(msg)
    return f"{label} #{mid}" if mid > 0 else label


def _sanitize_failed_reason(reason: object, max_len: int = 64) -> str:
    """Collapse an exception or reason string to a single clean Markdown-safe line."""
    text = re.sub(r"\s+", " ", str(reason or "")).replace("`", "'").strip()
    if len(text) > max_len:
        return text[: max_len - 3].rstrip() + "..."
    return text


def _build_source_message_link(
    source_chat_id: Optional[int],
    msg_id: int,
    source_username: Optional[str] = None,
    topic_id: Optional[int] = None,
    source_is_forum: bool = False,
    msg: Optional[object] = None,
) -> str:
    """Build a direct Telegram link to the source message (including forum topic path when applicable)."""
    if not isinstance(msg_id, int) or msg_id <= 0:
        return ""

    uname = (source_username or "").strip().lstrip("@")
    if not uname and msg is not None:
        chat_obj = getattr(msg, "chat", None)
        uname = (getattr(chat_obj, "username", None) or "").strip().lstrip("@")

    if uname:
        if source_is_forum and topic_id and topic_id > 1:
            return f"https://t.me/{uname}/{topic_id}/{msg_id}"
        return f"https://t.me/{uname}/{msg_id}"

    cid = source_chat_id
    if cid is None and msg is not None:
        chat_obj = getattr(msg, "chat", None)
        cid = getattr(chat_obj, "id", None)

    if isinstance(cid, int) and cid != 0:
        cid_str = str(cid)
        if cid_str.startswith("-100") and len(cid_str) > 4:
            internal_id = cid_str[4:]
        elif cid < 0:
            internal_id = str(abs(cid))
        else:
            internal_id = cid_str
        if source_is_forum and topic_id and topic_id > 1:
            return f"https://t.me/c/{internal_id}/{topic_id}/{msg_id}"
        return f"https://t.me/c/{internal_id}/{msg_id}"

    existing_link = getattr(msg, "link", None) if msg is not None else None
    return str(existing_link).strip() if existing_link else ""


def _record_failed_file(
    transfer: TransferStatus,
    topic_title: str,
    msg: object,
    source_chat_id: Optional[int],
    source_username: Optional[str] = None,
    topic_id: Optional[int] = None,
    source_is_forum: bool = False,
    reason: object = "",
) -> FailedFileEntry:
    """Append a failed file record with its direct Telegram source link (deduplicated by msg_id)."""
    mid = int(getattr(msg, "id", 0) or 0)
    entry = FailedFileEntry(
        topic_title=str(topic_title or "General").replace("`", "'"),
        msg_id=mid,
        file_name=_extract_message_display_name(msg),
        source_link=_build_source_message_link(
            source_chat_id,
            mid,
            source_username=source_username,
            topic_id=topic_id,
            source_is_forum=source_is_forum,
            msg=msg,
        ),
        reason=_sanitize_failed_reason(reason),
    )
    if mid > 0 and any(f.msg_id == mid and f.topic_title == entry.topic_title for f in transfer.failed_files):
        return entry
    transfer.failed_files.append(entry)
    return entry


def _format_failed_file_line(entry: FailedFileEntry) -> str:
    """Format one failed file bullet showing topic, filename, direct source link, and short reason."""
    fname = entry.file_name
    if len(fname) > 40:
        fname = fname[:37] + "..."
    link_part = f" — {entry.source_link}" if entry.source_link else f" (Msg `#{entry.msg_id}`)"
    reason_part = f" (`{entry.reason}`)" if entry.reason else ""
    return f"• `# {entry.topic_title}` · `{fname}`{link_part}{reason_part}"


def _stage_heading(stage: str) -> str:
    mapping = {
        "initializing": "🚀 Starting Clone Engine",
        "metadata": "⚙️ Syncing Group Name, Bio & DP",
        "creating_topics": "🗂️ Creating Forum Topics",
        "scanning": "🔍 Scanning Topic Messages",
        "analyzing": "🔎 Analyzing Target Topic for Missing Files",
        "reordering": "🔀 Reordering Existing File (No Re-upload)",
        "downloading": "⬇️ Downloading from Source",
        "album_downloading": "⬇️ Downloading Media Album",
        "uploading": "⬆️ Uploading to Target",
        "album_uploading": "⬆️ Uploading Media Album",
        "sending_text": "⬆️ Uploading Message to Target",
        "finishing": "✅ Finalizing Clone",
    }
    return mapping.get(stage, "🔄 Cloning in Progress")


def _make_transfer_progress_cb(
    transfer: Optional[TransferStatus],
    stage: str,
    on_progress: Optional[Callable[[bool], None]],
    cancel_event: Optional[asyncio.Event] = None,
    stop_client: Optional[Client] = None,
):
    """Build a Pyrogram/Kurigram progress callback that updates TransferStatus live."""
    if transfer is None:
        return None

    started_at = time()
    transfer.stage = stage
    transfer.stage_started_at = started_at
    transfer.current_bytes = 0
    transfer.speed_bps = 0.0
    transfer.eta_seconds = 0
    if on_progress is not None:
        on_progress(True)

    last_sample_ts = started_at

    def _cb(current: int, total: int):
        nonlocal last_sample_ts
        if cancel_event is not None and cancel_event.is_set():
            if stop_client is not None and hasattr(stop_client, "stop_transmission"):
                try:
                    stop_client.stop_transmission()
                except Exception:
                    pass
            raise asyncio.CancelledError()

        now = time()
        elapsed = max(now - started_at, 0.1)
        cur_val = max(0, int(current or 0))
        tot_val = max(0, int(total or 0))
        transfer.current_bytes = cur_val
        if tot_val > 0:
            transfer.total_bytes = tot_val

        speed = cur_val / elapsed
        transfer.speed_bps = speed
        effective_total = transfer.total_bytes
        if speed > 0 and effective_total > cur_val:
            transfer.eta_seconds = int((effective_total - cur_val) / speed)
        else:
            transfer.eta_seconds = 0

        if on_progress is not None and (now - last_sample_ts >= 2.0 or (effective_total > 0 and cur_val >= effective_total)):
            last_sample_ts = now
            on_progress(False)

    return _cb


def format_clone_progress_text(
    target_title: str,
    percent: int,
    meta_status: str,
    topic_progress: list[TopicProgress],
    transfer: Optional[TransferStatus] = None,
    elapsed_seconds: Optional[float] = None,
    source_title: Optional[str] = None,
) -> str:
    overall_bar = render_progress_bar(percent, width=16)
    elapsed_part = (
        f" · Elapsed: `{get_readable_time(int(elapsed_seconds))}`"
        if elapsed_seconds is not None
        else ""
    )
    lines = [
        f"**Cloning to {target_title}**",
        f"Progress: `{overall_bar} {percent}%`{elapsed_part}",
    ]
    if source_title:
        lines.append(f"Source: `{source_title}`")
    lines.append(f"Metadata: {meta_status}")

    # Detailed Live Downloading / Uploading Panel
    if transfer is not None:
        lines.append("━━━━━━━━━━━━━━━━━━━")
        lines.append(f"**{_stage_heading(transfer.stage)}**")

        if transfer.topic_title:
            item_part = (
                f" · Item `{transfer.item_index}/{transfer.item_total}`"
                if transfer.item_total > 0
                else ""
            )
            msg_part = f" · Msg `#{transfer.msg_id}`" if transfer.msg_id > 0 else ""
            lines.append(f"• **Topic:** `# {transfer.topic_title}`{item_part}{msg_part}")

        if transfer.file_name or transfer.media_type:
            fname = transfer.file_name or "Message"
            if len(fname) > 48:
                fname = fname[:45] + "..."
            mtype = f" ({transfer.media_type})" if transfer.media_type else ""
            album_part = (
                f" · Album `{transfer.album_pos}/{transfer.album_total}`"
                if transfer.album_total > 1 and transfer.album_pos > 0
                else ""
            )
            lines.append(f"• **File:** `{fname}`{mtype}{album_part}")

        if transfer.stage in ("downloading", "uploading", "album_downloading", "album_uploading"):
            if transfer.total_bytes > 0:
                file_pct = min(100.0, (transfer.current_bytes / transfer.total_bytes) * 100.0)
                file_bar = render_progress_bar(file_pct, width=16)
                lines.append(f"• **Transfer:** `{file_bar} {file_pct:.1f}%`")
                lines.append(
                    f"• **Size:** `{get_readable_file_size(transfer.current_bytes)}` / "
                    f"`{get_readable_file_size(transfer.total_bytes)}`"
                )
                speed_str = f"{get_readable_file_size(transfer.speed_bps)}/s" if transfer.speed_bps > 0 else "Calculating..."
                eta_str = get_readable_time(transfer.eta_seconds) if transfer.speed_bps > 0 else "--"
                lines.append(f"• **Speed:** `{speed_str}` · **ETA:** `{eta_str}`")
            elif transfer.current_bytes > 0:
                lines.append(
                    f"• **Transferred:** `{get_readable_file_size(transfer.current_bytes)}`"
                )

        if transfer.detail_note:
            lines.append(f"• **Status:** {transfer.detail_note}")

        total_up = sum(tp.uploaded_count for tp in topic_progress)
        total_present = sum(tp.already_present_count for tp in topic_progress)
        total_reordered = sum(tp.reordered_count for tp in topic_progress)
        total_skip = sum(tp.skipped_count for tp in topic_progress)
        total_fail = sum(tp.failed_count for tp in topic_progress)
        totals_parts = [f"`{total_up}` uploaded"]
        if total_present > 0:
            totals_parts.append(f"`{total_present}` already present")
        if total_reordered > 0:
            totals_parts.append(f"`{total_reordered}` reordered")
        totals_parts.append(f"`{total_skip}` skipped")
        totals_parts.append(f"`{total_fail}` failed")
        lines.append(f"• **Totals:** {' · '.join(totals_parts)}")
        if transfer.total_downloaded_bytes > 0 or transfer.total_uploaded_bytes > 0:
            lines.append(
                f"• **Data:** ↓ `{get_readable_file_size(transfer.total_downloaded_bytes)}` · "
                f"↑ `{get_readable_file_size(transfer.total_uploaded_bytes)}`"
            )
        lines.append("━━━━━━━━━━━━━━━━━━━")
    else:
        lines.append("")

    # Topic Queue Breakdown (bounded to stay safely below Telegram's 4096-char limit)
    max_topics_shown = 18
    for idx, tp in enumerate(topic_progress):
        if idx >= max_topics_shown:
            remaining = len(topic_progress) - max_topics_shown
            lines.append(f"• _...and {remaining} more topic(s)_")
            break
        if tp.status == "waiting":
            lines.append(f"• **# {tp.title}** — Waiting...")
        elif tp.status == "running":
            total_part = f"/{tp.total_items}" if tp.total_items else ""
            if tp.already_present_count > 0 or tp.reordered_count > 0:
                seg = [f"`{tp.uploaded_count}` uploaded"]
                if tp.already_present_count > 0:
                    seg.append(f"`{tp.already_present_count}` already present")
                if tp.reordered_count > 0:
                    seg.append(f"`{tp.reordered_count}` reordered")
                lines.append(
                    f"• **# {tp.title}** — {' · '.join(seg)} (of `{tp.total_items}`)..."
                )
            else:
                lines.append(
                    f"• **# {tp.title}** — `{tp.uploaded_count}{total_part}` uploaded..."
                )
        elif tp.status == "empty":
            lines.append(f"• **# {tp.title}** — Cloned · Empty (kept clean) **[DONE]**")
        elif tp.status == "done":
            if tp.uploaded_count == 0 and tp.reordered_count == 0 and tp.already_present_count > 0:
                lines.append(
                    f"• **# {tp.title}** — Already synced (`{tp.already_present_count}` present) **[DONE]**"
                )
            elif tp.already_present_count > 0 or tp.reordered_count > 0:
                noun = "file" if tp.uploaded_count == 1 else "files"
                seg = [f"`{tp.uploaded_count}` {noun} uploaded"]
                if tp.already_present_count > 0:
                    seg.append(f"`{tp.already_present_count}` already present")
                if tp.reordered_count > 0:
                    seg.append(f"`{tp.reordered_count}` reordered")
                lines.append(
                    f"• **# {tp.title}** — {' · '.join(seg)} **[DONE]**"
                )
            else:
                noun = "file" if tp.uploaded_count == 1 else "files"
                lines.append(
                    f"• **# {tp.title}** — `{tp.uploaded_count}` {noun} uploaded **[DONE]**"
                )
        else:
            lines.append(
                f"• **# {tp.title}** — `{tp.uploaded_count}` uploaded, `{tp.failed_count}` failed **[DONE]**"
            )

    # Live Failed Files Section (with direct source links during active run)
    if transfer is not None and transfer.failed_files:
        max_live_failed = 8
        total_failed_entries = len(transfer.failed_files)
        shown_failed = transfer.failed_files[-max_live_failed:]
        lines.append("━━━━━━━━━━━━━━━━━━━")
        lines.append(f"**❌ Failed Files ({total_failed_entries})**")
        if total_failed_entries > max_live_failed:
            lines.append(f"• _...showing latest {max_live_failed} of {total_failed_entries} failed file(s)_")
        for entry in shown_failed:
            lines.append(_format_failed_file_line(entry))

    text = "\n".join(lines)
    if len(text) > BOT_MAX_TEXT_LEN - 32:
        text = text[: BOT_MAX_TEXT_LEN - 40] + "\n..."
    return text


def format_completion_summary(
    source_title: str,
    target_title: str,
    cloned_meta_items: list[str],
    topic_progress: list[TopicProgress],
    elapsed_seconds: float,
    cancelled: bool = False,
    total_downloaded_bytes: int = 0,
    total_uploaded_bytes: int = 0,
    failed_files: Optional[list[FailedFileEntry]] = None,
) -> str:
    total_uploaded = sum(tp.uploaded_count for tp in topic_progress)
    total_present = sum(tp.already_present_count for tp in topic_progress)
    total_reordered = sum(tp.reordered_count for tp in topic_progress)
    total_skipped = sum(tp.skipped_count for tp in topic_progress)
    total_failed = sum(tp.failed_count for tp in topic_progress)
    topic_count = len(topic_progress)

    meta_summary = ", ".join(cloned_meta_items) if cloned_meta_items else "Metadata"
    header = "⚠️ **Clone Cancelled**" if cancelled else "✅ **Batch Completed!**"

    lines = [
        header,
        f"Cloned {meta_summary} & **{topic_count} Topic(s)**"
        if topic_count > 1 or (topic_count == 1 and topic_progress[0].topic_id != 0)
        else f"Cloned {meta_summary}",
        "Every file uploaded to exact topic!" if not cancelled else "Stopped cleanly by user request.",
        "━━━━━━━━━━━━━━━━━━━",
        f"• **Source:** `{source_title}`",
        f"• **Target:** `{target_title}`",
        f"• **Uploaded:** `{total_uploaded}` item(s)",
    ]
    if total_present > 0:
        lines.append(f"• **Already Present:** `{total_present}` item(s) (duplicates skipped)")
    if total_reordered > 0:
        lines.append(f"• **Reordered In-Target:** `{total_reordered}` item(s) (forwarded without sender name · 0 re-upload)")
    lines.extend([
        f"• **Skipped:** `{total_skipped}` (empty/service)",
        f"• **Failed:** `{total_failed}` error(s)",
        f"• **Time:** `{get_readable_time(int(elapsed_seconds))}`",
    ])
    if total_downloaded_bytes > 0 or total_uploaded_bytes > 0:
        lines.append(
            f"• **Data:** ↓ `{get_readable_file_size(total_downloaded_bytes)}` · "
            f"↑ `{get_readable_file_size(total_uploaded_bytes)}`"
        )
    lines.append("")

    for idx, tp in enumerate(topic_progress):
        if idx >= 25:
            lines.append(f"• _...and {len(topic_progress) - 25} more topic(s)_")
            break
        if tp.status == "empty":
            lines.append(f"• **# {tp.title}** — Empty (kept clean)")
        elif tp.uploaded_count == 0 and tp.reordered_count == 0 and tp.already_present_count > 0:
            lines.append(
                f"• **# {tp.title}** — Already synced (`{tp.already_present_count}` present)"
            )
        elif tp.already_present_count > 0 or tp.reordered_count > 0:
            noun = "item" if tp.uploaded_count == 1 else "items"
            seg = [f"`{tp.uploaded_count}` {noun} uploaded"]
            if tp.already_present_count > 0:
                seg.append(f"`{tp.already_present_count}` already present")
            if tp.reordered_count > 0:
                seg.append(f"`{tp.reordered_count}` reordered")
            lines.append(f"• **# {tp.title}** — {', '.join(seg)}")
        else:
            noun = "item" if tp.uploaded_count == 1 else "items"
            lines.append(f"• **# {tp.title}** — `{tp.uploaded_count}` {noun} uploaded")

    if failed_files:
        max_summary_failed = 15
        lines.append("")
        lines.append(f"**❌ Failed Files ({len(failed_files)})**")
        for entry in failed_files[:max_summary_failed]:
            lines.append(_format_failed_file_line(entry))
        if len(failed_files) > max_summary_failed:
            lines.append(
                f"• _...and {len(failed_files) - max_summary_failed} more failed file(s) sent below_"
            )

    text = "\n".join(lines)
    if len(text) > BOT_MAX_TEXT_LEN - 32:
        text = text[: BOT_MAX_TEXT_LEN - 40] + "\n..."
    return text


def build_topic_keyboard_rows(
    topics: list[TopicInfo],
    selected_ids: set[int],
    page: int = 0,
) -> list[list[tuple[str, str]]]:
    """Pure button-spec builder returning rows of (label, callback_data) tuples."""
    total_pages = max(1, math.ceil(len(topics) / TOPICS_PER_PAGE))
    safe_page = max(0, min(page, total_pages - 1))
    start = safe_page * TOPICS_PER_PAGE
    page_topics = topics[start : start + TOPICS_PER_PAGE]

    rows: list[list[tuple[str, str]]] = []
    current_row: list[tuple[str, str]] = []
    for topic in page_topics:
        prefix = "[OK] " if topic.topic_id in selected_ids else ""
        title_trim = topic.title[:26] + ("…" if len(topic.title) > 26 else "")
        current_row.append((f"{prefix}{title_trim}", f"clone:topic:{topic.topic_id}"))
        if len(current_row) == 2:
            rows.append(current_row)
            current_row = []
    if current_row:
        rows.append(current_row)

    if total_pages > 1:
        nav_row: list[tuple[str, str]] = []
        if safe_page > 0:
            nav_row.append(("◀ Prev", f"clone:tpage:{safe_page - 1}"))
        nav_row.append((f"{safe_page + 1}/{total_pages}", "clone:noop"))
        if safe_page < total_pages - 1:
            nav_row.append(("Next ▶", f"clone:tpage:{safe_page + 1}"))
        rows.append(nav_row)

    all_selected = bool(topics) and len(selected_ids) == len(topics)
    select_all_label = "Deselect All" if all_selected else "Select All"
    rows.append([
        (select_all_label, "clone:tall"),
        ("Done ->", "clone:tdone"),
    ])
    rows.append([("Cancel", "clone:cancel")])
    return rows


def _to_markup(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(label, callback_data=cb) for label, cb in row] for row in rows]
    )


def _build_bot_picker_markup(pool: ClientPool, selected_idx: Optional[int]) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    for entry in pool.upload_bots:
        suffix = " [Selected]" if selected_idx == entry.index else ""
        rows.append([(f"{entry.label}{suffix}", f"clone:bot:{entry.index}")])
    rows.append([("Cancel", "clone:cancel")])
    return _to_markup(rows)


def _build_user_picker_markup(pool: ClientPool, selected_idx: Optional[int]) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    for entry in pool.userbots:
        suffix = " [Selected]" if selected_idx == entry.index else ""
        rows.append([(f"{entry.label}{suffix}", f"clone:user:{entry.index}")])
    rows.append([("Cancel", "clone:cancel")])
    return _to_markup(rows)


async def _safe_edit(message: Message, text: str, reply_markup: Optional[InlineKeyboardMarkup] = None) -> None:
    try:
        try:
            await message.edit_text(text, reply_markup=reply_markup, **link_preview_kwargs(True))
        except TypeError:
            await message.edit_text(text, reply_markup=reply_markup)
    except MessageNotModified:
        pass
    except FloodWait as e:
        wait_s = int(getattr(e, "value", 0) or 0)
        if wait_s > 0:
            await asyncio.sleep(min(wait_s + 1, 10))
    except Exception as e:
        LOGGER(__name__).debug(f"Ignored progress edit error: {e}")


async def _resolve_chat_with_peer_warmup(client: Client, chat_ref):
    """Resolve chat_ref, fixing legacy peer types and warming session peer cache on miss."""
    try:
        return await client.get_chat(chat_ref)
    except Exception as first_err:
        if "invalid peer type" in str(first_err).lower():
            try:
                from helpers.clients import (
                    install_pyroblack_peer_compat,
                    migrate_legacy_session_peer_types,
                    migrate_sqlite_connection_peer_types,
                )

                install_pyroblack_peer_compat()
                storage = getattr(client, "storage", None)
                conn = getattr(storage, "conn", None)
                if conn is not None:
                    migrate_sqlite_connection_peer_types(conn)
                else:
                    migrate_legacy_session_peer_types()
                return await client.get_chat(chat_ref)
            except Exception:
                pass
        # Fresh SESSION_STRING sessions start with an empty peer table until dialogs are scanned
        if hasattr(client, "get_dialogs"):
            try:
                async for _ in client.get_dialogs(limit=250):
                    pass
                return await client.get_chat(chat_ref)
            except Exception:
                pass
        raise first_err


async def _fetch_forum_topics(client: Client, chat_id: int) -> list[TopicInfo]:
    """Fetch all forum topics using Kurigram high-level API with raw MTProto fallback."""
    topics: dict[int, TopicInfo] = {}
    high_level_complete = False

    # 1. Try Kurigram/Pyrogram high-level client.get_forum_topics first
    if hasattr(client, "get_forum_topics"):
        try:
            async for ft in client.get_forum_topics(chat_id):
                tid = getattr(ft, "id", None) or getattr(ft, "message_thread_id", None)
                title = (
                    getattr(ft, "title", None)
                    or getattr(ft, "name", None)
                    or (f"Topic {tid}" if tid is not None else None)
                )
                if tid is not None and title is not None:
                    topics[int(tid)] = TopicInfo(
                        topic_id=int(tid),
                        title=str(title),
                        icon_color=getattr(ft, "icon_color", None),
                        icon_emoji_id=(
                            getattr(ft, "icon_custom_emoji_id", None)
                            or getattr(ft, "icon_emoji_id", None)
                        ),
                        is_closed=bool(getattr(ft, "is_closed", False)),
                        is_general=(int(tid) == 1),
                    )
            high_level_complete = bool(topics)
        except Exception as e:
            LOGGER(__name__).warning(f"High-level get_forum_topics fallback triggered: {e}")

    # 2. Fallback / merge with raw MTProto GetForumTopics if high-level failed or returned empty
    if not high_level_complete:
        msg_fn = getattr(getattr(raw.functions, "messages", None), "GetForumTopics", None)
        ch_fn = getattr(getattr(raw.functions, "channels", None), "GetForumTopics", None)
        raw_fn = msg_fn or ch_fn
        peer_arg = "peer" if msg_fn is not None else "channel"

        if raw_fn is not None:
            try:
                peer = await client.resolve_peer(chat_id)
                offset_date = 0
                offset_id = 0
                offset_topic = 0
                seen_cursors: set[tuple[int, int, int]] = set()
                total_count = 0

                for _ in range(100):  # up to 10,000 topics safety cap
                    req_kwargs = {
                        peer_arg: peer,
                        "offset_date": offset_date,
                        "offset_id": offset_id,
                        "offset_topic": offset_topic,
                        "limit": 100,
                    }
                    res = await _call_with_floodwait(lambda kw=req_kwargs: client.invoke(raw_fn(**kw)))

                    raw_topics = getattr(res, "topics", None) or []
                    total_count = max(total_count, int(getattr(res, "count", 0) or 0))
                    if not raw_topics:
                        break

                    messages_by_id = {
                        getattr(m, "id", 0): m for m in (getattr(res, "messages", None) or [])
                    }

                    added = 0
                    last_topic = None
                    for rt in raw_topics:
                        tid = getattr(rt, "id", None)
                        title = getattr(rt, "title", None)
                        if tid is None or title is None:
                            continue
                        int_tid = int(tid)
                        if int_tid not in topics:
                            added += 1
                        topics[int_tid] = TopicInfo(
                            topic_id=int_tid,
                            title=str(title),
                            icon_color=getattr(rt, "icon_color", None),
                            icon_emoji_id=getattr(rt, "icon_emoji_id", None),
                            is_closed=bool(getattr(rt, "closed", False)),
                            is_general=(int_tid == 1),
                        )
                        last_topic = rt

                    # Never break solely on len(raw_topics) < 100 (pinned topics split pages)
                    if added == 0 or last_topic is None:
                        break
                    if total_count > 0 and len(topics) >= total_count:
                        break

                    next_topic = int(getattr(last_topic, "id", 0) or 0)
                    next_id = int(getattr(last_topic, "top_message", 0) or 0)
                    top_msg = messages_by_id.get(next_id)
                    next_date = int(getattr(top_msg, "date", 0) or 0) if top_msg else 0
                    cursor = (next_date, next_id, next_topic)
                    if cursor in seen_cursors:
                        break
                    seen_cursors.add(cursor)
                    offset_date, offset_id, offset_topic = cursor
            except Exception as e:
                LOGGER(__name__).warning(f"Raw GetForumTopics failed: {e}")

    # Guarantee General topic (id=1) appears first if present or implied in forum
    if 1 not in topics:
        topics[1] = TopicInfo(topic_id=1, title="General", is_general=True)

    ordered = sorted(topics.values(), key=lambda t: (0 if t.topic_id == 1 else 1, t.topic_id))
    return ordered


async def _create_target_topic(
    primary_client: Client,
    fallback_client: Optional[Client],
    target_chat_id: int,
    topic: TopicInfo,
) -> Optional[int]:
    """Create a forum topic in target chat, falling back to plain title if custom icons fail."""
    clients = [primary_client] + ([fallback_client] if fallback_client else [])

    msg_create_fn = getattr(getattr(raw.functions, "messages", None), "CreateForumTopic", None)
    ch_create_fn = getattr(getattr(raw.functions, "channels", None), "CreateForumTopic", None)
    raw_create_fn = msg_create_fn or ch_create_fn
    peer_arg = "peer" if msg_create_fn is not None else "channel"

    icon_variants: list[tuple[Optional[int], Optional[int]]] = [
        (topic.icon_color, topic.icon_emoji_id),
    ]
    if topic.icon_emoji_id is not None:
        icon_variants.append((topic.icon_color, None))
    if topic.icon_color is not None or topic.icon_emoji_id is not None:
        icon_variants.append((None, None))

    for client in clients:
        for icon_color, icon_emoji_id in icon_variants:
            try:
                if hasattr(client, "create_forum_topic"):
                    created = None
                    try:
                        kwargs = {"chat_id": target_chat_id, "title": topic.title}
                        if icon_color is not None:
                            kwargs["icon_color"] = icon_color
                        if icon_emoji_id is not None:
                            kwargs["icon_emoji_id"] = str(icon_emoji_id)
                        created = await _call_with_floodwait(
                            lambda kw=kwargs: client.create_forum_topic(**kw)
                        )
                    except TypeError:
                        try:
                            created = await _call_with_floodwait(
                                lambda: client.create_forum_topic(target_chat_id, topic.title)
                            )
                        except TypeError:
                            created = None
                    if created is not None:
                        new_id = getattr(created, "id", None) or getattr(created, "message_thread_id", None)
                        if new_id:
                            return int(new_id)

                if raw_create_fn is not None:
                    peer = await client.resolve_peer(target_chat_id)
                    req_kwargs = {
                        peer_arg: peer,
                        "title": topic.title,
                        "icon_color": icon_color,
                        "icon_emoji_id": icon_emoji_id,
                        "random_id": random.randint(1, 2**63 - 1),
                    }
                    updates = await _call_with_floodwait(
                        lambda kw=req_kwargs: client.invoke(raw_create_fn(**kw))
                    )
                    for upd in getattr(updates, "updates", []) or []:
                        msg = getattr(upd, "message", None)
                        if msg and getattr(msg, "id", None):
                            return int(msg.id)
            except BadRequest as e:
                LOGGER(__name__).warning(
                    f"Create topic '{topic.title}' BadRequest (color={icon_color}, emoji={icon_emoji_id}): {e}"
                )
                continue
            except Exception as e:
                LOGGER(__name__).warning(
                    f"Create topic '{topic.title}' failed with client {getattr(client, 'name', client)}: {e}"
                )
                break
    return None


async def _collect_topic_ids_via_get_replies(
    user_client: Client,
    peer,
    topic_id: int,
    cancel_event: Optional[asyncio.Event] = None,
) -> tuple[set[int], int, bool]:
    """Paginate raw messages.GetReplies until Telegram returns an empty slice.

    Never stops prematurely on len(batch) < 100 because Telegram frequently returns
    short pages around deleted messages or internal slice boundaries.
    """
    get_replies_fn = getattr(getattr(raw.functions, "messages", None), "GetReplies", None)
    if get_replies_fn is None:
        return set(), 0, False

    collected: set[int] = set()
    expected_count = 0
    offset_id = 0

    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError()
        try:
            res = await _call_with_floodwait(
                lambda cur_offset=offset_id: user_client.invoke(
                    get_replies_fn(
                        peer=peer,
                        msg_id=topic_id,
                        offset_id=cur_offset,
                        offset_date=0,
                        add_offset=0,
                        limit=100,
                        max_id=0,
                        min_id=0,
                        hash=0,
                    )
                ),
                cancel_event=cancel_event,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            LOGGER(__name__).warning(f"GetReplies failed for topic {topic_id} at offset {offset_id}: {e}")
            return collected, expected_count, False

        expected_count = max(expected_count, int(getattr(res, "count", 0) or 0))
        batch = getattr(res, "messages", None) or []
        if not batch:
            break

        batch_ids: list[int] = []
        for m in batch:
            mid = getattr(m, "id", None)
            if isinstance(mid, int) and mid > 0:
                batch_ids.append(mid)
                if mid != topic_id and not is_service_or_empty_message(m):
                    collected.add(mid)

        if not batch_ids:
            break

        min_batch_id = min(batch_ids)
        if min_batch_id <= 1 or (offset_id > 0 and min_batch_id >= offset_id):
            break
        offset_id = min_batch_id

    return collected, expected_count, True


async def _collect_topic_ids_via_search(
    user_client: Client,
    peer,
    topic_id: int,
    cancel_event: Optional[asyncio.Event] = None,
) -> set[int]:
    """Paginate raw messages.Search filtered by top_msg_id=topic_id."""
    search_fn = getattr(getattr(raw.functions, "messages", None), "Search", None)
    empty_filter_cls = getattr(getattr(raw, "types", None), "InputMessagesFilterEmpty", None)
    if search_fn is None or empty_filter_cls is None:
        return set()

    collected: set[int] = set()
    offset_id = 0

    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError()
        try:
            res = await _call_with_floodwait(
                lambda cur_offset=offset_id: user_client.invoke(
                    search_fn(
                        peer=peer,
                        q="",
                        filter=empty_filter_cls(),
                        min_date=0,
                        max_date=0,
                        offset_id=cur_offset,
                        add_offset=0,
                        limit=100,
                        max_id=0,
                        min_id=0,
                        hash=0,
                        top_msg_id=topic_id,
                    )
                ),
                cancel_event=cancel_event,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            LOGGER(__name__).debug(f"messages.Search(top_msg_id={topic_id}) unavailable/failed: {e}")
            break

        batch = getattr(res, "messages", None) or []
        if not batch:
            break

        batch_ids: list[int] = []
        for m in batch:
            mid = getattr(m, "id", None)
            if isinstance(mid, int) and mid > 0:
                batch_ids.append(mid)
                if mid != topic_id and not is_service_or_empty_message(m):
                    collected.add(mid)

        if not batch_ids:
            break

        min_batch_id = min(batch_ids)
        if min_batch_id <= 1 or (offset_id > 0 and min_batch_id >= offset_id):
            break
        offset_id = min_batch_id

    return collected


async def _build_forum_history_topic_index(
    user_client: Client,
    source_chat_id: int,
    cancel_event: Optional[asyncio.Event] = None,
) -> dict[int, list[int]]:
    """Scan full chat history once and bucket every clonable message ID by resolved topic ID."""
    buckets: dict[int, set[int]] = {}
    scanned_any = False

    if hasattr(user_client, "get_chat_history"):
        try:
            async for m in user_client.get_chat_history(source_chat_id):
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError()
                scanned_any = True
                mid = getattr(m, "id", None)
                if not isinstance(mid, int) or mid <= 0:
                    continue
                if is_service_or_empty_message(m):
                    continue
                tid = _resolve_message_topic_id(m)
                if tid > 1 and mid == tid:
                    continue
                buckets.setdefault(tid, set()).add(mid)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            LOGGER(__name__).warning(f"get_chat_history scan failed for {source_chat_id}: {e}")

    if not scanned_any:
        get_history_fn = getattr(getattr(raw.functions, "messages", None), "GetHistory", None)
        if get_history_fn is not None and hasattr(user_client, "resolve_peer"):
            try:
                peer = await user_client.resolve_peer(source_chat_id)
                offset_id = 0
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise asyncio.CancelledError()
                    res = await _call_with_floodwait(
                        lambda cur_offset=offset_id: user_client.invoke(
                            get_history_fn(
                                peer=peer,
                                offset_id=cur_offset,
                                offset_date=0,
                                add_offset=0,
                                limit=100,
                                max_id=0,
                                min_id=0,
                                hash=0,
                            )
                        ),
                        cancel_event=cancel_event,
                    )
                    batch = getattr(res, "messages", None) or []
                    if not batch:
                        break
                    batch_ids: list[int] = []
                    for m in batch:
                        mid = getattr(m, "id", None)
                        if isinstance(mid, int) and mid > 0:
                            batch_ids.append(mid)
                            if is_service_or_empty_message(m):
                                continue
                            tid = _resolve_message_topic_id(m)
                            if tid > 1 and mid == tid:
                                continue
                            buckets.setdefault(tid, set()).add(mid)
                    if not batch_ids:
                        break
                    min_batch_id = min(batch_ids)
                    if min_batch_id <= 1 or (offset_id > 0 and min_batch_id >= offset_id):
                        break
                    offset_id = min_batch_id
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOGGER(__name__).warning(f"Raw GetHistory fallback failed for {source_chat_id}: {e}")

    return {tid: sorted(mids) for tid, mids in buckets.items()}


async def _collect_topic_message_ids(
    user_client: Client,
    source_chat_id: int,
    topic_id: int,
    is_forum: bool,
    history_index_cache: Optional[dict[str, dict[int, list[int]]]] = None,
    cancel_event: Optional[asyncio.Event] = None,
) -> list[int]:
    """Return ALL message IDs belonging to a topic (or entire chat) in chronological order."""
    async def _get_cached_history_index() -> dict[int, list[int]]:
        if history_index_cache is not None and "index" in history_index_cache:
            return history_index_cache["index"]
        idx = await _build_forum_history_topic_index(
            user_client, source_chat_id, cancel_event=cancel_event
        )
        if history_index_cache is not None:
            history_index_cache["index"] = idx
        return idx

    if is_forum and topic_id > 1:
        msg_ids: set[int] = set()
        expected_count = 0
        replies_ok = False
        peer = None

        try:
            peer = await user_client.resolve_peer(source_chat_id)
        except Exception as e:
            LOGGER(__name__).warning(f"resolve_peer failed for source {source_chat_id}: {e}")

        if peer is not None:
            msg_ids, expected_count, replies_ok = await _collect_topic_ids_via_get_replies(
                user_client, peer, topic_id, cancel_event=cancel_event
            )
            if not replies_ok or not msg_ids or (expected_count > 0 and len(msg_ids) < expected_count):
                search_ids = await _collect_topic_ids_via_search(
                    user_client, peer, topic_id, cancel_event=cancel_event
                )
                msg_ids.update(search_ids)

        needs_history = (
            not replies_ok
            or not msg_ids
            or (expected_count > 0 and len(msg_ids) < expected_count)
            or (history_index_cache is not None and "index" in history_index_cache)
        )
        if needs_history:
            history_index = await _get_cached_history_index()
            msg_ids.update(history_index.get(topic_id, ()))

        msg_ids.discard(topic_id)
        return sorted(msg_ids)

    if is_forum and topic_id == 1:
        msg_ids_gen: set[int] = set()
        try:
            peer = await user_client.resolve_peer(source_chat_id)
            replies_ids, _, _ = await _collect_topic_ids_via_get_replies(
                user_client, peer, 1, cancel_event=cancel_event
            )
            msg_ids_gen.update(replies_ids)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            LOGGER(__name__).debug(f"GetReplies(1) failed, relying on history index: {e}")

        # ALWAYS union General topic with full-chat history index because pre-forum messages
        # and plain General posts without reply_to headers are omitted by GetReplies(1).
        history_index = await _get_cached_history_index()
        msg_ids_gen.update(history_index.get(1, ()))
        msg_ids_gen.discard(1)
        return sorted(msg_ids_gen)

    # Non-forum channel or regular group: collect all history chronologically
    non_forum_ids: set[int] = set()
    async for m in user_client.get_chat_history(source_chat_id):
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError()
        if not is_service_or_empty_message(m):
            non_forum_ids.add(m.id)
    return sorted(non_forum_ids)


async def _fetch_messages_by_ids(
    user_client: Client,
    chat_id: int,
    msg_ids: list[int],
    cancel_event: Optional[asyncio.Event] = None,
) -> list[Message]:
    """Fetch full Pyrogram Message objects in chunks of 100 with FloodWait & sub-chunk resilience."""
    messages_by_id: dict[int, Message] = {}

    async def _fetch_chunk(chunk: list[int]) -> None:
        try:
            res = await _call_with_floodwait(
                lambda: user_client.get_messages(chat_id, chunk),
                cancel_event=cancel_event,
            )
            if isinstance(res, list):
                for m in res:
                    if m is not None and getattr(m, "id", None):
                        messages_by_id[m.id] = m
            elif res is not None and getattr(res, "id", None):
                messages_by_id[res.id] = res
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if len(chunk) <= 1:
                LOGGER(__name__).warning(f"Failed to fetch message {chunk}: {e}")
                return
            mid = len(chunk) // 2
            await _fetch_chunk(chunk[:mid])
            await _fetch_chunk(chunk[mid:])

    for i in range(0, len(msg_ids), 100):
        await _fetch_chunk(msg_ids[i : i + 100])

    return [messages_by_id[k] for k in sorted(messages_by_id)]


_AUTO_NUMERIC_FILENAME_RE = re.compile(r"^\d+(?:\.[a-z0-9]{1,5})?$")
LARGE_MEDIA_EXACT_SIZE_THRESHOLD = 1024 * 1024  # 1 MiB


def _normalize_topic_title(title: Optional[str]) -> str:
    """Normalize a forum topic title for reliable source-to-target matching."""
    return " ".join((title or "").strip().lower().split())


def _normalize_sync_text(text: Optional[str]) -> str:
    """Normalize text/caption for reliable source-vs-target duplicate comparison."""
    if not text:
        return ""
    cleaned = str(text).replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [" ".join(line.split()) for line in cleaned.split("\n")]
    return "\n".join(lines).strip()


def _is_auto_numeric_filename(filename: str) -> bool:
    return bool(_AUTO_NUMERIC_FILENAME_RE.match(filename or ""))


def _message_sync_keys(msg) -> list[tuple]:
    """Build ordered canonical comparison keys (strongest -> fallback) for a clonable message."""
    if is_service_or_empty_message(msg):
        return []

    keys: list[tuple] = []
    raw_caption, _ = get_raw_text(getattr(msg, "caption", None), None)
    cap_chunks = _split_text_chunks(raw_caption, BOT_MAX_CAPTION_LEN) if raw_caption else []
    norm_cap = _normalize_sync_text(cap_chunks[0]) if cap_chunks else ""

    # 1. File-based media (video, document, audio, animation)
    for attr in ("video", "document", "audio", "animation"):
        media_obj = getattr(msg, attr, None)
        if not media_obj:
            continue

        fuid = getattr(media_obj, "file_unique_id", None)
        if fuid:
            keys.append((attr, "fuid", str(fuid)))

        raw_fname = getattr(media_obj, "file_name", None) or ""
        norm_fname = os.path.basename(str(raw_fname)).strip().lower() if raw_fname else ""
        msg_id = int(getattr(msg, "id", 0) or 0)
        default_ext = {"video": ".mp4", "audio": ".mp3", "animation": ".gif", "document": ""}.get(attr, "")
        eff_fname = norm_fname or (f"{msg_id}{default_ext}" if msg_id > 0 else "")
        fsize = int(getattr(media_obj, "file_size", 0) or 0)
        duration = int(getattr(media_obj, "duration", 0) or 0)
        is_descriptive = bool(norm_fname and not _is_auto_numeric_filename(norm_fname))

        if is_descriptive and fsize > 0:
            keys.append((attr, "name_size", norm_fname, fsize))
        if eff_fname and fsize > 0:
            keys.append((attr, "eff_name_size", eff_fname, fsize))
        if is_descriptive and norm_cap:
            keys.append((attr, "name_cap", norm_fname, norm_cap))
        if is_descriptive and duration > 0:
            keys.append((attr, "name_dur", norm_fname, duration))
        if fsize > 0 and norm_cap:
            keys.append((attr, "size_cap", fsize, norm_cap))
        if fsize > 0 and duration > 0:
            keys.append((attr, "size_dur", fsize, duration))
        if is_descriptive and fsize == 0 and duration == 0:
            keys.append((attr, "name_only", norm_fname))
        if fsize >= LARGE_MEDIA_EXACT_SIZE_THRESHOLD:
            keys.append((attr, "large_size", fsize))
        elif fsize > 0 and not is_descriptive and not norm_cap and duration == 0:
            keys.append((attr, "size_only", fsize))
        return keys

    # 2. Voice & Video Note
    for attr in ("voice", "video_note"):
        media_obj = getattr(msg, attr, None)
        if not media_obj:
            continue
        fuid = getattr(media_obj, "file_unique_id", None)
        if fuid:
            keys.append((attr, "fuid", str(fuid)))
        fsize = int(getattr(media_obj, "file_size", 0) or 0)
        duration = int(getattr(media_obj, "duration", 0) or 0)
        if fsize > 0 and duration > 0:
            keys.append((attr, "size_dur", fsize, duration))
        if duration > 0 and norm_cap:
            keys.append((attr, "dur_cap", duration, norm_cap))
        if fsize > 0:
            keys.append((attr, "size", fsize))
        elif duration > 0:
            keys.append((attr, "dur", duration))
        return keys

    # 3. Photo (resilient to Telegram JPEG re-compression size drift)
    photo = getattr(msg, "photo", None)
    if photo:
        fuid = getattr(photo, "file_unique_id", None)
        if fuid:
            keys.append(("photo", "fuid", str(fuid)))
        w = int(getattr(photo, "width", 0) or 0)
        h = int(getattr(photo, "height", 0) or 0)
        fsize = int(getattr(photo, "file_size", 0) or 0)
        if norm_cap and w > 0 and h > 0:
            keys.append(("photo", "cap_dim", norm_cap, w, h))
        if norm_cap:
            keys.append(("photo", "cap", norm_cap))
        if fsize > 0 and w > 0 and h > 0:
            keys.append(("photo", "size_dim", fsize, w, h))
        if not norm_cap and w > 0 and h > 0:
            keys.append(("photo", "dim", w, h))
        if fsize > 0:
            keys.append(("photo", "size", fsize))
        return keys

    # 4. Sticker
    sticker = getattr(msg, "sticker", None)
    if sticker:
        fuid = getattr(sticker, "file_unique_id", None)
        if fuid:
            keys.append(("sticker", "fuid", str(fuid)))
        keys.append((
            "sticker",
            "meta",
            getattr(sticker, "emoji", "") or "",
            getattr(sticker, "set_name", "") or "",
            int(getattr(sticker, "file_size", 0) or 0),
        ))
        return keys

    # 5. Structured messages (Poll, Venue, Location, Contact, Dice)
    poll = getattr(msg, "poll", None)
    if poll:
        q_raw = getattr(poll, "question", "")
        q = _normalize_sync_text(q_raw if isinstance(q_raw, str) else getattr(q_raw, "text", str(q_raw or "")))
        opts = tuple(
            _normalize_sync_text(
                o_raw if isinstance(o_raw, str) else getattr(o_raw, "text", str(o_raw or ""))
            )
            for o in (getattr(poll, "options", None) or [])
            for o_raw in (getattr(o, "text", ""),)
        )
        keys.append(("poll", q, opts))
        return keys

    venue = getattr(msg, "venue", None)
    if venue:
        loc = getattr(venue, "location", None)
        lat = round(float(getattr(loc, "latitude", 0.0) or 0.0), 4)
        lon = round(float(getattr(loc, "longitude", 0.0) or 0.0), 4)
        keys.append((
            "venue",
            _normalize_sync_text(getattr(venue, "title", "")),
            _normalize_sync_text(getattr(venue, "address", "")),
            lat,
            lon,
        ))
        return keys

    location = getattr(msg, "location", None)
    if location:
        keys.append((
            "location",
            round(float(getattr(location, "latitude", 0.0) or 0.0), 4),
            round(float(getattr(location, "longitude", 0.0) or 0.0), 4),
        ))
        return keys

    contact = getattr(msg, "contact", None)
    if contact:
        phone_digits = re.sub(r"\D+", "", str(getattr(contact, "phone_number", "") or ""))
        keys.append(("contact", phone_digits, _normalize_sync_text(getattr(contact, "first_name", ""))))
        return keys

    dice = getattr(msg, "dice", None)
    if dice:
        keys.append(("dice", str(getattr(dice, "emoji", "") or "")))
        return keys

    # 6. Pure text message (matches exact text OR first <=4096-char split chunk)
    raw_text, _ = get_raw_text(getattr(msg, "text", None), None)
    txt = raw_text or raw_caption
    if txt:
        norm_full = _normalize_sync_text(txt)
        if norm_full:
            keys.append(("text", "full", norm_full))
        chunks = _split_text_chunks(txt, BOT_MAX_TEXT_LEN)
        if chunks:
            norm_first = _normalize_sync_text(chunks[0])
            if norm_first:
                keys.append(("text", "chunk0", norm_first))
    return keys


class TargetTopicInventory:
    """One-to-one multiset index of messages already present in a target topic.

    Each existing target message occupies a single slot that can be consumed at most
    once, preventing both duplicate re-uploads and false skipping when a source topic
    legitimately contains multiple copies of an item.
    """

    def __init__(self, target_messages: list[Message]):
        self._key_to_slots: dict[tuple, list[int]] = {}
        self._consumed_slots: set[int] = set()
        self.total_indexed: int = 0

        for slot_id, msg in enumerate(target_messages):
            keys = _message_sync_keys(msg)
            if not keys:
                continue
            self.total_indexed += 1
            for k in keys:
                self._key_to_slots.setdefault(k, []).append(slot_id)

    def consume_match(self, source_msg) -> bool:
        """Return True and consume one matching target slot if source_msg already exists."""
        if self.total_indexed == 0:
            return False

        keys = _message_sync_keys(source_msg)
        for k in keys:
            slots = self._key_to_slots.get(k)
            if not slots:
                continue
            for slot_id in slots:
                if slot_id not in self._consumed_slots:
                    self._consumed_slots.add(slot_id)
                    return True
        return False


def _filter_missing_topic_messages(
    source_messages: list[Message],
    target_messages: list[Message],
) -> tuple[list[Message], int]:
    """Compare source topic messages against existing target topic messages.

    Returns `(missing_messages, already_present_count)` in chronological source order.
    """
    if not target_messages:
        return list(source_messages), 0

    inventory = TargetTopicInventory(target_messages)
    missing: list[Message] = []
    already_present = 0
    for msg in source_messages:
        if inventory.consume_match(msg):
            already_present += 1
        else:
            missing.append(msg)
    return missing, already_present


@dataclass
class TopicSyncAction:
    """Single ordered step to bring a target topic into exact source sequence."""
    action: str  # "upload" (from source) | "repost" (forward from target without sender name, then delete old)
    source_msg: Message
    target_msg_ids: list[int] = field(default_factory=list)


@dataclass
class TopicSyncPlan:
    """Plan for syncing an existing target topic to match source in exact sequence."""
    actions: list[TopicSyncAction]
    missing_messages: list[Message]
    already_present_count: int
    repost_count: int
    stray_delete_target_ids: list[int]
    delete_target_ids: list[int]
    in_exact_order: bool = True


def _expected_continuation_texts(msg) -> list[str]:
    """Return normalized follow-up text chunks generated when cloning msg (caption overflow or >4096 text)."""
    has_media = any(
        getattr(msg, attr, None)
        for attr in (
            "photo",
            "video",
            "audio",
            "document",
            "voice",
            "video_note",
            "animation",
            "sticker",
        )
    )
    if has_media:
        raw_caption, _ = get_raw_text(getattr(msg, "caption", None), None)
        if raw_caption and len(raw_caption) > BOT_MAX_CAPTION_LEN:
            cap_parts = _split_text_chunks(raw_caption, BOT_MAX_CAPTION_LEN)
            overflow = "\n".join(cap_parts[1:])
            return [
                _normalize_sync_text(chunk)
                for chunk in _split_text_chunks(overflow, BOT_MAX_TEXT_LEN)
                if _normalize_sync_text(chunk)
            ]
        return []

    raw_text, _ = get_raw_text(getattr(msg, "text", None), None)
    if raw_text and len(raw_text) > BOT_MAX_TEXT_LEN:
        parts = _split_text_chunks(raw_text, BOT_MAX_TEXT_LEN)
        return [
            _normalize_sync_text(chunk)
            for chunk in parts[1:]
            if _normalize_sync_text(chunk)
        ]
    return []


def _is_pure_text_matching(msg, expected_norm_text: str) -> bool:
    """Return True if msg is a pure text message matching expected_norm_text."""
    if not expected_norm_text or is_service_or_empty_message(msg):
        return False
    has_media = any(
        getattr(msg, attr, None)
        for attr in (
            "photo",
            "video",
            "audio",
            "document",
            "voice",
            "video_note",
            "animation",
            "sticker",
            "poll",
            "location",
            "venue",
            "contact",
            "dice",
        )
    )
    if has_media:
        return False
    raw_text, _ = get_raw_text(getattr(msg, "text", None), None)
    return _normalize_sync_text(raw_text) == expected_norm_text


def _plan_ordered_topic_sync(
    source_messages: list[Message],
    target_messages: list[Message],
) -> TopicSyncPlan:
    """Compute the optimal zero-reupload exact-sequence sync plan for an existing target topic.

    Strategy:
      1. Keep the longest contiguous prefix of `source_messages` that already appears in
         exact chronological order inside `target_messages` (including split caption/text
         continuation chunks) completely untouched.
      2. For every remaining source message after that prefix, in exact source order:
         - If it ALREADY exists among the unused out-of-order target messages, schedule a
           server-side `"repost"` action (forward from target to target WITHOUT sender
           name, then delete the old target copy right after — 0 download / 0 upload).
         - Only if it is genuinely absent from the target, schedule an `"upload"` action.
      3. Any remaining unclaimed target messages are genuine stray duplicates and go into
         `stray_delete_target_ids` for cleanup.
    """
    if not target_messages:
        actions = [TopicSyncAction(action="upload", source_msg=m) for m in source_messages]
        return TopicSyncPlan(
            actions=actions,
            missing_messages=list(source_messages),
            already_present_count=0,
            repost_count=0,
            stray_delete_target_ids=[],
            delete_target_ids=[],
            in_exact_order=True,
        )

    key_to_indices: dict[tuple, list[int]] = {}
    for t_idx, t_msg in enumerate(target_messages):
        for k in _message_sync_keys(t_msg):
            key_to_indices.setdefault(k, []).append(t_idx)

    kept_target_indices: set[int] = set()
    t_cursor = 0
    matched_prefix_len = 0

    for src_msg in source_messages:
        src_keys = _message_sync_keys(src_msg)
        found_idx: Optional[int] = None

        for k in src_keys:
            positions = key_to_indices.get(k)
            if not positions:
                continue
            pos_i = bisect_left(positions, t_cursor)
            if pos_i < len(positions):
                found_idx = positions[pos_i]
                break

        if found_idx is None:
            # First divergence point: remaining source messages will be either uploaded
            # (if absent) or server-side reposted without sender name (if present out of order).
            break

        kept_target_indices.add(found_idx)
        t_cursor = found_idx + 1
        matched_prefix_len += 1

        # Preserve any expected follow-up text chunks (split >1024 caption or >4096 text)
        for cont_norm in _expected_continuation_texts(src_msg):
            if t_cursor < len(target_messages) and _is_pure_text_matching(
                target_messages[t_cursor], cont_norm
            ):
                kept_target_indices.add(t_cursor)
                t_cursor += 1
            else:
                break

    # Build pool of unused target indices for zero-reupload server-side reordering
    unused_key_to_indices: dict[tuple, deque[int]] = {}
    for t_idx, t_msg in enumerate(target_messages):
        if t_idx in kept_target_indices:
            continue
        for k in _message_sync_keys(t_msg):
            unused_key_to_indices.setdefault(k, deque()).append(t_idx)

    claimed_target_indices: set[int] = set(kept_target_indices)
    actions: list[TopicSyncAction] = []
    missing_messages: list[Message] = []
    repost_count = 0

    for src_msg in source_messages[matched_prefix_len:]:
        src_keys = _message_sync_keys(src_msg)
        matched_t_idx: Optional[int] = None

        for k in src_keys:
            q = unused_key_to_indices.get(k)
            if not q:
                continue
            while q and q[0] in claimed_target_indices:
                q.popleft()
            if q:
                matched_t_idx = q.popleft()
                break

        if matched_t_idx is not None:
            claimed_target_indices.add(matched_t_idx)
            repost_ids: list[int] = []
            mid = getattr(target_messages[matched_t_idx], "id", None)
            if isinstance(mid, int) and mid > 0:
                repost_ids.append(mid)

            # Capture any immediately following unclaimed continuation chunks
            next_idx = matched_t_idx + 1
            for cont_norm in _expected_continuation_texts(src_msg):
                if (
                    next_idx < len(target_messages)
                    and next_idx not in claimed_target_indices
                    and _is_pure_text_matching(target_messages[next_idx], cont_norm)
                ):
                    claimed_target_indices.add(next_idx)
                    cmid = getattr(target_messages[next_idx], "id", None)
                    if isinstance(cmid, int) and cmid > 0:
                        repost_ids.append(cmid)
                    next_idx += 1
                else:
                    break

            if repost_ids:
                actions.append(
                    TopicSyncAction(
                        action="repost",
                        source_msg=src_msg,
                        target_msg_ids=repost_ids,
                    )
                )
                repost_count += 1
            else:
                actions.append(TopicSyncAction(action="upload", source_msg=src_msg))
                missing_messages.append(src_msg)
        else:
            actions.append(TopicSyncAction(action="upload", source_msg=src_msg))
            missing_messages.append(src_msg)

    stray_delete_target_ids: list[int] = []
    delete_target_ids: list[int] = []
    for t_idx, t_msg in enumerate(target_messages):
        mid = getattr(t_msg, "id", None)
        if not (isinstance(mid, int) and mid > 0):
            continue
        if t_idx not in kept_target_indices:
            delete_target_ids.append(mid)
        if t_idx not in claimed_target_indices:
            stray_delete_target_ids.append(mid)

    return TopicSyncPlan(
        actions=actions,
        missing_messages=missing_messages,
        already_present_count=matched_prefix_len,
        repost_count=repost_count,
        stray_delete_target_ids=stray_delete_target_ids,
        delete_target_ids=delete_target_ids,
        in_exact_order=(len(delete_target_ids) == 0),
    )


async def _delete_target_messages(
    upload_bot: Client,
    user_client: Optional[Client],
    target_chat_id: int,
    msg_ids: list[int],
    cancel_event: Optional[asyncio.Event] = None,
) -> bool:
    """Delete out-of-order or duplicate target messages in chunks of 100."""
    if not msg_ids:
        return True

    clients = [c for c in (upload_bot, user_client) if c is not None and hasattr(c, "delete_messages")]
    if not clients:
        return False

    for i in range(0, len(msg_ids), 100):
        chunk = msg_ids[i : i + 100]
        chunk_deleted = False
        for client in clients:
            try:
                await _call_with_floodwait(
                    lambda c=client, ids=chunk: c.delete_messages(target_chat_id, ids),
                    cancel_event=cancel_event,
                )
                chunk_deleted = True
                break
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOGGER(__name__).warning(
                    f"delete_messages failed on {target_chat_id} with {getattr(client, 'name', client)}: {e}"
                )
        if not chunk_deleted:
            return False
    return True


async def _repost_target_messages_without_sender(
    upload_bot: Client,
    user_client: Optional[Client],
    target_chat_id: int,
    target_msg_ids: list[int],
    target_is_forum: bool,
    target_topic_id: Optional[int],
    userbot_can_post: bool = False,
    is_album: bool = False,
    cancel_event: Optional[asyncio.Event] = None,
) -> bool:
    """Forward existing target message(s) back into the target topic WITHOUT sender name.

    Server-side Telegram operation (0 download / 0 upload) so out-of-order files already
    present in the target can be moved to the exact source sequence instantly before
    deleting the old copies.

    3-tier fallback across upload_bot (and user_client if allowed to post):
      1. High-level client.forward_messages(..., hide_sender_name=True)
      2. Raw MTProto messages.ForwardMessages(..., drop_author=True, top_msg_id=...)
      3. High-level client.copy_media_group (for albums) / client.copy_message
    """
    clean_ids = [mid for mid in target_msg_ids if isinstance(mid, int) and mid > 0]
    if not clean_ids:
        return False

    clients: list[Client] = []
    if upload_bot is not None:
        clients.append(upload_bot)
    if userbot_can_post and user_client is not None and user_client is not upload_bot:
        clients.append(user_client)
    if not clients:
        return False

    thread_kwargs = _thread_kwargs(target_is_forum, target_topic_id)
    top_msg_id = (
        target_topic_id
        if (target_is_forum and target_topic_id is not None and target_topic_id != 1)
        else None
    )

    for client in clients:
        # Tier 1: High-level forward_messages without sender name
        # PyroBlack uses `send_copy=True` (and accepts `**kwargs`, so passing `hide_sender_name`
        # blindly would silently forward WITH sender name!). Inspect signature first.
        if hasattr(client, "forward_messages"):
            drop_author_kwarg: Optional[dict] = None
            try:
                fwd_params = inspect.signature(client.forward_messages).parameters
                if "send_copy" in fwd_params:
                    drop_author_kwarg = {"send_copy": True}
                elif "hide_sender_name" in fwd_params:
                    drop_author_kwarg = {"hide_sender_name": True}
            except (TypeError, ValueError):
                drop_author_kwarg = None

            if drop_author_kwarg is not None:
                try:
                    all_chunks_ok = True
                    for i in range(0, len(clean_ids), 100):
                        chunk = clean_ids[i : i + 100]
                        ids_arg = chunk if len(chunk) > 1 else chunk[0]
                        await _call_with_floodwait(
                            lambda c=client, arg=ids_arg, da=drop_author_kwarg: c.forward_messages(
                                chat_id=target_chat_id,
                                from_chat_id=target_chat_id,
                                message_ids=arg,
                                **da,
                                **thread_kwargs,
                            ),
                            cancel_event=cancel_event,
                        )
                    if all_chunks_ok:
                        return True
                except asyncio.CancelledError:
                    raise
                except TypeError:
                    # Fallback to raw ForwardMessages(drop_author=True)
                    pass
                except Exception as e:
                    LOGGER(__name__).debug(
                        f"forward_messages({drop_author_kwarg}) failed on {target_chat_id} "
                        f"with {getattr(client, 'name', client)}: {e}"
                    )

        # Tier 2: Raw MTProto messages.ForwardMessages(drop_author=True)
        if (
            hasattr(client, "invoke")
            and hasattr(client, "resolve_peer")
            and hasattr(raw.functions.messages, "ForwardMessages")
        ):
            try:
                peer = await _call_with_floodwait(
                    lambda c=client: c.resolve_peer(target_chat_id),
                    cancel_event=cancel_event,
                )
                for i in range(0, len(clean_ids), 100):
                    chunk = clean_ids[i : i + 100]
                    fwd_kwargs = {
                        "from_peer": peer,
                        "id": list(chunk),
                        "random_id": [random.randint(1, 2**63 - 1) for _ in chunk],
                        "to_peer": peer,
                        "drop_author": True,
                    }
                    if top_msg_id is not None:
                        fwd_kwargs["top_msg_id"] = top_msg_id
                    await _call_with_floodwait(
                        lambda c=client, kw=fwd_kwargs: c.invoke(
                            raw.functions.messages.ForwardMessages(**kw)
                        ),
                        cancel_event=cancel_event,
                    )
                return True
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOGGER(__name__).debug(
                    f"raw ForwardMessages(drop_author=True) failed on {target_chat_id} "
                    f"with {getattr(client, 'name', client)}: {e}"
                )

        # Tier 3: High-level copy_media_group (albums) / copy_message (single or sequential)
        if is_album and len(clean_ids) > 1 and hasattr(client, "copy_media_group"):
            try:
                await _call_with_floodwait(
                    lambda c=client, first_id=clean_ids[0]: c.copy_media_group(
                        chat_id=target_chat_id,
                        from_chat_id=target_chat_id,
                        message_id=first_id,
                        **thread_kwargs,
                    ),
                    cancel_event=cancel_event,
                )
                return True
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOGGER(__name__).debug(
                    f"copy_media_group failed on {target_chat_id} "
                    f"with {getattr(client, 'name', client)}: {e}"
                )
        elif hasattr(client, "copy_message"):
            try:
                for mid in clean_ids:
                    await _call_with_floodwait(
                        lambda c=client, m_id=mid: c.copy_message(
                            chat_id=target_chat_id,
                            from_chat_id=target_chat_id,
                            message_id=m_id,
                            **thread_kwargs,
                        ),
                        cancel_event=cancel_event,
                    )
                return True
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOGGER(__name__).debug(
                    f"copy_message failed on {target_chat_id} "
                    f"with {getattr(client, 'name', client)}: {e}"
                )

    return False


async def _collect_existing_target_messages(
    user_client: Client,
    target_chat_id: int,
    target_topic_id: Optional[int],
    target_is_forum: bool,
    history_index_cache: Optional[dict[str, dict[int, list[int]]]] = None,
    cancel_event: Optional[asyncio.Event] = None,
) -> list[Message]:
    """Scan an already-existing target topic/chat and return its clonable messages."""
    effective_tid = target_topic_id if (target_is_forum and target_topic_id) else (1 if target_is_forum else 0)
    try:
        target_ids = await _collect_topic_message_ids(
            user_client,
            target_chat_id,
            effective_tid,
            target_is_forum,
            history_index_cache=history_index_cache,
            cancel_event=cancel_event,
        )
        if not target_ids:
            return []
        target_msgs = await _fetch_messages_by_ids(
            user_client,
            target_chat_id,
            target_ids,
            cancel_event=cancel_event,
        )
        return [m for m in target_msgs if not is_service_or_empty_message(m)]
    except asyncio.CancelledError:
        raise
    except Exception as e:
        LOGGER(__name__).warning(
            f"Could not analyze existing target topic {effective_tid} in {target_chat_id}: {e}"
        )
        return []


def _thread_kwargs(target_is_forum: bool, target_topic_id: Optional[int]) -> dict:
    """Pass message_thread_id only for non-General forum topics (Telegram routes None to General)."""
    if target_is_forum and target_topic_id and target_topic_id != 1:
        return {"message_thread_id": target_topic_id}
    return {}


async def _send_text_chunks(
    sender: Client,
    target_chat_id: int,
    text: str,
    entities,
    t_kw: dict,
    cancel_event: Optional[asyncio.Event] = None,
) -> bool:
    """Send text (splitting into <=4096-char chunks) with FloodWait & entity fallback."""
    chunks = _split_text_chunks(text, BOT_MAX_TEXT_LEN)
    if not chunks:
        return False

    for chunk_idx, chunk in enumerate(chunks):
        cur_ents = (entities or None) if (len(chunks) == 1 and chunk_idx == 0) else None
        for entity_pass in range(2):
            try:
                async def _do_send():
                    try:
                        return await sender.send_message(
                            chat_id=target_chat_id,
                            text=chunk,
                            entities=cur_ents,
                            **link_preview_kwargs(False),
                            **t_kw,
                        )
                    except TypeError:
                        return await sender.send_message(
                            chat_id=target_chat_id,
                            text=chunk,
                            entities=cur_ents,
                            **t_kw,
                        )

                await _call_with_floodwait(_do_send, cancel_event=cancel_event)
                break
            except BadRequest as e:
                if "ENTITY_TEXT_INVALID" in str(e) and entity_pass == 0:
                    cur_ents = None
                    continue
                raise
    return True


async def _invoke_with_optional_progress(fn: Callable, progress_cb, **kwargs):
    """Call Pyrogram download/send with progress callback, falling back if stub rejects progress kwarg."""
    if progress_cb is None:
        return await fn(**kwargs)
    try:
        return await fn(progress=progress_cb, **kwargs)
    except TypeError:
        return await fn(**kwargs)


def _is_file_reference_expired(exc: BaseException) -> bool:
    """Return True when Telegram rejects a download due to an expired/invalid file_reference."""
    cls_name = type(exc).__name__
    if cls_name in ("FileReferenceExpired", "FileReferenceInvalid"):
        return True
    err_upper = str(exc).upper()
    return "FILE_REFERENCE_EXPIRED" in err_upper or "FILE_REFERENCE_INVALID" in err_upper


async def _refresh_source_message(
    user_client: Client,
    msg: Message,
    source_chat_id: Optional[int] = None,
    cancel_event: Optional[asyncio.Event] = None,
) -> Optional[Message]:
    """Re-fetch a single source Message from Telegram to obtain a fresh file_reference."""
    chat_id = source_chat_id
    if chat_id is None:
        chat_id = getattr(getattr(msg, "chat", None), "id", None)
    msg_id = getattr(msg, "id", None)
    if chat_id is None or not msg_id:
        return None

    refreshed = await _call_with_floodwait(
        lambda: user_client.get_messages(chat_id, msg_id),
        cancel_event=cancel_event,
    )
    if isinstance(refreshed, list):
        for item in refreshed:
            if item is not None and getattr(item, "id", None) == msg_id:
                return item
        return refreshed[0] if refreshed else None
    return refreshed


async def _download_message_media_with_refresh(
    user_client: Client,
    msg: Message,
    download_path: str,
    dl_cb,
    source_chat_id: Optional[int] = None,
    cancel_event: Optional[asyncio.Event] = None,
    transfer: Optional[TransferStatus] = None,
    on_progress: Optional[Callable[[bool], None]] = None,
    max_refreshes: int = MAX_FILE_REFERENCE_RETRIES,
) -> tuple[Optional[str], Message]:
    """Download media and automatically re-fetch the source message on FILE_REFERENCE_EXPIRED."""
    cur_msg = msg
    for refresh_attempt in range(max_refreshes + 1):
        try:
            async def _do_download(m=cur_msg):
                if hasattr(m, "download"):
                    return await _invoke_with_optional_progress(
                        m.download, dl_cb, file_name=download_path
                    )
                return await _invoke_with_optional_progress(
                    user_client.download_media, dl_cb, message=m, file_name=download_path
                )

            media_path = await _call_with_floodwait(_do_download, cancel_event=cancel_event)
            return media_path, cur_msg
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if not _is_file_reference_expired(e) or refresh_attempt >= max_refreshes:
                raise
            LOGGER(__name__).warning(
                f"File reference expired for msg {getattr(cur_msg, 'id', '?')}; "
                f"re-fetching from source chat (attempt {refresh_attempt + 1}/{max_refreshes})"
            )
            if download_path and os.path.exists(download_path):
                cleanup_download(download_path)
            if transfer is not None:
                transfer.current_bytes = 0
                transfer.speed_bps = 0.0
                transfer.eta_seconds = 0
                transfer.detail_note = (
                    f"Refreshing expired file reference ({refresh_attempt + 1}/{max_refreshes})..."
                )
                if on_progress is not None:
                    on_progress(True)
            refreshed = await _refresh_source_message(
                user_client,
                cur_msg,
                source_chat_id=source_chat_id,
                cancel_event=cancel_event,
            )
            if refreshed is None or is_service_or_empty_message(refreshed):
                raise
            cur_msg = refreshed
            if transfer is not None:
                transfer.detail_note = "File reference refreshed · resuming download"
    return None, cur_msg


async def _clone_single_message(
    user_client: Client,
    upload_bot: Client,
    src_msg: Message,
    target_chat_id: int,
    target_is_forum: bool,
    target_topic_id: Optional[int],
    is_premium: bool,
    userbot_can_post: bool = False,
    cancel_event: Optional[asyncio.Event] = None,
    transfer: Optional[TransferStatus] = None,
    on_progress: Optional[Callable[[bool], None]] = None,
    source_chat_id: Optional[int] = None,
    failure_reason_out: Optional[list[str]] = None,
) -> bool:
    """Download a single message from source via userbot and upload it to exact target topic."""
    if is_service_or_empty_message(src_msg):
        return False

    t_kw = _thread_kwargs(target_is_forum, target_topic_id)
    if transfer is not None:
        transfer.msg_id = int(getattr(src_msg, "id", 0) or 0)
        transfer.media_type = _detect_media_label(src_msg)
        transfer.album_pos = 0
        transfer.album_total = 0
        transfer.detail_note = ""
        transfer.current_bytes = 0
        transfer.total_bytes = 0
        transfer.speed_bps = 0.0
        transfer.eta_seconds = 0
    raw_caption, raw_caption_entities = get_raw_text(
        getattr(src_msg, "caption", None), getattr(src_msg, "caption_entities", None)
    )
    raw_text, raw_text_entities = get_raw_text(
        getattr(src_msg, "text", None), getattr(src_msg, "entities", None)
    )

    # 1. Poll message (supports PyroBlack FormattedText / InputPollOption + Kurigram PollOption)
    if getattr(src_msg, "poll", None):
        poll = src_msg.poll
        q_raw = getattr(poll, "question", "")
        question_str = q_raw if isinstance(q_raw, str) else getattr(q_raw, "text", str(q_raw or ""))
        options = [
            (
                opt_raw
                if isinstance(opt_raw, str)
                else getattr(opt_raw, "text", str(opt_raw or ""))
            )
            for opt in (getattr(poll, "options", None) or [])
            for opt_raw in (getattr(opt, "text", ""),)
        ]
        options = [opt for opt in options if opt]
        if len(options) >= 2 and question_str:
            try:
                async def _send_poll():
                    try:
                        return await upload_bot.send_poll(
                            chat_id=target_chat_id,
                            question=question_str,
                            options=options,
                            is_anonymous=getattr(poll, "is_anonymous", True),
                            allows_multiple_answers=getattr(poll, "allows_multiple_answers", False),
                            **t_kw,
                        )
                    except TypeError:
                        opt_cls = _InputPollOption or _PollOption
                        poll_opts = (
                            [opt_cls(text=opt) for opt in options]
                            if opt_cls is not None
                            else options
                        )
                        return await upload_bot.send_poll(
                            chat_id=target_chat_id,
                            question=question_str,
                            options=poll_opts,
                            is_anonymous=getattr(poll, "is_anonymous", True),
                            allows_multiple_answers=getattr(poll, "allows_multiple_answers", False),
                            **t_kw,
                        )

                await _call_with_floodwait(_send_poll, cancel_event=cancel_event)
                return True
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOGGER(__name__).warning(f"Skipping poll msg {src_msg.id}: {e}")
                return False
        return False

    # 1b. Structured messages (Venue, Location, Contact, Dice)
    if getattr(src_msg, "venue", None):
        v = src_msg.venue
        await _call_with_floodwait(
            lambda: upload_bot.send_venue(
                chat_id=target_chat_id,
                latitude=v.location.latitude,
                longitude=v.location.longitude,
                title=v.title,
                address=v.address,
                **t_kw,
            ),
            cancel_event=cancel_event,
        )
        return True

    if getattr(src_msg, "location", None):
        loc = src_msg.location
        await _call_with_floodwait(
            lambda: upload_bot.send_location(
                chat_id=target_chat_id,
                latitude=loc.latitude,
                longitude=loc.longitude,
                **t_kw,
            ),
            cancel_event=cancel_event,
        )
        return True

    if getattr(src_msg, "contact", None):
        c = src_msg.contact
        await _call_with_floodwait(
            lambda: upload_bot.send_contact(
                chat_id=target_chat_id,
                phone_number=c.phone_number,
                first_name=c.first_name or "Contact",
                last_name=getattr(c, "last_name", None) or "",
                **t_kw,
            ),
            cancel_event=cancel_event,
        )
        return True

    if getattr(src_msg, "dice", None):
        await _call_with_floodwait(
            lambda: upload_bot.send_dice(
                chat_id=target_chat_id,
                emoji=getattr(src_msg.dice, "emoji", "\U0001f3b2"),
                **t_kw,
            ),
            cancel_event=cancel_event,
        )
        return True

    # 2. Downloadable media message
    has_media = any(
        getattr(src_msg, attr, None)
        for attr in (
            "photo",
            "video",
            "audio",
            "document",
            "voice",
            "video_note",
            "animation",
            "sticker",
        )
    )

    if has_media:
        media_obj = (
            getattr(src_msg, "document", None)
            or getattr(src_msg, "video", None)
            or getattr(src_msg, "audio", None)
            or getattr(src_msg, "animation", None)
            or getattr(src_msg, "voice", None)
            or getattr(src_msg, "video_note", None)
        )
        file_size = getattr(media_obj, "file_size", 0) or 0

        # Bots are capped at 2GB; files >2GB require a Premium userbot that can post in target
        uploader = upload_bot
        max_size = BOT_MAX_UPLOAD_BYTES
        if file_size > BOT_MAX_UPLOAD_BYTES and is_premium and userbot_can_post:
            uploader = user_client
            max_size = PREMIUM_MAX_UPLOAD_BYTES

        if file_size > max_size:
            LOGGER(__name__).warning(
                f"Skipping oversized media msg {src_msg.id} ({file_size} bytes > {max_size} limit)"
            )
            if failure_reason_out is not None:
                failure_reason_out.append(
                    f"Exceeds upload size limit ({get_readable_file_size(file_size)})"
                )
            return False

        filename = get_file_name(src_msg.id, src_msg)
        download_path = get_download_path(f"clone_{src_msg.chat.id}_{src_msg.id}", filename)
        media_path = None
        thumb_path = None

        # Split captions exceeding Telegram's 1024-char bot limit so MEDIA_CAPTION_TOO_LONG never drops media
        caption_limit = BOT_MAX_CAPTION_LEN
        caption_overflow = ""
        send_caption = raw_caption
        cur_ents = raw_caption_entities or None
        if send_caption and len(send_caption) > caption_limit:
            parts = _split_text_chunks(send_caption, caption_limit)
            send_caption = parts[0]
            caption_overflow = "\n".join(parts[1:])
            cur_ents = None

        if transfer is not None:
            transfer.file_name = filename
            transfer.total_bytes = int(file_size or 0)
            if caption_overflow:
                transfer.detail_note = f"Long caption ({len(raw_caption)} chars) will be split cleanly"

        try:
            dl_cb = _make_transfer_progress_cb(
                transfer, "downloading", on_progress, cancel_event=cancel_event, stop_client=user_client
            )
            media_path, src_msg = await _download_message_media_with_refresh(
                user_client,
                src_msg,
                download_path,
                dl_cb,
                source_chat_id=source_chat_id,
                cancel_event=cancel_event,
                transfer=transfer,
                on_progress=on_progress,
            )

            if not media_path or not os.path.exists(media_path) or os.path.getsize(media_path) == 0:
                if failure_reason_out is not None:
                    failure_reason_out.append("Empty or failed media download")
                return False

            actual_size = os.path.getsize(media_path)
            if transfer is not None:
                transfer.total_downloaded_bytes += actual_size
                transfer.total_bytes = actual_size
                transfer.current_bytes = actual_size

            for entity_pass in range(2):
                try:
                    ul_cb = _make_transfer_progress_cb(
                        transfer, "uploading", on_progress, cancel_event=cancel_event, stop_client=uploader
                    )

                    async def _do_upload():
                        nonlocal thumb_path
                        if getattr(src_msg, "photo", None):
                            return await _invoke_with_optional_progress(
                                uploader.send_photo,
                                ul_cb,
                                chat_id=target_chat_id,
                                photo=media_path,
                                caption=send_caption,
                                caption_entities=cur_ents,
                                **t_kw,
                            )
                        if getattr(src_msg, "video", None):
                            duration, _, _, width, height = await get_media_info(media_path)
                            width = width or getattr(src_msg.video, "width", None) or 640
                            height = height or getattr(src_msg.video, "height", None) or 480
                            duration = duration or getattr(src_msg.video, "duration", 0) or 0
                            if thumb_path is None:
                                thumb_path = await get_video_thumbnail(media_path, duration)
                            return await _invoke_with_optional_progress(
                                uploader.send_video,
                                ul_cb,
                                chat_id=target_chat_id,
                                video=media_path,
                                duration=duration,
                                width=width,
                                height=height,
                                thumb=thumb_path,
                                caption=send_caption,
                                caption_entities=cur_ents,
                                supports_streaming=True,
                                **t_kw,
                            )
                        if getattr(src_msg, "audio", None):
                            duration, artist, title, _, _ = await get_media_info(media_path)
                            return await _invoke_with_optional_progress(
                                uploader.send_audio,
                                ul_cb,
                                chat_id=target_chat_id,
                                audio=media_path,
                                duration=duration or getattr(src_msg.audio, "duration", 0) or 0,
                                performer=artist or getattr(src_msg.audio, "performer", None),
                                title=title or getattr(src_msg.audio, "title", None),
                                caption=send_caption,
                                caption_entities=cur_ents,
                                **t_kw,
                            )
                        if getattr(src_msg, "voice", None):
                            return await _invoke_with_optional_progress(
                                uploader.send_voice,
                                ul_cb,
                                chat_id=target_chat_id,
                                voice=media_path,
                                duration=getattr(src_msg.voice, "duration", 0) or 0,
                                caption=send_caption,
                                caption_entities=cur_ents,
                                **t_kw,
                            )
                        if getattr(src_msg, "video_note", None):
                            return await _invoke_with_optional_progress(
                                uploader.send_video_note,
                                ul_cb,
                                chat_id=target_chat_id,
                                video_note=media_path,
                                duration=getattr(src_msg.video_note, "duration", 0) or 0,
                                length=getattr(src_msg.video_note, "length", 0) or 0,
                                **t_kw,
                            )
                        if getattr(src_msg, "animation", None):
                            return await _invoke_with_optional_progress(
                                uploader.send_animation,
                                ul_cb,
                                chat_id=target_chat_id,
                                animation=media_path,
                                caption=send_caption,
                                caption_entities=cur_ents,
                                **t_kw,
                            )
                        if getattr(src_msg, "sticker", None):
                            return await _invoke_with_optional_progress(
                                uploader.send_sticker,
                                ul_cb,
                                chat_id=target_chat_id,
                                sticker=media_path,
                                **t_kw,
                            )
                        return await _invoke_with_optional_progress(
                            uploader.send_document,
                            ul_cb,
                            chat_id=target_chat_id,
                            document=media_path,
                            file_name=filename,
                            caption=send_caption,
                            caption_entities=cur_ents,
                            **t_kw,
                        )

                    await _call_with_floodwait(_do_upload, cancel_event=cancel_event)
                    if transfer is not None:
                        transfer.total_uploaded_bytes += actual_size
                        transfer.current_bytes = actual_size
                    if caption_overflow:
                        await _send_text_chunks(
                            uploader,
                            target_chat_id,
                            caption_overflow,
                            None,
                            t_kw,
                            cancel_event=cancel_event,
                        )
                    return True
                except BadRequest as e:
                    err_str = str(e)
                    if "ENTITY_TEXT_INVALID" in err_str and entity_pass == 0:
                        cur_ents = None
                        continue
                    if "MEDIA_CAPTION_TOO_LONG" in err_str and entity_pass == 0 and send_caption:
                        parts = _split_text_chunks(send_caption, BOT_MAX_CAPTION_LEN - 64)
                        send_caption = parts[0]
                        caption_overflow = "\n".join(parts[1:] + ([caption_overflow] if caption_overflow else []))
                        cur_ents = None
                        continue
                    raise
        finally:
            if thumb_path:
                cleanup_download(thumb_path)
            if media_path:
                cleanup_download(media_path)
        return False

    # 3. Pure text message (auto-chunked if >4096 chars)
    if raw_text or raw_caption:
        txt = raw_text or raw_caption
        ents = (raw_text_entities if raw_text else raw_caption_entities) or None
        if transfer is not None:
            transfer.stage = "sending_text"
            transfer.file_name = (txt.splitlines()[0][:44] if txt else "Text Message")
            transfer.media_type = "Text"
            transfer.total_bytes = 0
            if on_progress is not None:
                on_progress(False)
        return await _send_text_chunks(
            upload_bot, target_chat_id, txt, ents, t_kw, cancel_event=cancel_event
        )

    return False


async def _clone_media_group(
    user_client: Client,
    upload_bot: Client,
    group_msgs: list[Message],
    target_chat_id: int,
    target_is_forum: bool,
    target_topic_id: Optional[int],
    is_premium: bool = False,
    userbot_can_post: bool = False,
    cancel_event: Optional[asyncio.Event] = None,
    transfer: Optional[TransferStatus] = None,
    on_progress: Optional[Callable[[bool], None]] = None,
    source_chat_id: Optional[int] = None,
    failed_items_out: Optional[list[tuple[Message, str]]] = None,
) -> int:
    """Download and upload a Telegram media album into the exact target topic."""
    t_kw = _thread_kwargs(target_is_forum, target_topic_id)
    batches = _partition_media_group_batches(group_msgs)
    total_sent = 0

    for batch in batches:
        if len(batch) == 1 or not all(
            getattr(m, "photo", None)
            or getattr(m, "video", None)
            or getattr(m, "document", None)
            or getattr(m, "audio", None)
            for m in batch
        ):
            for m in batch:
                reason_buf: list[str] = []
                try:
                    ok = await _clone_single_message(
                        user_client,
                        upload_bot,
                        m,
                        target_chat_id,
                        target_is_forum,
                        target_topic_id,
                        is_premium,
                        userbot_can_post=userbot_can_post,
                        cancel_event=cancel_event,
                        transfer=transfer,
                        on_progress=on_progress,
                        source_chat_id=source_chat_id,
                        failure_reason_out=reason_buf,
                    )
                    if ok:
                        total_sent += 1
                    elif failed_items_out is not None and reason_buf:
                        failed_items_out.append((m, reason_buf[0]))
                except asyncio.CancelledError:
                    raise
                except Exception as item_err:
                    LOGGER(__name__).error(f"Album single-item fallback failed for msg {m.id}: {item_err}")
                    if failed_items_out is not None:
                        failed_items_out.append((m, str(item_err)))
            continue

        valid_media = []
        item_meta: list[tuple[Message, str, str, Optional[list]]] = []
        overflow_captions: list[str] = []
        temp_paths: list[str] = []

        batch_bytes = 0
        try:
            for pos, msg in enumerate(batch, start=1):
                filename = get_file_name(msg.id, msg)
                dl_path = get_download_path(f"clone_grp_{msg.chat.id}_{msg.id}", filename)
                if transfer is not None:
                    transfer.msg_id = int(getattr(msg, "id", 0) or 0)
                    transfer.file_name = filename
                    transfer.media_type = _detect_media_label(msg)
                    transfer.album_pos = pos
                    transfer.album_total = len(batch)
                    transfer.detail_note = f"Downloading album item {pos}/{len(batch)}"
                dl_cb = _make_transfer_progress_cb(
                    transfer, "album_downloading", on_progress, cancel_event=cancel_event, stop_client=user_client
                )
                try:
                    path, msg = await _download_message_media_with_refresh(
                        user_client,
                        msg,
                        dl_path,
                        dl_cb,
                        source_chat_id=source_chat_id,
                        cancel_event=cancel_event,
                        transfer=transfer,
                        on_progress=on_progress,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as dl_err:
                    LOGGER(__name__).error(f"Album item download failed for msg {msg.id}: {dl_err}")
                    if failed_items_out is not None:
                        failed_items_out.append((msg, str(dl_err)))
                    continue
                if not path or not os.path.exists(path) or os.path.getsize(path) == 0:
                    if failed_items_out is not None:
                        failed_items_out.append((msg, "Empty or failed media download"))
                    continue
                fsize = os.path.getsize(path)
                batch_bytes += fsize
                if transfer is not None:
                    transfer.total_downloaded_bytes += fsize
                temp_paths.append(path)

                cap, ents = get_raw_text(
                    getattr(msg, "caption", None), getattr(msg, "caption_entities", None)
                )
                send_cap = cap
                send_ents = ents or None
                if send_cap and len(send_cap) > BOT_MAX_CAPTION_LEN:
                    parts = _split_text_chunks(send_cap, BOT_MAX_CAPTION_LEN)
                    send_cap = parts[0]
                    overflow_captions.append("\n".join(parts[1:]))
                    send_ents = None

                item_meta.append((msg, path, filename, send_ents))
                if getattr(msg, "photo", None):
                    valid_media.append(InputMediaPhoto(media=path, caption=send_cap, caption_entities=send_ents))
                elif getattr(msg, "video", None):
                    valid_media.append(InputMediaVideo(media=path, caption=send_cap, caption_entities=send_ents))
                elif getattr(msg, "document", None):
                    valid_media.append(InputMediaDocument(media=path, caption=send_cap, caption_entities=send_ents))
                elif getattr(msg, "audio", None):
                    valid_media.append(InputMediaAudio(media=path, caption=send_cap, caption_entities=send_ents))

            if not valid_media:
                continue

            if len(valid_media) == 1:
                only_msg = item_meta[0][0]
                ok = await _clone_single_message(
                    user_client,
                    upload_bot,
                    only_msg,
                    target_chat_id,
                    target_is_forum,
                    target_topic_id,
                    is_premium,
                    userbot_can_post=userbot_can_post,
                    cancel_event=cancel_event,
                    transfer=transfer,
                    on_progress=on_progress,
                    source_chat_id=source_chat_id,
                )
                if ok:
                    total_sent += 1
                continue

            sent_group = False
            if transfer is not None:
                transfer.stage = "album_uploading"
                transfer.file_name = f"Album ({len(valid_media)} items)"
                transfer.media_type = "Media Group"
                transfer.total_bytes = batch_bytes
                transfer.current_bytes = 0
                transfer.detail_note = f"Uploading {len(valid_media)} album items together"
                if on_progress is not None:
                    on_progress(True)
            try:
                for entity_pass in range(2):
                    try:
                        await _call_with_floodwait(
                            lambda: upload_bot.send_media_group(
                                chat_id=target_chat_id,
                                media=valid_media,
                                **t_kw,
                            ),
                            cancel_event=cancel_event,
                        )
                        total_sent += len(valid_media)
                        if transfer is not None:
                            transfer.total_uploaded_bytes += batch_bytes
                            transfer.current_bytes = batch_bytes
                        sent_group = True
                        break
                    except BadRequest as e:
                        if "ENTITY_TEXT_INVALID" in str(e) and entity_pass == 0:
                            for item in valid_media:
                                item.caption_entities = None
                            continue
                        raise
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOGGER(__name__).warning(f"Album send failed, falling back to individual uploads: {e}")

            if sent_group:
                for extra_txt in overflow_captions:
                    await _send_text_chunks(
                        upload_bot, target_chat_id, extra_txt, None, t_kw, cancel_event=cancel_event
                    )
            else:
                for (orig_msg, path, filename, send_ents), item in zip(item_meta, valid_media):
                    try:
                        async def _send_ind(im=item, fn=filename, se=send_ents):
                            if isinstance(im, InputMediaPhoto):
                                return await upload_bot.send_photo(
                                    target_chat_id, im.media, caption=im.caption, caption_entities=se, **t_kw
                                )
                            if isinstance(im, InputMediaVideo):
                                return await upload_bot.send_video(
                                    target_chat_id, im.media, caption=im.caption, caption_entities=se, **t_kw
                                )
                            if isinstance(im, InputMediaDocument):
                                return await upload_bot.send_document(
                                    target_chat_id,
                                    im.media,
                                    file_name=fn,
                                    caption=im.caption,
                                    caption_entities=se,
                                    **t_kw,
                                )
                            if isinstance(im, InputMediaAudio):
                                return await upload_bot.send_audio(
                                    target_chat_id, im.media, caption=im.caption, caption_entities=se, **t_kw
                                )
                            return None

                        await _call_with_floodwait(_send_ind, cancel_event=cancel_event)
                        total_sent += 1
                    except asyncio.CancelledError:
                        raise
                    except Exception as ind_err:
                        LOGGER(__name__).error(
                            f"Individual album item upload failed for msg {orig_msg.id}: {ind_err}"
                        )
                        if failed_items_out is not None:
                            failed_items_out.append((orig_msg, str(ind_err)))
                for extra_txt in overflow_captions:
                    await _send_text_chunks(
                        upload_bot, target_chat_id, extra_txt, None, t_kw, cancel_event=cancel_event
                    )
        finally:
            for p in temp_paths:
                cleanup_download(p)

    return total_sent


async def _sync_chat_metadata(
    session: CloneSession,
    upload_bot: Client,
    user_client: Client,
) -> list[str]:
    """Clone group/channel Name, Bio/Description, and Profile Photo (DP)."""
    cloned: list[str] = []
    report = session.target_report
    if not report or not report.can_change_info:
        return cloned

    target_id = session.target_chat_id
    clients = [upload_bot, user_client]
    service_msgs_to_delete: list[int] = []

    # 1. Clone Chat Name / Title
    if session.source_title:
        for client in clients:
            try:
                res = await client.set_chat_title(target_id, session.source_title)
                if getattr(res, "id", None):
                    service_msgs_to_delete.append(res.id)
                cloned.append("Name")
                session.target_title = session.source_title
                break
            except ChatNotModified:
                cloned.append("Name")
                break
            except Exception as e:
                LOGGER(__name__).debug(f"set_chat_title with {client.name}: {e}")

    # 2. Clone Chat Bio / Description
    if session.source_description is not None:
        for client in clients:
            try:
                await client.set_chat_description(target_id, session.source_description)
                cloned.append("Bio")
                break
            except ChatNotModified:
                cloned.append("Bio")
                break
            except Exception as e:
                LOGGER(__name__).debug(f"set_chat_description with {client.name}: {e}")

    # 3. Clone Profile Photo (DP)
    if session.source_has_photo and session.source_photo_file_id:
        dp_path = None
        try:
            dp_target = get_download_path(f"clone_dp_{session.source_chat_id}", "chat_dp.jpg")
            photo_fid = session.source_photo_file_id
            try:
                dp_path = await user_client.download_media(photo_fid, file_name=dp_target)
            except Exception as dp_err:
                if _is_file_reference_expired(dp_err):
                    fresh_chat = await user_client.get_chat(session.source_chat_id)
                    fresh_fid = getattr(getattr(fresh_chat, "photo", None), "big_file_id", None)
                    if fresh_fid:
                        session.source_photo_file_id = fresh_fid
                        dp_path = await user_client.download_media(fresh_fid, file_name=dp_target)
                    else:
                        raise
                else:
                    raise
            if dp_path and os.path.exists(dp_path):
                for client in clients:
                    try:
                        res = await client.set_chat_photo(target_id, photo=dp_path)
                        if getattr(res, "id", None):
                            service_msgs_to_delete.append(res.id)
                        cloned.append("DP")
                        break
                    except Exception as e:
                        LOGGER(__name__).debug(f"set_chat_photo with {client.name}: {e}")
        except Exception as e:
            LOGGER(__name__).warning(f"Failed to download/clone DP: {e}")
        finally:
            if dp_path:
                cleanup_download(dp_path)

    # 4. Clean up "Title / Photo changed" service messages if Delete Messages is enabled
    if report.can_delete_messages and service_msgs_to_delete:
        try:
            await upload_bot.delete_messages(target_id, service_msgs_to_delete)
        except Exception:
            pass

    return cloned


async def _execute_clone_job(
    session: CloneSession,
    status_msg: Message,
    pool: ClientPool,
    get_semaphore: Callable[[], Optional[asyncio.Semaphore]],
) -> None:
    """Run the full Meta + Topics + Exact-Topic Files cloning pipeline."""
    start_time = time()
    upload_entry = pool.get_upload_bot(session.upload_bot_idx or 0)
    user_entry = pool.get_userbot(session.userbot_idx or 0)
    if not upload_entry or not user_entry:
        await _safe_edit(status_msg, "**❌ Clone aborted:** Selected bot or userbot is unavailable.")
        CLONE_SESSIONS.pop(session.user_id, None)
        return

    upload_bot = upload_entry.client
    user_client = user_entry.client
    cancel_markup = _to_markup([[("Cancel Clone", "clone:stop")]])

    # Determine selected topics (or single virtual bucket for non-forum chats)
    if session.source_is_forum:
        selected_topics = [
            t for t in session.source_topics if t.topic_id in session.selected_topic_ids
        ]
        if not selected_topics:
            selected_topics = list(session.source_topics)
    else:
        selected_topics = [TopicInfo(topic_id=0, title=session.source_title or "All Messages")]

    progress_list = [TopicProgress(topic_id=t.topic_id, title=t.title) for t in selected_topics]
    progress_by_id = {tp.topic_id: tp for tp in progress_list}

    meta_done = False
    meta_status = "Cloning Name, Bio & DP..."
    topics_created = 0
    total_topics = len(selected_topics)
    last_edit_ts = 0.0
    edit_lock = asyncio.Lock()
    pending_ui_task: Optional[asyncio.Task] = None
    transfer = TransferStatus(stage="initializing", detail_note="Preparing clone pipeline...")

    async def refresh_ui(force: bool = False):
        nonlocal last_edit_ts
        now = time()
        if not force and (now - last_edit_ts) < 2.5:
            return
        if edit_lock.locked() and not force:
            return
        async with edit_lock:
            now = time()
            if not force and (now - last_edit_ts) < 2.5:
                return
            last_edit_ts = now
            pct = calculate_clone_percent(meta_done, topics_created, total_topics, progress_list)
            text = format_clone_progress_text(
                session.target_title or str(session.target_chat_id),
                pct,
                meta_status,
                progress_list,
                transfer=transfer,
                elapsed_seconds=now - start_time,
                source_title=session.source_title or str(session.source_chat_id),
            )
            await _safe_edit(status_msg, text, reply_markup=cancel_markup)

    def schedule_ui_refresh(force: bool = False):
        nonlocal pending_ui_task
        if pending_ui_task is not None and not pending_ui_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            pending_ui_task = loop.create_task(refresh_ui(force=force))
        except RuntimeError:
            pass

    cloned_meta_items: list[str] = []
    cancelled = False

    try:
        await refresh_ui(force=True)

        # Phase 1: Sync Name, Bio & DP
        transfer.stage = "metadata"
        transfer.detail_note = "Copying group title, description & profile photo"
        await refresh_ui(force=True)
        cloned_meta_items = await _sync_chat_metadata(session, upload_bot, user_client)
        meta_done = True
        meta_status = (
            f"Cloned {', '.join(cloned_meta_items)}"
            if cloned_meta_items
            else "Skipped (Change Group Info OFF)"
        )
        await refresh_ui(force=True)

        if session.cancel_event.is_set():
            cancelled = True
            raise asyncio.CancelledError()

        # Phase 2: Map / Create Forum Topics in Target Forum
        topic_map: dict[int, Optional[int]] = {}
        existing_target_by_name: dict[str, int] = {}
        reused_source_topic_ids: set[int] = set()

        if session.source_is_forum and session.target_is_forum:
            for listing_client in (user_client, upload_bot):
                try:
                    existing_topics = await _fetch_forum_topics(listing_client, session.target_chat_id)
                    if existing_topics:
                        for et in existing_topics:
                            existing_target_by_name[_normalize_topic_title(et.title)] = et.topic_id
                        break
                except Exception as e:
                    LOGGER(__name__).debug(
                        f"Could not list existing target topics with {getattr(listing_client, 'name', listing_client)}: {e}"
                    )

            for t_idx, t in enumerate(selected_topics, start=1):
                if session.cancel_event.is_set():
                    cancelled = True
                    raise asyncio.CancelledError()

                transfer.stage = "creating_topics"
                transfer.topic_title = t.title
                transfer.item_index = t_idx
                transfer.item_total = len(selected_topics)
                transfer.file_name = ""
                transfer.media_type = ""
                transfer.detail_note = f"Mapping topic {t_idx}/{len(selected_topics)}"

                if t.topic_id == 1:
                    topic_map[1] = 1
                    reused_source_topic_ids.add(1)
                    topics_created += 1
                    continue

                norm_title = _normalize_topic_title(t.title)
                existing_id = existing_target_by_name.get(norm_title)
                if existing_id:
                    topic_map[t.topic_id] = existing_id
                    reused_source_topic_ids.add(t.topic_id)
                    transfer.detail_note = f"Found existing target topic #{t.title} · will sync missing files"
                else:
                    created_id = await _create_target_topic(
                        upload_bot, user_client, session.target_chat_id, t
                    )
                    topic_map[t.topic_id] = created_id
                    if created_id is not None:
                        existing_target_by_name[norm_title] = created_id
                    await asyncio.sleep(0.6)
                topics_created += 1
                await refresh_ui()
        else:
            for t in selected_topics:
                topic_map[t.topic_id] = None
                reused_source_topic_ids.add(t.topic_id)
                topics_created += 1

        await refresh_ui(force=True)

        # Phase 3: Clone Messages & Files into Exact Topics (with Target Sync Analysis)
        semaphore = get_semaphore()
        history_index_cache: dict[str, dict[int, list[int]]] = {}
        target_history_index_cache: dict[str, dict[int, list[int]]] = {}
        userbot_can_post = bool(session.target_report and session.target_report.userbot_is_admin)

        for topic in selected_topics:
            if session.cancel_event.is_set():
                cancelled = True
                raise asyncio.CancelledError()

            tp = progress_by_id[topic.topic_id]
            tp.status = "running"
            target_tid = topic_map.get(topic.topic_id)
            await refresh_ui(force=True)

            # Never silently dump a non-General topic's messages into General if topic creation failed
            if session.source_is_forum and session.target_is_forum and topic.topic_id != 1 and target_tid is None:
                LOGGER(__name__).error(
                    f"Skipping topic '{topic.title}' (id={topic.topic_id}): could not create target topic"
                )
                tp.failed_count += 1
                tp.status = "failed"
                await refresh_ui(force=True)
                continue

            transfer.stage = "scanning"
            transfer.topic_title = topic.title
            transfer.msg_id = 0
            transfer.item_index = 0
            transfer.item_total = 0
            transfer.file_name = ""
            transfer.media_type = ""
            transfer.current_bytes = 0
            transfer.total_bytes = 0
            transfer.detail_note = f"Collecting all message IDs in #{topic.title}"
            await refresh_ui(force=True)

            msg_ids = await _collect_topic_message_ids(
                user_client,
                session.source_chat_id,
                topic.topic_id,
                session.source_is_forum,
                history_index_cache=history_index_cache,
                cancel_event=session.cancel_event,
            )

            if not msg_ids:
                tp.status = "empty"
                await refresh_ui(force=True)
                continue

            full_messages = await _fetch_messages_by_ids(
                user_client,
                session.source_chat_id,
                msg_ids,
                cancel_event=session.cancel_event,
            )
            batch_fetched_at = time()
            clonable = [m for m in full_messages if not is_service_or_empty_message(m)]
            tp.skipped_count += len(full_messages) - len(clonable)

            if not clonable:
                tp.status = "empty"
                await refresh_ui(force=True)
                continue

            tp.total_items = len(clonable)

            # Smart Topic Sync (Zero-Reupload Exact Sequence):
            # Keep the intact ordered prefix untouched, delete only stray duplicates,
            # upload truly missing files from source, and reorder out-of-order existing
            # target files via server-side forward without sender name + delete old copy.
            sync_actions: list[TopicSyncAction] = [
                TopicSyncAction(action="upload", source_msg=m) for m in clonable
            ]
            if topic.topic_id in reused_source_topic_ids:
                transfer.stage = "analyzing"
                transfer.topic_title = topic.title
                transfer.item_index = 0
                transfer.item_total = tp.total_items
                transfer.detail_note = (
                    f"Target topic #{topic.title} already exists · verifying sequence & missing files..."
                )
                await refresh_ui(force=True)

                existing_target_msgs = await _collect_existing_target_messages(
                    user_client,
                    session.target_chat_id,
                    target_tid,
                    session.target_is_forum,
                    history_index_cache=target_history_index_cache,
                    cancel_event=session.cancel_event,
                )
                if existing_target_msgs:
                    sync_plan = _plan_ordered_topic_sync(clonable, existing_target_msgs)
                    can_delete_target = bool(
                        session.target_report and session.target_report.can_delete_messages
                    )

                    if not sync_plan.delete_target_ids:
                        sync_actions = sync_plan.actions
                        tp.already_present_count += sync_plan.already_present_count
                        LOGGER(__name__).info(
                            f"Exact-sequence sync for topic '{topic.title}': "
                            f"{sync_plan.already_present_count} already in order, "
                            f"{len(sync_plan.missing_messages)} missing to upload."
                        )
                        transfer.detail_note = (
                            f"Exact sequence verified: {sync_plan.already_present_count} already in order · "
                            f"{len(sync_plan.missing_messages)} missing to upload"
                        )
                        await refresh_ui(force=True)
                    elif can_delete_target:
                        stray_ok = True
                        if sync_plan.stray_delete_target_ids:
                            transfer.detail_note = (
                                f"Removing {len(sync_plan.stray_delete_target_ids)} stray duplicate msg(s) from target..."
                            )
                            await refresh_ui(force=True)
                            stray_ok = await _delete_target_messages(
                                upload_bot,
                                user_client,
                                session.target_chat_id,
                                sync_plan.stray_delete_target_ids,
                                cancel_event=session.cancel_event,
                            )
                        if stray_ok:
                            sync_actions = sync_plan.actions
                            tp.already_present_count += sync_plan.already_present_count
                            LOGGER(__name__).info(
                                f"Zero-reupload exact-sequence sync for topic '{topic.title}': "
                                f"{sync_plan.already_present_count} kept in order, "
                                f"{len(sync_plan.missing_messages)} missing to upload, "
                                f"{sync_plan.repost_count} to reorder in-target without sender name, "
                                f"{len(sync_plan.stray_delete_target_ids)} stray duplicate(s) removed."
                            )
                            transfer.detail_note = (
                                f"Sequence plan: {sync_plan.already_present_count} in order · "
                                f"{len(sync_plan.missing_messages)} to upload · "
                                f"{sync_plan.repost_count} to forward in-target (no re-upload)"
                            )
                            await refresh_ui(force=True)
                        else:
                            missing_only, already_present_cnt = _filter_missing_topic_messages(
                                clonable, existing_target_msgs
                            )
                            sync_actions = [
                                TopicSyncAction(action="upload", source_msg=m) for m in missing_only
                            ]
                            tp.already_present_count += already_present_cnt
                            transfer.detail_note = (
                                f"Sync analysis (delete failed): {already_present_cnt} already in target · "
                                f"{len(missing_only)} missing to upload"
                            )
                            await refresh_ui(force=True)
                    else:
                        missing_only, already_present_cnt = _filter_missing_topic_messages(
                            clonable, existing_target_msgs
                        )
                        sync_actions = [
                            TopicSyncAction(action="upload", source_msg=m) for m in missing_only
                        ]
                        tp.already_present_count += already_present_cnt
                        LOGGER(__name__).warning(
                            f"Topic '{topic.title}' has {len(sync_plan.delete_target_ids)} out-of-order/duplicate "
                            f"target msg(s), but Delete Messages is OFF; skipping {already_present_cnt} existing items."
                        )
                        transfer.detail_note = (
                            f"Dedup sync (enable Delete Messages to reorder without re-upload): "
                            f"{already_present_cnt} already in target · {len(missing_only)} missing"
                        )
                        await refresh_ui(force=True)
                else:
                    transfer.detail_note = (
                        f"Target topic #{topic.title} is empty · uploading all {len(clonable)} item(s) in order"
                    )
                    await refresh_ui(force=True)

            if not sync_actions:
                tp.status = "done" if (tp.already_present_count > 0 or tp.reordered_count > 0) else "empty"
                await refresh_ui(force=True)
                continue

            processed_groups: set[str] = set()
            idx = 0

            while idx < len(sync_actions):
                if session.cancel_event.is_set():
                    cancelled = True
                    raise asyncio.CancelledError()

                # Proactively refresh upcoming upload message file_references during multi-hour topics
                if time() - batch_fetched_at >= FILE_REFERENCE_REFRESH_SECONDS:
                    refresh_end = min(len(sync_actions), idx + 60)
                    upcoming_ids = [
                        getattr(a.source_msg, "id", 0)
                        for a in sync_actions[idx:refresh_end]
                        if a.action == "upload" and getattr(a.source_msg, "id", 0)
                    ]
                    if upcoming_ids:
                        transfer.detail_note = (
                            f"Refreshing Telegram file references for next {len(upcoming_ids)} items..."
                        )
                        await refresh_ui(force=True)
                        refreshed_msgs = await _fetch_messages_by_ids(
                            user_client,
                            session.source_chat_id,
                            upcoming_ids,
                            cancel_event=session.cancel_event,
                        )
                        refreshed_by_id = {m.id: m for m in refreshed_msgs if getattr(m, "id", None)}
                        for pos in range(idx, refresh_end):
                            mid = getattr(sync_actions[pos].source_msg, "id", None)
                            if mid in refreshed_by_id:
                                sync_actions[pos].source_msg = refreshed_by_id[mid]
                    batch_fetched_at = time()

                current_action = sync_actions[idx]
                msg = current_action.source_msg
                mgid = getattr(msg, "media_group_id", None)

                # Skip interleaved album items that were already processed with their group
                if mgid and mgid in processed_groups:
                    idx += 1
                    continue

                if mgid:
                    processed_groups.add(mgid)
                    album_actions = [
                        a for a in sync_actions[idx:]
                        if getattr(a.source_msg, "media_group_id", None) == mgid
                    ]
                    while idx < len(sync_actions) and getattr(sync_actions[idx].source_msg, "media_group_id", None) == mgid:
                        idx += 1
                else:
                    album_actions = None
                    idx += 1

                transfer.topic_title = topic.title
                transfer.item_index = min(
                    tp.uploaded_count
                    + tp.reordered_count
                    + tp.already_present_count
                    + tp.skipped_count
                    + tp.failed_count
                    + 1,
                    tp.total_items,
                )
                transfer.item_total = tp.total_items

                async def _transfer():
                    if album_actions is not None:
                        album_msgs = [a.source_msg for a in album_actions]
                        all_repost = all(a.action == "repost" and a.target_msg_ids for a in album_actions)
                        old_album_ids = [tid for a in album_actions for tid in a.target_msg_ids]

                        if all_repost and old_album_ids:
                            album_main_ids = [a.target_msg_ids[0] for a in album_actions]
                            extra_cont_ids = [
                                cid for a in album_actions for cid in a.target_msg_ids[1:]
                            ]
                            transfer.stage = "reordering"
                            transfer.msg_id = album_main_ids[0]
                            transfer.media_type = "Media Album"
                            transfer.file_name = f"Album ({len(album_actions)} items)"
                            transfer.current_bytes = 0
                            transfer.total_bytes = 0
                            transfer.speed_bps = 0.0
                            transfer.eta_seconds = 0
                            transfer.detail_note = (
                                "Forwarding existing album without sender name (0 download / 0 upload) & removing old copy..."
                            )
                            await refresh_ui(force=True)

                            reposted = await _repost_target_messages_without_sender(
                                upload_bot,
                                user_client,
                                session.target_chat_id,
                                album_main_ids,
                                session.target_is_forum,
                                target_tid,
                                userbot_can_post=userbot_can_post,
                                is_album=True,
                                cancel_event=session.cancel_event,
                            )
                            if reposted and extra_cont_ids:
                                reposted = await _repost_target_messages_without_sender(
                                    upload_bot,
                                    user_client,
                                    session.target_chat_id,
                                    extra_cont_ids,
                                    session.target_is_forum,
                                    target_tid,
                                    userbot_can_post=userbot_can_post,
                                    is_album=False,
                                    cancel_event=session.cancel_event,
                                )
                            if reposted:
                                await _delete_target_messages(
                                    upload_bot,
                                    user_client,
                                    session.target_chat_id,
                                    old_album_ids,
                                    cancel_event=session.cancel_event,
                                )
                                tp.reordered_count += len(album_actions)
                                return

                        album_failed: list[tuple[Message, str]] = []
                        sent_cnt = await _clone_media_group(
                            user_client,
                            upload_bot,
                            album_msgs,
                            session.target_chat_id,
                            session.target_is_forum,
                            target_tid,
                            is_premium=user_entry.is_premium,
                            userbot_can_post=userbot_can_post,
                            cancel_event=session.cancel_event,
                            transfer=transfer,
                            on_progress=schedule_ui_refresh,
                            source_chat_id=session.source_chat_id,
                            failed_items_out=album_failed,
                        )
                        if sent_cnt > 0 and old_album_ids:
                            await _delete_target_messages(
                                upload_bot,
                                user_client,
                                session.target_chat_id,
                                old_album_ids,
                                cancel_event=session.cancel_event,
                            )
                        tp.uploaded_count += sent_cnt
                        missed = len(album_msgs) - sent_cnt
                        if missed > 0:
                            tp.failed_count += missed
                            if album_failed:
                                for f_msg, f_reason in album_failed:
                                    _record_failed_file(
                                        transfer,
                                        topic.title,
                                        f_msg,
                                        session.source_chat_id,
                                        source_username=session.source_username,
                                        topic_id=topic.topic_id,
                                        source_is_forum=session.source_is_forum,
                                        reason=f_reason,
                                    )
                            else:
                                for f_msg in album_msgs[:missed]:
                                    _record_failed_file(
                                        transfer,
                                        topic.title,
                                        f_msg,
                                        session.source_chat_id,
                                        source_username=session.source_username,
                                        topic_id=topic.topic_id,
                                        source_is_forum=session.source_is_forum,
                                        reason="Album item failed to upload",
                                    )
                    else:
                        if current_action.action == "repost" and current_action.target_msg_ids:
                            transfer.stage = "reordering"
                            transfer.msg_id = current_action.target_msg_ids[0]
                            transfer.media_type = _detect_media_label(msg)
                            fname = ""
                            for attr in ("video", "document", "audio", "animation"):
                                media_obj = getattr(msg, attr, None)
                                if media_obj and getattr(media_obj, "file_name", None):
                                    fname = str(media_obj.file_name)
                                    break
                            transfer.file_name = fname or f"Message #{getattr(msg, 'id', 0)}"
                            transfer.current_bytes = 0
                            transfer.total_bytes = 0
                            transfer.speed_bps = 0.0
                            transfer.eta_seconds = 0
                            transfer.detail_note = (
                                "Forwarding existing target file without sender name (0 download / 0 upload) & removing old copy..."
                            )
                            await refresh_ui(force=True)

                            reposted = await _repost_target_messages_without_sender(
                                upload_bot,
                                user_client,
                                session.target_chat_id,
                                current_action.target_msg_ids,
                                session.target_is_forum,
                                target_tid,
                                userbot_can_post=userbot_can_post,
                                is_album=False,
                                cancel_event=session.cancel_event,
                            )
                            if reposted:
                                await _delete_target_messages(
                                    upload_bot,
                                    user_client,
                                    session.target_chat_id,
                                    current_action.target_msg_ids,
                                    cancel_event=session.cancel_event,
                                )
                                tp.reordered_count += 1
                                return

                        single_fail_reasons: list[str] = []
                        ok = await _clone_single_message(
                            user_client,
                            upload_bot,
                            msg,
                            session.target_chat_id,
                            session.target_is_forum,
                            target_tid,
                            user_entry.is_premium,
                            userbot_can_post=userbot_can_post,
                            cancel_event=session.cancel_event,
                            transfer=transfer,
                            on_progress=schedule_ui_refresh,
                            source_chat_id=session.source_chat_id,
                            failure_reason_out=single_fail_reasons,
                        )
                        if ok:
                            if current_action.target_msg_ids:
                                await _delete_target_messages(
                                    upload_bot,
                                    user_client,
                                    session.target_chat_id,
                                    current_action.target_msg_ids,
                                    cancel_event=session.cancel_event,
                                )
                            tp.uploaded_count += 1
                        elif single_fail_reasons:
                            tp.failed_count += 1
                            _record_failed_file(
                                transfer,
                                topic.title,
                                msg,
                                session.source_chat_id,
                                source_username=session.source_username,
                                topic_id=topic.topic_id,
                                source_is_forum=session.source_is_forum,
                                reason=single_fail_reasons[0],
                            )
                        else:
                            tp.skipped_count += 1

                try:
                    if semaphore:
                        async with semaphore:
                            await _transfer()
                    else:
                        await _transfer()
                except asyncio.CancelledError:
                    cancelled = True
                    raise
                except Exception as e:
                    LOGGER(__name__).error(
                        f"Clone failed on topic '{topic.title}' msg {msg.id}: {e}"
                    )
                    failed_group = [a.source_msg for a in album_actions] if album_actions is not None else [msg]
                    tp.failed_count += len(failed_group)
                    for f_msg in failed_group:
                        _record_failed_file(
                            transfer,
                            topic.title,
                            f_msg,
                            session.source_chat_id,
                            source_username=session.source_username,
                            topic_id=topic.topic_id,
                            source_is_forum=session.source_is_forum,
                            reason=e,
                        )

                await refresh_ui()
                if PyroConf.CLONE_DELAY > 0:
                    await asyncio.sleep(PyroConf.CLONE_DELAY)

            if (
                tp.uploaded_count == 0
                and tp.already_present_count == 0
                and tp.reordered_count == 0
                and tp.failed_count == 0
            ):
                tp.status = "empty"
            elif tp.failed_count > 0:
                tp.status = "failed"
            else:
                tp.status = "done"
            await refresh_ui(force=True)

    except asyncio.CancelledError:
        cancelled = True
    except Exception as e:
        LOGGER(__name__).error(f"Unexpected error in /clonechat execution: {e}")
        await _safe_edit(
            status_msg,
            f"**❌ Clone stopped due to an error:**\n`{e}`\n\nCheck `/logs` for details.",
        )
        CLONE_SESSIONS.pop(session.user_id, None)
        return

    elapsed = time() - start_time
    if pending_ui_task is not None and not pending_ui_task.done():
        pending_ui_task.cancel()
    summary = format_completion_summary(
        source_title=session.source_title or str(session.source_chat_id),
        target_title=session.target_title or str(session.target_chat_id),
        cloned_meta_items=cloned_meta_items,
        topic_progress=progress_list,
        elapsed_seconds=elapsed,
        cancelled=cancelled,
        total_downloaded_bytes=transfer.total_downloaded_bytes,
        total_uploaded_bytes=transfer.total_uploaded_bytes,
        failed_files=transfer.failed_files,
    )
    await _safe_edit(status_msg, summary, reply_markup=None)

    # If more than 15 files failed, send follow-up message(s) so zero failed source links are lost
    if len(transfer.failed_files) > 15:
        extra_entries = transfer.failed_files[15:]
        header_line = f"**❌ Remaining Failed Files ({len(extra_entries)})**"
        chunk_lines = [header_line]
        for entry in extra_entries:
            line = _format_failed_file_line(entry)
            if len("\n".join(chunk_lines + [line])) > BOT_MAX_TEXT_LEN - 64:
                try:
                    await status_msg.reply(
                        "\n".join(chunk_lines), **link_preview_kwargs(True)
                    )
                except Exception as reply_err:
                    LOGGER(__name__).debug(f"Failed to send overflow failed-file links: {reply_err}")
                chunk_lines = [header_line, line]
            else:
                chunk_lines.append(line)
        if len(chunk_lines) > 1:
            try:
                await status_msg.reply(
                    "\n".join(chunk_lines), **link_preview_kwargs(True)
                )
            except Exception as reply_err:
                LOGGER(__name__).debug(f"Failed to send overflow failed-file links: {reply_err}")

    CLONE_SESSIONS.pop(session.user_id, None)


def _format_preflight_summary(session: CloneSession, pool: ClientPool) -> str:
    upload_entry = pool.get_upload_bot(session.upload_bot_idx or 0)
    user_entry = pool.get_userbot(session.userbot_idx or 0)
    report = session.target_report

    if session.source_is_forum:
        chosen = [t.title for t in session.source_topics if t.topic_id in session.selected_topic_ids]
        topic_line = ", ".join(chosen[:8]) + (f" (+{len(chosen) - 8} more)" if len(chosen) > 8 else "")
        src_kind = f"Forum ({len(chosen)}/{len(session.source_topics)} topics)"
    else:
        topic_line = "All Messages"
        src_kind = "Channel / Group"

    def _flag(val: bool) -> str:
        return "ON" if val else "OFF"

    lines = [
        "**Preparing Chat Clone...**",
        f"Source: `{session.source_title}` ({src_kind})",
        f"Target: `{session.target_title}`",
        f"Topics: `{topic_line}`",
        f"Upload Bot: `{upload_entry.label if upload_entry else 'Primary'}`",
        f"Userbot: `{user_entry.label if user_entry else 'Account 1'}`",
        "",
        "**Target Admin Permissions:**",
        f"• Change Group Info: `{_flag(report.can_change_info if report else False)}`",
        f"• Manage Topics: `{_flag(report.can_manage_topics if report else False)}`",
        f"• Post Messages: `{_flag(report.can_post_messages if report else False)}`",
        f"• Delete Messages: `{_flag(report.can_delete_messages if report else False)}`",
    ]

    if report and report.warnings:
        lines.append("")
        lines.append("**Notes:**")
        for w in report.warnings:
            lines.append(f"• {w}")

    return "\n".join(lines)


async def handle_clone_text_input(
    bot: Client,
    message: Message,
    pool: ClientPool,
) -> bool:
    """Process source/target chat link text replies during an active /clonechat session."""
    user_id = message.from_user.id if message.from_user else 0
    session = CLONE_SESSIONS.get(user_id)
    if not session or session.state not in ("AWAITING_SOURCE", "AWAITING_TARGET"):
        return False

    raw_text = (message.text or "").strip()
    if not raw_text:
        return False

    # Step 2: Source Chat Link / ID
    if session.state == "AWAITING_SOURCE":
        try:
            chat_ref = parse_chat_reference(raw_text)
        except ValueError as e:
            await message.reply(
                f"**❌ {e}**\n\nPaste `@username`, `-100id`, or a `t.me` link (e.g. `https://t.me/c/19847261/1`)."
            )
            return True

        user_entry = pool.get_userbot(session.userbot_idx or 0)
        if not user_entry:
            await message.reply("**❌ Selected userbot is not connected.** Run `/clonechat` again.")
            CLONE_SESSIONS.pop(user_id, None)
            return True

        checking = await message.reply("🔍 **Inspecting source chat & topics...**")
        try:
            src_chat = await _resolve_chat_with_peer_warmup(user_entry.client, chat_ref)
        except Exception as e:
            await _safe_edit(
                checking,
                "**❌ Cannot access source chat.**\n"
                f"Make sure `{user_entry.label}` has joined this channel/group.\n\n"
                f"**Details:** `{e}`",
            )
            return True

        if getattr(src_chat, "id", None) is None:
            await _safe_edit(
                checking,
                "**❌ Source chat is not joined by the userbot yet.**\n"
                f"Join this chat with `{user_entry.label}` first, then send its `@username`, `-100id`, or `t.me/c/...` link.",
            )
            return True

        session.source_chat_id = src_chat.id
        session.source_username = (getattr(src_chat, "username", None) or "").strip().lstrip("@")
        session.source_title = getattr(src_chat, "title", None) or getattr(src_chat, "first_name", None) or str(src_chat.id)
        session.source_description = getattr(src_chat, "description", None) or ""
        forum_type = getattr(ChatType, "FORUM", None)
        session.source_is_forum = bool(
            getattr(src_chat, "is_forum", False)
            or (forum_type is not None and getattr(src_chat, "type", None) == forum_type)
        )
        photo = getattr(src_chat, "photo", None)
        session.source_has_photo = bool(photo and getattr(photo, "big_file_id", None))
        session.source_photo_file_id = getattr(photo, "big_file_id", None) if photo else None

        if session.source_is_forum:
            topics = await _fetch_forum_topics(user_entry.client, src_chat.id)
            session.source_topics = topics
            session.selected_topic_ids = set()
            session.topic_page = 0
            session.state = "SELECT_TOPICS"

            kb_rows = build_topic_keyboard_rows(topics, session.selected_topic_ids, 0)
            await _safe_edit(
                checking,
                f"**Topic Selection (Forum)**\n"
                f"Source: `{session.source_title}` ({len(topics)} Topics)\n"
                "Tap topics or **Select All**:",
                reply_markup=_to_markup(kb_rows),
            )
            session.wizard_msg_id = checking.id
            return True

        # Non-forum channel or group -> proceed straight to Target Chat prompt
        session.source_topics = []
        session.selected_topic_ids = set()
        session.state = "AWAITING_TARGET"
        await _prompt_for_target(checking, session, pool)
        session.wizard_msg_id = checking.id
        return True

    # Step 3: Target Group / Forum Link / ID
    if session.state == "AWAITING_TARGET":
        try:
            target_ref = parse_chat_reference(raw_text)
        except ValueError as e:
            await message.reply(f"**❌ {e}**\n\nSend target `@username`, `-100id`, or `t.me` link.")
            return True

        checking = await message.reply("🔍 **Verifying target group admin permissions...**")
        await _validate_and_confirm_target(checking, session, target_ref, pool)
        return True

    return False


async def _prompt_for_target(msg: Message, session: CloneSession, pool: ClientPool) -> None:
    upload_entry = pool.get_upload_bot(session.upload_bot_idx or 0)
    user_entry = pool.get_userbot(session.userbot_idx or 0)
    rows: list[list[tuple[str, str]]] = []
    if PyroConf.FORWARD_CHAT_ID:
        rows.append([(f"Use Configured Chat ({PyroConf.FORWARD_CHAT_ID})", "clone:use_fwd")])
    rows.append([("Cancel", "clone:cancel")])

    await _safe_edit(
        msg,
        "**Send Target Group / Forum Link or ID**\n"
        "Paste `@username`, `-100id` or `t.me` link.\n\n"
        "**Admin Setup Checklist (Target Group):**\n"
        f"Add `{upload_entry.label if upload_entry else 'Upload Bot'}` & `{user_entry.label if user_entry else 'Userbot'}` as Admin with:\n"
        "• `Change Group Info` (Name, Bio & DP)\n"
        "• `Manage Topics` (Forum topics)\n"
        "• `Post Messages` & `Delete Messages`",
        reply_markup=_to_markup(rows),
    )


async def _validate_and_confirm_target(
    status_msg: Message,
    session: CloneSession,
    target_ref,
    pool: ClientPool,
) -> None:
    upload_entry = pool.get_upload_bot(session.upload_bot_idx or 0)
    user_entry = pool.get_userbot(session.userbot_idx or 0)
    if not upload_entry or not user_entry:
        await _safe_edit(status_msg, "**❌ Client session lost.** Run `/clonechat` again.")
        CLONE_SESSIONS.pop(session.user_id, None)
        return

    require_topics = session.source_is_forum and any(
        tid != 1 for tid in session.selected_topic_ids
    )
    report = await check_clone_target_permissions(
        upload_entry.client,
        user_entry.client,
        target_ref,
        require_topics=require_topics,
    )

    if report.error or not report.ok:
        missing_text = "\n".join(f"• {m}" for m in report.missing_required)
        detail = report.error or f"Missing required admin permissions:\n{missing_text}"
        await _safe_edit(
            status_msg,
            f"**❌ Target Group Admin Setup Required**\n\n{detail}\n\n"
            "Enable `Change Group Info`, `Manage Topics`, `Post Messages`, and `Delete Messages` "
            "in Target Group Administrators, then send the Target Link/ID again.",
            reply_markup=_to_markup([[("Cancel", "clone:cancel")]]),
        )
        return

    if report.chat_id == session.source_chat_id:
        await _safe_edit(
            status_msg,
            "**❌ Source and Target cannot be the same chat.**\nSend a different Target Group ID or link.",
            reply_markup=_to_markup([[("Cancel", "clone:cancel")]]),
        )
        return

    session.target_chat_id = report.chat_id
    session.target_title = report.chat_title
    session.target_is_forum = report.is_forum
    session.target_report = report
    session.state = "READY_CONFIRM"

    summary_text = _format_preflight_summary(session, pool)
    await _safe_edit(
        status_msg,
        summary_text,
        reply_markup=_to_markup([
            [("Start Clone ->", "clone:start")],
            [("Cancel", "clone:cancel")],
        ]),
    )


def register_clone_handlers(
    bot: Client,
    pool: ClientPool,
    track_task: Callable,
    get_semaphore: Callable[[], Optional[asyncio.Semaphore]],
) -> None:
    """Register /clonechat command and interactive inline button callbacks on the main bot."""

    @bot.on_message(filters.command("clonechat") & filters.private)
    async def clonechat_command(_, message: Message):
        user_id = message.from_user.id if message.from_user else 0
        if not is_authorized_user(user_id):
            await message.reply("**❌ You are not authorized to use `/clonechat`.**")
            return

        await pool.refresh_registry()

        existing = CLONE_SESSIONS.get(user_id)
        if existing and existing.state == "RUNNING":
            await message.reply(
                "**⚠️ A `/clonechat` job is already running.**\n"
                "Cancel it first using its **Cancel Clone** button or `/killall`."
            )
            return

        session = CloneSession(
            user_id=user_id,
            chat_id=message.chat.id,
            state="SELECT_BOT",
        )
        CLONE_SESSIONS[user_id] = session

        sent = await message.reply(
            "**Select Upload Bot**\nPick a connected bot for uploads:",
            reply_markup=_build_bot_picker_markup(pool, None),
        )
        session.bot_picker_msg_id = sent.id

    @bot.on_callback_query(filters.regex(r"^clone:"))
    async def clonechat_callback(_, query: CallbackQuery):
        user_id = query.from_user.id if query.from_user else 0
        data = query.data or ""
        session = CLONE_SESSIONS.get(user_id)

        if data == "clone:noop":
            await query.answer()
            return

        if data == "clone:cancel":
            if session and session.running_task and not session.running_task.done():
                session.cancel_event.set()
                session.running_task.cancel()
            CLONE_SESSIONS.pop(user_id, None)
            await query.answer("Clone wizard cancelled.")
            await _safe_edit(query.message, "**Cancelled `/clonechat` session.**")
            return

        if data == "clone:stop":
            if session and session.state == "RUNNING":
                session.cancel_event.set()
                if session.running_task and not session.running_task.done():
                    session.running_task.cancel()
                await query.answer("Stopping clone job...")
            else:
                await query.answer("No active clone job.")
            return

        if not session:
            await query.answer("Session expired. Send /clonechat to start again.", show_alert=True)
            return

        # Step 1a: Upload Bot picked
        if data.startswith("clone:bot:"):
            idx = int(data.split(":")[2])
            if not pool.get_upload_bot(idx):
                await query.answer("Upload bot unavailable.", show_alert=True)
                return
            session.upload_bot_idx = idx
            session.state = "SELECT_USER"
            await query.answer("Upload bot selected")
            await _safe_edit(
                query.message,
                "**Select Upload Bot**\nPick a connected bot for uploads:",
                reply_markup=_build_bot_picker_markup(pool, idx),
            )
            user_msg = await query.message.reply(
                "**Select Userbot Account**\nPick account to read source chat:",
                reply_markup=_build_user_picker_markup(pool, None),
            )
            session.user_picker_msg_id = user_msg.id
            return

        # Step 1b: Userbot Account picked
        if data.startswith("clone:user:"):
            idx = int(data.split(":")[2])
            if not pool.get_userbot(idx):
                await query.answer("Userbot unavailable.", show_alert=True)
                return
            session.userbot_idx = idx
            session.state = "AWAITING_SOURCE"
            await query.answer("Userbot account selected")
            await _safe_edit(
                query.message,
                "**Select Userbot Account**\nPick account to read source chat:",
                reply_markup=_build_user_picker_markup(pool, idx),
            )
            await query.message.reply(
                "**Send Source Chat Link / ID**\n"
                "Paste `@username`, `-100id` or `t.me` link",
                reply_markup=_to_markup([[("Cancel", "clone:cancel")]]),
            )
            return

        # Step 2: Topic toggles / Select All / Pagination / Done
        if data.startswith("clone:topic:"):
            tid = int(data.split(":")[2])
            if tid in session.selected_topic_ids:
                session.selected_topic_ids.remove(tid)
            else:
                session.selected_topic_ids.add(tid)
            kb_rows = build_topic_keyboard_rows(
                session.source_topics, session.selected_topic_ids, session.topic_page
            )
            await query.answer()
            await _safe_edit(
                query.message,
                f"**Topic Selection (Forum)**\n"
                f"Source: `{session.source_title}` ({len(session.source_topics)} Topics)\n"
                f"Selected: `{len(session.selected_topic_ids)}` · Tap topics or **Select All**:",
                reply_markup=_to_markup(kb_rows),
            )
            return

        if data.startswith("clone:tpage:"):
            session.topic_page = int(data.split(":")[2])
            kb_rows = build_topic_keyboard_rows(
                session.source_topics, session.selected_topic_ids, session.topic_page
            )
            await query.answer()
            await _safe_edit(
                query.message,
                f"**Topic Selection (Forum)**\n"
                f"Source: `{session.source_title}` ({len(session.source_topics)} Topics)\n"
                f"Selected: `{len(session.selected_topic_ids)}` · Tap topics or **Select All**:",
                reply_markup=_to_markup(kb_rows),
            )
            return

        if data == "clone:tall":
            if len(session.selected_topic_ids) == len(session.source_topics):
                session.selected_topic_ids.clear()
            else:
                session.selected_topic_ids = {t.topic_id for t in session.source_topics}
            kb_rows = build_topic_keyboard_rows(
                session.source_topics, session.selected_topic_ids, session.topic_page
            )
            await query.answer("Updated topic selection")
            await _safe_edit(
                query.message,
                f"**Topic Selection (Forum)**\n"
                f"Source: `{session.source_title}` ({len(session.source_topics)} Topics)\n"
                f"Selected: `{len(session.selected_topic_ids)}` · Tap topics or **Select All**:",
                reply_markup=_to_markup(kb_rows),
            )
            return

        if data == "clone:tdone":
            if not session.selected_topic_ids:
                await query.answer("Please select at least 1 topic first.", show_alert=True)
                return
            session.state = "AWAITING_TARGET"
            await query.answer("Topics confirmed")
            await _prompt_for_target(query.message, session, pool)
            return

        if data == "clone:use_fwd":
            if not PyroConf.FORWARD_CHAT_ID:
                await query.answer("No FORWARD_CHAT_ID configured.", show_alert=True)
                return
            await query.answer("Checking configured forward chat...")
            try:
                target_ref = parse_chat_reference(PyroConf.FORWARD_CHAT_ID)
            except ValueError:
                target_ref = PyroConf.FORWARD_CHAT_ID
            await _validate_and_confirm_target(query.message, session, target_ref, pool)
            return

        # Step 4: Start Cloning
        if data == "clone:start":
            if session.state != "READY_CONFIRM":
                await query.answer("Please finish target setup first.", show_alert=True)
                return
            session.state = "RUNNING"
            session.cancel_event.clear()
            await query.answer("Starting full chat clone...")
            task = track_task(
                _execute_clone_job(session, query.message, pool, get_semaphore)
            )
            session.running_task = task
            return
