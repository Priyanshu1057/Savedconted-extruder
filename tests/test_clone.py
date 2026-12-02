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
    def _make_req(name):
        class _Req:
            def __init__(self, **kwargs):
                self._name = name
                for k, v in kwargs.items():
                    setattr(self, k, v)
        _Req.__name__ = name
        return _Req

    pyrogram.raw = SimpleNamespace(
        functions=SimpleNamespace(
            channels=SimpleNamespace(
                GetForumTopics=_make_req("channels.GetForumTopics"),
                CreateForumTopic=_make_req("channels.CreateForumTopic"),
            ),
            messages=SimpleNamespace(
                GetReplies=_make_req("messages.GetReplies"),
                Search=_make_req("messages.Search"),
                GetHistory=_make_req("messages.GetHistory"),
                GetForumTopics=_make_req("messages.GetForumTopics"),
                CreateForumTopic=_make_req("messages.CreateForumTopic"),
            ),
        ),
        types=SimpleNamespace(
            InputMessagesFilterEmpty=_make_req("InputMessagesFilterEmpty"),
        ),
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
    class _FloodWait(Exception):
        def __init__(self, value=0):
            super().__init__(f"FloodWait({value})")
            self.value = value

    for err_name in (
        "BadRequest",
        "ChatNotModified",
        "MessageNotModified",
        "ChatAdminRequired",
        "ChatWriteForbidden",
        "UserNotParticipant",
        "PeerIdInvalid",
        "ChannelPrivate",
        "ChatForbidden",
    ):
        setattr(pyrogram_errors, err_name, type(err_name, (Exception,), {}))
    pyrogram_errors.FloodWait = _FloodWait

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
from pyrogram.errors import BadRequest, FloodWait
from helpers.clone import (
    TopicInfo,
    TopicProgress,
    TransferStatus,
    _clone_single_message,
    _make_transfer_progress_cb,
    _collect_topic_message_ids,
    _create_target_topic,
    _fetch_forum_topics,
    _fetch_messages_by_ids,
    _partition_media_group_batches,
    _resolve_chat_with_peer_warmup,
    _resolve_message_topic_id,
    _split_text_chunks,
    _thread_kwargs,
    build_topic_keyboard_rows,
    calculate_clone_percent,
    format_clone_progress_text,
    format_completion_summary,
    is_service_or_empty_message,
    render_progress_bar,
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



    def test_resolve_message_topic_id_all_telegram_reply_headers(self):
        # 1. High-level message_thread_id
        self.assertEqual(_resolve_message_topic_id(SimpleNamespace(message_thread_id=42)), 42)
        # 2. Kurigram ForumTopic object on message.topic
        self.assertEqual(_resolve_message_topic_id(SimpleNamespace(topic=SimpleNamespace(id=77))), 77)
        # 3. Reply inside a topic (reply_to_top_message_id)
        self.assertEqual(_resolve_message_topic_id(SimpleNamespace(reply_to_top_message_id=55, reply_to_message_id=99)), 55)
        # 4. Direct message inside a topic (is_topic_message=True, reply_to_message_id=topic_id)
        self.assertEqual(_resolve_message_topic_id(SimpleNamespace(is_topic_message=True, reply_to_message_id=63)), 63)
        # 5. Raw MTProto reply_to (reply_to_top_id & forum_topic=True)
        self.assertEqual(
            _resolve_message_topic_id(SimpleNamespace(reply_to=SimpleNamespace(forum_topic=True, reply_to_msg_id=88, reply_to_top_id=None))),
            88,
        )
        self.assertEqual(
            _resolve_message_topic_id(SimpleNamespace(reply_to=SimpleNamespace(forum_topic=True, reply_to_msg_id=200, reply_to_top_id=88))),
            88,
        )
        # 6. Plain reply inside General topic (forum_topic=False -> must stay General=1, not 10!)
        self.assertEqual(
            _resolve_message_topic_id(SimpleNamespace(is_topic_message=False, reply_to_message_id=10, reply_to=SimpleNamespace(forum_topic=False, reply_to_msg_id=10, reply_to_top_id=None))),
            1,
        )

    def test_collect_topic_ids_paginates_past_short_get_replies_pages(self):
        # Simulate Telegram returning short pages (<100 messages) with deleted gaps
        pages = {
            0: [SimpleNamespace(id=i, text=f"m{i}") for i in range(140, 100, -1)],    # 40 msgs
            101: [SimpleNamespace(id=i, text=f"m{i}") for i in range(95, 60, -1)],   # 35 msgs
            61: [SimpleNamespace(id=i, text=f"m{i}") for i in range(55, 30, -1)],    # 25 msgs
            31: [],
        }

        class _FakeClient:
            async def resolve_peer(self, chat_id):
                return "peer"

            async def invoke(self, req):
                if req._name == "messages.GetReplies":
                    return SimpleNamespace(messages=pages.get(req.offset_id, []), count=100)
                return SimpleNamespace(messages=[])

        ids = asyncio.run(_collect_topic_message_ids(_FakeClient(), -100123, topic_id=10, is_forum=True))
        self.assertEqual(len(ids), 100)
        self.assertEqual(ids[0], 31)
        self.assertEqual(ids[-1], 140)

    def test_collect_topic_ids_falls_back_to_search_and_history_on_get_replies_error(self):
        history_msgs = [
            SimpleNamespace(id=10, service="FORUM_TOPIC_CREATED", message_thread_id=10),
            SimpleNamespace(id=12, text="msg in topic 10", message_thread_id=10),
            SimpleNamespace(id=15, text="msg in topic 20", message_thread_id=20),
            SimpleNamespace(id=18, text="reply in topic 10", reply_to_top_message_id=10, reply_to_message_id=12),
            SimpleNamespace(id=21, text="direct in topic 10", is_topic_message=True, reply_to_message_id=10),
        ]

        class _FakeClient:
            async def resolve_peer(self, chat_id):
                return "peer"

            async def invoke(self, req):
                if req._name == "messages.GetReplies":
                    raise BadRequest("MSG_ID_INVALID")
                if req._name == "messages.Search":
                    if req.offset_id == 0:
                        return SimpleNamespace(messages=[SimpleNamespace(id=12, text="msg in topic 10")])
                    return SimpleNamespace(messages=[])
                return SimpleNamespace(messages=[])

            async def get_chat_history(self, chat_id):
                for m in history_msgs:
                    yield m

        ids = asyncio.run(_collect_topic_message_ids(_FakeClient(), -100123, topic_id=10, is_forum=True))
        self.assertEqual(ids, [12, 18, 21])

    def test_collect_general_topic_always_unions_replies_and_history(self):
        # Even though GetReplies(1) returns 2 messages, pre-forum / plain General posts MUST also be collected
        history_msgs = [
            SimpleNamespace(id=2, text="pre-forum general 1"),
            SimpleNamespace(id=3, text="pre-forum general reply", reply_to_message_id=2, is_topic_message=False),
            SimpleNamespace(id=5, text="topic 42 via kurigram topic", topic=SimpleNamespace(id=42)),
            SimpleNamespace(id=6, text="topic 42 via reply_to_top", reply_to_top_message_id=42),
            SimpleNamespace(id=7, text="plain general 2"),
            SimpleNamespace(id=9, text="general explicit thread 1", message_thread_id=1),
        ]

        class _FakeClient:
            async def resolve_peer(self, chat_id):
                return "peer"

            async def invoke(self, req):
                if req._name == "messages.GetReplies" and req.msg_id == 1:
                    if req.offset_id == 0:
                        return SimpleNamespace(messages=[SimpleNamespace(id=9, text="general explicit thread 1"), SimpleNamespace(id=11, text="general reply 11")], count=2)
                    return SimpleNamespace(messages=[])
                return SimpleNamespace(messages=[])

            async def get_chat_history(self, chat_id):
                for m in history_msgs:
                    yield m

        ids = asyncio.run(_collect_topic_message_ids(_FakeClient(), -100123, topic_id=1, is_forum=True))
        self.assertEqual(ids, [2, 3, 7, 9, 11])

    def test_history_index_cache_scans_chat_once_across_multiple_topics(self):
        scan_count = 0
        history_msgs = [
            SimpleNamespace(id=2, text="gen"),
            SimpleNamespace(id=20, text="t10 a", message_thread_id=10),
            SimpleNamespace(id=30, text="t15 a", message_thread_id=15),
        ]

        class _FakeClient:
            async def resolve_peer(self, chat_id):
                return "peer"

            async def invoke(self, req):
                return SimpleNamespace(messages=[], count=0)

            async def get_chat_history(self, chat_id):
                nonlocal scan_count
                scan_count += 1
                for m in history_msgs:
                    yield m

        cache = {}
        client = _FakeClient()
        gen_ids = asyncio.run(_collect_topic_message_ids(client, -1001, 1, True, history_index_cache=cache))
        t10_ids = asyncio.run(_collect_topic_message_ids(client, -1001, 10, True, history_index_cache=cache))
        t15_ids = asyncio.run(_collect_topic_message_ids(client, -1001, 15, True, history_index_cache=cache))
        self.assertEqual(gen_ids, [2])
        self.assertEqual(t10_ids, [20])
        self.assertEqual(t15_ids, [30])
        self.assertEqual(scan_count, 1)

    def test_fetch_forum_topics_merges_on_partial_error_and_short_raw_pages(self):
        class _FakeClient:
            async def get_forum_topics(self, chat_id):
                yield SimpleNamespace(id=1, title="General")
                raise RuntimeError("mid-stream disconnect")

            async def resolve_peer(self, chat_id):
                return "peer"

            async def invoke(self, req):
                if req.offset_topic == 0:
                    # Short page (2 pinned topics < 100)
                    return SimpleNamespace(
                        count=4,
                        topics=[
                            SimpleNamespace(id=1, title="General", top_message=50),
                            SimpleNamespace(id=10, title="Pinned Announcements", top_message=40),
                        ],
                        messages=[SimpleNamespace(id=40, date=1000)],
                    )
                if req.offset_topic == 10:
                    return SimpleNamespace(
                        count=4,
                        topics=[
                            SimpleNamespace(id=20, title="Videos", top_message=30),
                            SimpleNamespace(id=30, title="Notes", top_message=20),
                        ],
                        messages=[SimpleNamespace(id=20, date=900)],
                    )
                return SimpleNamespace(count=4, topics=[], messages=[])

        topics = asyncio.run(_fetch_forum_topics(_FakeClient(), -100123))
        self.assertEqual([t.topic_id for t in topics], [1, 10, 20, 30])

    def test_create_target_topic_retries_without_premium_icon(self):
        calls = []

        class _FakeBot:
            name = "upload_bot"

            async def create_forum_topic(self, **kwargs):
                calls.append(kwargs)
                if "icon_emoji_id" in kwargs:
                    raise BadRequest("PREMIUM_ACCOUNT_REQUIRED")
                return SimpleNamespace(id=777)

        topic = TopicInfo(topic_id=42, title="VIP Courses", icon_color=7322096, icon_emoji_id=5368324170671202286)
        new_id = asyncio.run(_create_target_topic(_FakeBot(), None, -100999, topic))
        self.assertEqual(new_id, 777)
        self.assertEqual(len(calls), 2)
        self.assertIn("icon_emoji_id", calls[0])
        self.assertNotIn("icon_emoji_id", calls[1])

    def test_fetch_messages_by_ids_survives_multi_floodwait_and_bisects_bad_chunk(self):
        attempts = {"chunk1": 0}

        class _FakeClient:
            async def get_messages(self, chat_id, ids):
                if ids == [1, 2, 3]:
                    attempts["chunk1"] += 1
                    if attempts["chunk1"] <= 2:
                        raise FloodWait(0)
                    return [SimpleNamespace(id=i, text=f"ok {i}") for i in ids]
                if 5 in ids:
                    if len(ids) > 1:
                        raise RuntimeError("corrupted slot 5")
                    raise RuntimeError("single corrupted slot 5")
                return [SimpleNamespace(id=i, text=f"ok {i}") for i in ids]

        # Test multi-FloodWait survival (with 0s wait for instant test execution)
        orig_sleep = asyncio.sleep
        async def _fast_sleep(_):
            return None
        asyncio.sleep = _fast_sleep
        try:
            res1 = asyncio.run(_fetch_messages_by_ids(_FakeClient(), -1001, [1, 2, 3]))
            self.assertEqual([m.id for m in res1], [1, 2, 3])
            # Test bisection recovers valid IDs 4 and 6 despite bad ID 5
            res2 = asyncio.run(_fetch_messages_by_ids(_FakeClient(), -1001, [4, 5, 6]))
            self.assertEqual([m.id for m in res2], [4, 6])
        finally:
            asyncio.sleep = orig_sleep

    def test_clone_single_message_splits_long_caption_and_long_text(self):
        import tempfile

        sent_photos = []
        sent_texts = []

        class _FakeUploadBot:
            async def send_photo(self, **kwargs):
                sent_photos.append(kwargs)

            async def send_message(self, **kwargs):
                sent_texts.append(kwargs)

        with tempfile.NamedTemporaryFile(delete=False) as tf:
            tf.write(b"fake-jpg-bytes")
            tmp_path = tf.name

        try:
            long_caption = "A" * 1500
            photo_msg = SimpleNamespace(
                id=101,
                chat=SimpleNamespace(id=-1001),
                photo=SimpleNamespace(file_id="p1"),
                caption=long_caption,
                caption_entities=None,
                text=None,
                entities=None,
                document=None,
                video=None,
                audio=None,
                voice=None,
                video_note=None,
                animation=None,
                sticker=None,
                poll=None,
                location=None,
                venue=None,
                contact=None,
                dice=None,
            )

            async def _fake_download(file_name=None):
                return tmp_path

            photo_msg.download = _fake_download

            # Keep tmp_path from being deleted by cleanup_download during assertion check
            ok = asyncio.run(
                _clone_single_message(None, _FakeUploadBot(), photo_msg, -1002, True, 42, False)
            )
            self.assertTrue(ok)
            self.assertEqual(len(sent_photos), 1)
            self.assertLessEqual(len(sent_photos[0]["caption"]), 1024)
            self.assertEqual(sent_photos[0]["message_thread_id"], 42)
            self.assertEqual(len(sent_texts), 1)
            self.assertEqual(sent_texts[0]["message_thread_id"], 42)
            self.assertEqual(len(sent_photos[0]["caption"]) + len(sent_texts[0]["text"]), 1500)

            # Long text (>4096 chars) splits cleanly into multiple messages in exact topic
            sent_texts.clear()
            text_msg = SimpleNamespace(
                id=102,
                chat=SimpleNamespace(id=-1001),
                text="word " * 1900,
                entities=None,
                caption=None,
                caption_entities=None,
            )
            ok2 = asyncio.run(
                _clone_single_message(None, _FakeUploadBot(), text_msg, -1002, True, 42, False)
            )
            self.assertTrue(ok2)
            self.assertGreaterEqual(len(sent_texts), 3)
            self.assertTrue(all(len(c["text"]) <= 4096 and c["message_thread_id"] == 42 for c in sent_texts))
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

    def test_clone_single_message_supports_structured_messages(self):
        calls = []

        class _FakeBot:
            async def send_location(self, **kw):
                calls.append(("location", kw))

            async def send_contact(self, **kw):
                calls.append(("contact", kw))

            async def send_dice(self, **kw):
                calls.append(("dice", kw))

        loc_msg = SimpleNamespace(id=1, location=SimpleNamespace(latitude=28.6, longitude=77.2))
        con_msg = SimpleNamespace(id=2, contact=SimpleNamespace(phone_number="+911234", first_name="Ada"))
        dice_msg = SimpleNamespace(id=3, dice=SimpleNamespace(emoji="🎯"))

        self.assertFalse(is_service_or_empty_message(loc_msg))
        self.assertFalse(is_service_or_empty_message(con_msg))
        self.assertFalse(is_service_or_empty_message(dice_msg))

        for m in (loc_msg, con_msg, dice_msg):
            ok = asyncio.run(_clone_single_message(None, _FakeBot(), m, -1002, True, 55, False))
            self.assertTrue(ok)
        self.assertEqual([c[0] for c in calls], ["location", "contact", "dice"])
        self.assertTrue(all(c[1]["message_thread_id"] == 55 for c in calls))

    def test_partition_media_group_batches_splits_mixed_and_over_10(self):
        msgs = (
            [SimpleNamespace(id=i, photo=object()) for i in range(1, 14)]  # 13 photos
            + [SimpleNamespace(id=20, document=object()), SimpleNamespace(id=21, document=object())]
            + [SimpleNamespace(id=22, voice=object())]
        )
        batches = _partition_media_group_batches(msgs)
        self.assertEqual([len(b) for b in batches], [10, 3, 2, 1])

    def test_split_text_chunks_preserves_bounds(self):
        chunks = _split_text_chunks("line\n" * 400, 1024)
        self.assertTrue(all(len(c) <= 1024 for c in chunks))
        self.assertEqual(len(chunks), 2)



    def test_render_progress_bar_bounds(self):
        self.assertEqual(render_progress_bar(0, width=10), "[░░░░░░░░░░]")
        self.assertEqual(render_progress_bar(50, width=10), "[█████░░░░░]")
        self.assertEqual(render_progress_bar(100, width=10), "[██████████]")
        self.assertEqual(render_progress_bar(140, width=10), "[██████████]")
        self.assertEqual(render_progress_bar(-15, width=10), "[░░░░░░░░░░]")

    def test_format_clone_progress_text_detailed_downloading_screen(self):
        progress = [
            TopicProgress(topic_id=1, title="General", status="done", uploaded_count=12, total_items=12),
            TopicProgress(topic_id=42, title="Lectures 4K", status="running", uploaded_count=5, total_items=20),
        ]
        transfer = TransferStatus(
            stage="downloading",
            topic_title="Lectures 4K",
            msg_id=412,
            item_index=6,
            item_total=20,
            media_type="Video",
            file_name="Week_06_System_Design.mp4",
            current_bytes=150 * 1024 * 1024,
            total_bytes=200 * 1024 * 1024,
            speed_bps=12.5 * 1024 * 1024,
            eta_seconds=4,
            total_downloaded_bytes=600 * 1024 * 1024,
            total_uploaded_bytes=450 * 1024 * 1024,
        )
        text = format_clone_progress_text(
            "Target Academy",
            58,
            "Cloned Name, Bio, DP",
            progress,
            transfer=transfer,
            elapsed_seconds=95,
            source_title="Source Academy",
        )
        self.assertIn("Downloading from Source", text)
        self.assertIn("Week_06_System_Design.mp4", text)
        self.assertIn("(Video)", text)
        self.assertIn("75.0%", text)
        self.assertIn("150.00 MB", text)
        self.assertIn("200.00 MB", text)
        self.assertIn("12.50 MB/s", text)
        self.assertIn("Item `6/20`", text)
        self.assertIn("Msg `#412`", text)
        self.assertIn("Elapsed: `1m35s`", text)

    def test_format_clone_progress_text_detailed_uploading_screen_with_album_and_note(self):
        progress = [
            TopicProgress(topic_id=42, title="Gallery", status="running", uploaded_count=3, total_items=10),
        ]
        transfer = TransferStatus(
            stage="album_uploading",
            topic_title="Gallery",
            msg_id=501,
            item_index=4,
            item_total=10,
            media_type="Media Group",
            file_name="Album (6 items)",
            album_pos=3,
            album_total=6,
            current_bytes=45 * 1024 * 1024,
            total_bytes=60 * 1024 * 1024,
            speed_bps=15 * 1024 * 1024,
            eta_seconds=1,
            total_downloaded_bytes=120 * 1024 * 1024,
            total_uploaded_bytes=90 * 1024 * 1024,
            detail_note="Uploading 6 album items together",
        )
        text = format_clone_progress_text("Target", 42, "Cloned Name", progress, transfer=transfer)
        self.assertIn("Uploading Media Album", text)
        self.assertIn("Album `3/6`", text)
        self.assertIn("Uploading 6 album items together", text)
        self.assertIn("↓ `120.00 MB`", text)
        self.assertIn("↑ `90.00 MB`", text)

    def test_clone_single_message_reports_live_download_and_upload_progress(self):
        import tempfile

        stages_seen = []
        transfer = TransferStatus()

        def _on_progress(force=False):
            stages_seen.append((transfer.stage, transfer.current_bytes, transfer.total_bytes))

        with tempfile.NamedTemporaryFile(delete=False) as tf:
            tf.write(b"x" * 4096)
            tmp_path = tf.name

        class _FakeUploadBot:
            async def send_document(self, progress=None, **kwargs):
                if progress:
                    progress(2048, 4096)
                    progress(4096, 4096)

        doc_msg = SimpleNamespace(
            id=808,
            chat=SimpleNamespace(id=-1001),
            document=SimpleNamespace(file_name="notes.pdf", file_size=4096),
            caption="Lesson PDF",
            caption_entities=None,
            text=None,
            entities=None,
            photo=None,
            video=None,
            audio=None,
            voice=None,
            video_note=None,
            animation=None,
            sticker=None,
            poll=None,
            location=None,
            venue=None,
            contact=None,
            dice=None,
        )

        async def _fake_download(file_name=None, progress=None):
            if progress:
                progress(1024, 4096)
                progress(4096, 4096)
            return tmp_path

        doc_msg.download = _fake_download

        try:
            ok = asyncio.run(
                _clone_single_message(
                    None,
                    _FakeUploadBot(),
                    doc_msg,
                    -1002,
                    True,
                    42,
                    False,
                    transfer=transfer,
                    on_progress=_on_progress,
                )
            )
            self.assertTrue(ok)
            self.assertEqual(transfer.file_name, "notes.pdf")
            self.assertEqual(transfer.media_type, "Document")
            self.assertEqual(transfer.total_downloaded_bytes, 4096)
            self.assertEqual(transfer.total_uploaded_bytes, 4096)
            stage_names = [s[0] for s in stages_seen]
            self.assertIn("downloading", stage_names)
            self.assertIn("uploading", stage_names)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

    def test_progress_callback_stops_on_cancel_event(self):
        cancel_event = asyncio.Event()
        cancel_event.set()
        stopped = {"called": False}

        class _FakeClient:
            def stop_transmission(self):
                stopped["called"] = True

        cb = _make_transfer_progress_cb(
            TransferStatus(), "downloading", None, cancel_event=cancel_event, stop_client=_FakeClient()
        )
        with self.assertRaises(asyncio.CancelledError):
            cb(1024, 4096)
        self.assertTrue(stopped["called"])

    def test_format_clone_progress_text_stays_under_telegram_4096_limit(self):
        many_topics = [
            TopicProgress(topic_id=i, title=f"Very Long Topic Title Number {i} Archive", status="waiting")
            for i in range(1, 85)
        ]
        text = format_clone_progress_text("Huge Forum", 25, "Cloned Name", many_topics, transfer=TransferStatus(stage="scanning"))
        self.assertLessEqual(len(text), 4096)
        self.assertIn("more topic(s)", text)


if __name__ == "__main__":
    unittest.main()
