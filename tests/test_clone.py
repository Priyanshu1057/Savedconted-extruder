import asyncio
import sys
import types
import unittest
from types import SimpleNamespace


def _install_pyrogram_stubs():
    """Install lightweight stubs so pure helper logic can be tested without Telegram runtime."""
    if "pyrogram" in sys.modules:
        return

    pyrogram = types.ModuleType("pyrogram")
    pyrogram.Client = object
    pyrogram.filters = SimpleNamespace(
        command=lambda *a, **k: None,
        private=None,
        regex=lambda *a, **k: None,
    )
    pyrogram.raw = SimpleNamespace(
        functions=SimpleNamespace(
            channels=SimpleNamespace(GetForumTopics=object, CreateForumTopic=object),
            messages=SimpleNamespace(
                GetReplies=object,
                GetForumTopics=object,
                CreateForumTopic=object,
            ),
        )
    )

    pyrogram_utils = types.ModuleType("pyrogram.utils")
    pyrogram_utils.get_channel_id = lambda channel_id: -1000000000000 - int(channel_id)

    pyrogram_enums = types.ModuleType("pyrogram.enums")
    pyrogram_enums.ParseMode = SimpleNamespace(MARKDOWN="markdown")
    pyrogram_enums.ChatMemberStatus = SimpleNamespace(
        OWNER="owner",
        ADMINISTRATOR="administrator",
        MEMBER="member",
        RESTRICTED="restricted",
        BANNED="banned",
        LEFT="left",
    )
    pyrogram_enums.ChatType = SimpleNamespace(
        GROUP="group",
        SUPERGROUP="supergroup",
        CHANNEL="channel",
        FORUM="forum",
    )

    pyrogram_errors = types.ModuleType("pyrogram.errors")
    for err_name in (
        "BadRequest",
        "ChatNotModified",
        "FloodWait",
        "MessageNotModified",
        "ChatAdminRequired",
        "ChatWriteForbidden",
        "UserNotParticipant",
        "PeerIdInvalid",
        "ChannelPrivate",
        "ChatForbidden",
    ):
        setattr(pyrogram_errors, err_name, type(err_name, (Exception,), {}))

    pyrogram_types = types.ModuleType("pyrogram.types")
    for cls_name in (
        "CallbackQuery",
        "InlineKeyboardButton",
        "InlineKeyboardMarkup",
        "InputMediaAudio",
        "InputMediaDocument",
        "InputMediaPhoto",
        "InputMediaVideo",
        "Message",
        "Voice",
    ):
        setattr(pyrogram_types, cls_name, type(cls_name, (), {}))

    class _StubLinkPreviewOptions:
        def __init__(self, is_disabled=False):
            self.is_disabled = is_disabled

    pyrogram_types.LinkPreviewOptions = _StubLinkPreviewOptions

    pyrogram_parser = types.ModuleType("pyrogram.parser")
    pyrogram_parser.Parser = object

    pyleaves = types.ModuleType("pyleaves")
    pyleaves.Leaves = SimpleNamespace(progress_for_pyrogram=None)

    pil = types.ModuleType("PIL")
    pil.Image = object

    dotenv = types.ModuleType("dotenv")
    dotenv.load_dotenv = lambda *a, **k: None

    sys.modules["pyrogram"] = pyrogram
    sys.modules["pyrogram.utils"] = pyrogram_utils
    sys.modules["pyrogram.enums"] = pyrogram_enums
    sys.modules["pyrogram.errors"] = pyrogram_errors
    sys.modules["pyrogram.types"] = pyrogram_types
    sys.modules["pyrogram.parser"] = pyrogram_parser
    sys.modules["pyleaves"] = pyleaves
    sys.modules["PIL"] = pil
    sys.modules["dotenv"] = dotenv


_install_pyrogram_stubs()

import os

os.environ.setdefault("API_ID", "123456")
os.environ.setdefault("API_HASH", "0123456789abcdef0123456789abcdef")
os.environ.setdefault("BOT_TOKEN", "123456:ABCDEF1234567890")
os.environ.setdefault("SESSION_STRING", "valid_test_session_string")

from helpers.clients import mask_phone_number
from helpers.clone import (
    TopicInfo,
    TopicProgress,
    _resolve_chat_with_peer_warmup,
    _thread_kwargs,
    build_topic_keyboard_rows,
    calculate_clone_percent,
    format_clone_progress_text,
    format_completion_summary,
    is_service_or_empty_message,
)
import helpers.msg as msg_helper
from helpers.msg import link_preview_kwargs, parse_chat_reference


class CloneHelperTests(unittest.TestCase):
    def test_parse_chat_reference_formats(self):
        self.assertEqual(parse_chat_reference("https://t.me/c/19847261/1"), -1000019847261)
        self.assertEqual(parse_chat_reference("https://t.me/c/19847261/4/55"), -1000019847261)
        self.assertEqual(parse_chat_reference("-1001234567890"), -1001234567890)
        self.assertEqual(parse_chat_reference("@TechArchive"), "TechArchive")
        self.assertEqual(parse_chat_reference("https://t.me/TechArchive/10"), "TechArchive")
        self.assertEqual(
            parse_chat_reference("https://t.me/+AbCdEf123"), "https://t.me/+AbCdEf123"
        )
        with self.assertRaises(ValueError):
            parse_chat_reference("")

    def test_mask_phone_number(self):
        self.assertEqual(mask_phone_number("+919876543210"), "+91••••10")
        self.assertEqual(mask_phone_number("919876543242"), "+91••••42")
        self.assertEqual(mask_phone_number(None), "")

    def test_topic_keyboard_selection_and_toggle(self):
        topics = [
            TopicInfo(topic_id=1, title="General", is_general=True),
            TopicInfo(topic_id=2, title="Movies 4K"),
            TopicInfo(topic_id=3, title="Series"),
            TopicInfo(topic_id=4, title="Software"),
        ]
        rows = build_topic_keyboard_rows(topics, {1, 2}, page=0)
        self.assertEqual(rows[0][0], ("[OK] General", "clone:topic:1"))
        self.assertEqual(rows[0][1], ("[OK] Movies 4K", "clone:topic:2"))
        self.assertEqual(rows[1][0], ("Series", "clone:topic:3"))
        self.assertEqual(rows[2][0], ("Select All", "clone:tall"))
        self.assertEqual(rows[2][1], ("Done ->", "clone:tdone"))

        rows_all = build_topic_keyboard_rows(topics, {1, 2, 3, 4}, page=0)
        self.assertEqual(rows_all[2][0], ("Deselect All", "clone:tall"))

    def test_thread_kwargs_omits_general_topic_id(self):
        self.assertEqual(_thread_kwargs(True, 1), {})
        self.assertEqual(_thread_kwargs(True, 42), {"message_thread_id": 42})
        self.assertEqual(_thread_kwargs(False, 42), {})

    def test_service_and_empty_message_detection(self):
        self.assertTrue(is_service_or_empty_message(None))
        self.assertTrue(is_service_or_empty_message(SimpleNamespace(empty=True)))
        self.assertTrue(is_service_or_empty_message(SimpleNamespace(service="NEW_CHAT_TITLE")))
        self.assertFalse(is_service_or_empty_message(SimpleNamespace(text="hello")))
        self.assertFalse(is_service_or_empty_message(SimpleNamespace(video=object())))

    def test_progress_percent_and_text_formatting(self):
        progress = [
            TopicProgress(topic_id=1, title="General", status="empty"),
            TopicProgress(topic_id=2, title="Movies 4K", status="done", uploaded_count=42, total_items=42),
            TopicProgress(topic_id=3, title="Series", status="running", uploaded_count=9, total_items=18),
            TopicProgress(topic_id=4, title="Software", status="waiting"),
        ]
        pct = calculate_clone_percent(True, 4, 4, progress)
        self.assertEqual(pct, 70)

        text = format_clone_progress_text("My Target Forum", pct, "Cloned Name, Bio, DP", progress)
        self.assertIn("Cloning to My Target Forum", text)
        self.assertIn("Cloned · Empty (kept clean)", text)
        self.assertIn("42", text)

        summary = format_completion_summary(
            "Tech Archive",
            "My Target Forum",
            ["Name", "Bio", "DP"],
            progress,
            elapsed_seconds=95,
        )
        self.assertIn("Batch Completed!", summary)
        self.assertIn("Every file uploaded to exact topic!", summary)

    def test_link_preview_kwargs_kurigram_and_legacy(self):
        # Kurigram 2.2+ mode (LinkPreviewOptions present)
        kw = link_preview_kwargs(True)
        self.assertIn("link_preview_options", kw)
        self.assertNotIn("disable_web_page_preview", kw)
        self.assertTrue(kw["link_preview_options"].is_disabled)

        kw_enabled = link_preview_kwargs(False)
        self.assertFalse(kw_enabled["link_preview_options"].is_disabled)

        # Legacy Pyrogram mode (LinkPreviewOptions absent)
        orig = msg_helper._LinkPreviewOptions
        try:
            msg_helper._LinkPreviewOptions = None
            legacy = link_preview_kwargs(True)
            self.assertEqual(legacy, {"disable_web_page_preview": True})
        finally:
            msg_helper._LinkPreviewOptions = orig

    def test_resolve_chat_with_peer_warmup(self):
        class _FakeUserClient:
            def __init__(self):
                self.warmed = False

            async def get_chat(self, ref):
                if not self.warmed:
                    raise ValueError("Peer id invalid")
                return SimpleNamespace(id=-10019847261, title="Private Archive")

            async def get_dialogs(self, limit=250):
                self.warmed = True
                yield SimpleNamespace(chat=SimpleNamespace(id=-10019847261))

        chat = asyncio.run(_resolve_chat_with_peer_warmup(_FakeUserClient(), -10019847261))
        self.assertEqual(chat.id, -10019847261)
        self.assertEqual(chat.title, "Private Archive")


if __name__ == "__main__":
    unittest.main()
