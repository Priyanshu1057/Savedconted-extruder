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
                ForwardMessages=_make_req("messages.ForwardMessages"),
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

    def _make_stub_type(name):
        class _StubType:
            def __init__(self, **kwargs):
                for k, v in kwargs.items():
                    setattr(self, k, v)
        _StubType.__name__ = name
        return _StubType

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
        setattr(pyrogram_types, cls_name, _make_stub_type(cls_name))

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
    FailedFileEntry,
    TargetTopicInventory,
    TopicInfo,
    TopicProgress,
    TopicSyncAction,
    TopicSyncPlan,
    TransferStatus,
    _build_source_message_link,
    _clone_media_group,
    _clone_single_message,
    _collect_existing_target_messages,
    _delete_target_messages,
    _download_message_media_with_refresh,
    _filter_missing_topic_messages,
    _is_file_reference_expired,
    _make_transfer_progress_cb,
    _record_failed_file,
    _repost_target_messages_without_sender,
    _collect_topic_message_ids,
    _create_target_topic,
    _fetch_forum_topics,
    _fetch_messages_by_ids,
    _normalize_topic_title,
    _partition_media_group_batches,
    _plan_ordered_topic_sync,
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

    def test_is_file_reference_expired_detection(self):
        class FileReferenceExpired(Exception):
            pass

        self.assertTrue(_is_file_reference_expired(FileReferenceExpired("expired")))
        self.assertTrue(
            _is_file_reference_expired(
                BadRequest(
                    'Telegram says: [400 FILE_REFERENCE_EXPIRED] - The file id contains an expired file reference (caused by "upload.GetFile")'
                )
            )
        )
        self.assertTrue(_is_file_reference_expired(BadRequest("[400 FILE_REFERENCE_INVALID]")))
        self.assertFalse(_is_file_reference_expired(BadRequest("[400 MEDIA_CAPTION_TOO_LONG]")))

    def test_clone_single_message_refreshes_expired_file_reference_and_succeeds(self):
        import tempfile

        uploaded = []
        refetched_calls = []

        class _FakeUploadBot:
            async def send_document(self, **kwargs):
                uploaded.append(kwargs)

        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
        os.close(tmp_fd)
        os.unlink(tmp_path)

        stale_msg = SimpleNamespace(
            id=6756,
            chat=SimpleNamespace(id=-1003703278154),
            document=SimpleNamespace(file_name="Lecture_6756.pdf", file_size=2048),
            caption="Immunology notes",
            caption_entities=None,
            text=None,
            entities=None,
        )

        async def _stale_download(file_name=None, progress=None):
            raise BadRequest(
                'Telegram says: [400 FILE_REFERENCE_EXPIRED] - The file id contains an expired file reference (caused by "upload.GetFile")'
            )

        stale_msg.download = _stale_download

        fresh_msg = SimpleNamespace(
            id=6756,
            chat=SimpleNamespace(id=-1003703278154),
            document=SimpleNamespace(file_name="Lecture_6756.pdf", file_size=2048),
            caption="Immunology notes",
            caption_entities=None,
            text=None,
            entities=None,
        )

        async def _fresh_download(file_name=None, progress=None):
            with open(tmp_path, "wb") as f:
                f.write(b"y" * 2048)
            if progress:
                progress(2048, 2048)
            return tmp_path

        fresh_msg.download = _fresh_download

        class _FakeUserClient:
            async def get_messages(self, chat_id, msg_id):
                refetched_calls.append((chat_id, msg_id))
                return fresh_msg

        transfer = TransferStatus()
        try:
            ok = asyncio.run(
                _clone_single_message(
                    _FakeUserClient(),
                    _FakeUploadBot(),
                    stale_msg,
                    -1009999,
                    True,
                    55,
                    False,
                    transfer=transfer,
                    source_chat_id=-1003703278154,
                )
            )
            self.assertTrue(ok)
            self.assertEqual(refetched_calls, [(-1003703278154, 6756)])
            self.assertEqual(len(uploaded), 1)
            self.assertEqual(uploaded[0]["message_thread_id"], 55)
            self.assertEqual(transfer.total_downloaded_bytes, 2048)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

    def test_download_message_media_with_refresh_cleans_partial_file_and_retries(self):
        import tempfile

        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".mp4")
        os.close(tmp_fd)
        os.unlink(tmp_path)
        saw_existing_on_retry = {"exists": None}

        stale_msg = SimpleNamespace(
            id=2676,
            chat=SimpleNamespace(id=-1003703278154),
            video=SimpleNamespace(file_name="Lecture.mp4", file_size=4096),
        )

        async def _partial_fail_download(file_name=None, progress=None):
            # Simulate partial download before FILE_REFERENCE_EXPIRED mid-transfer
            with open(file_name, "wb") as f:
                f.write(b"partial")
            raise BadRequest("[400 FILE_REFERENCE_EXPIRED]")

        stale_msg.download = _partial_fail_download

        fresh_msg = SimpleNamespace(
            id=2676,
            chat=SimpleNamespace(id=-1003703278154),
            video=SimpleNamespace(file_name="Lecture.mp4", file_size=4096),
        )

        async def _clean_retry_download(file_name=None, progress=None):
            saw_existing_on_retry["exists"] = os.path.exists(file_name)
            with open(file_name, "wb") as f:
                f.write(b"z" * 4096)
            return file_name

        fresh_msg.download = _clean_retry_download

        class _FakeUserClient:
            async def get_messages(self, chat_id, msg_id):
                return fresh_msg

        try:
            path, resolved_msg = asyncio.run(
                _download_message_media_with_refresh(
                    _FakeUserClient(),
                    stale_msg,
                    tmp_path,
                    None,
                    source_chat_id=-1003703278154,
                )
            )
            self.assertEqual(path, tmp_path)
            self.assertIs(resolved_msg, fresh_msg)
            self.assertFalse(saw_existing_on_retry["exists"])
            self.assertEqual(os.path.getsize(tmp_path), 4096)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

    def test_clone_media_group_refreshes_expired_file_reference_per_item(self):
        import tempfile

        sent_groups = []
        refetched = []
        created_paths = []

        class _FakeUploadBot:
            async def send_media_group(self, chat_id, media, **kwargs):
                sent_groups.append((chat_id, len(media), kwargs))

        def _make_item(mid, should_expire=False):
            m = SimpleNamespace(
                id=mid,
                chat=SimpleNamespace(id=-1003703278154),
                document=None,
                video=None,
                audio=None,
                voice=None,
                video_note=None,
                animation=None,
                sticker=None,
                photo=SimpleNamespace(file_size=1024),
                caption=f"Slide {mid}",
                caption_entities=None,
            )

            async def _dl(file_name=None, progress=None):
                if should_expire:
                    raise BadRequest("[400 FILE_REFERENCE_EXPIRED]")
                fd, p = tempfile.mkstemp(suffix=".jpg")
                os.close(fd)
                with open(p, "wb") as f:
                    f.write(b"a" * 1024)
                created_paths.append(p)
                return p

            m.download = _dl
            return m

        item1 = _make_item(901, should_expire=False)
        item2_stale = _make_item(902, should_expire=True)
        item2_fresh = _make_item(902, should_expire=False)

        class _FakeUserClient:
            async def get_messages(self, chat_id, msg_id):
                refetched.append((chat_id, msg_id))
                return item2_fresh

        try:
            count = asyncio.run(
                _clone_media_group(
                    _FakeUserClient(),
                    _FakeUploadBot(),
                    [item1, item2_stale],
                    -1009999,
                    True,
                    77,
                    source_chat_id=-1003703278154,
                )
            )
            self.assertEqual(count, 2)
            self.assertEqual(refetched, [(-1003703278154, 902)])
            self.assertEqual(len(sent_groups), 1)
            self.assertEqual(sent_groups[0][1], 2)
            self.assertEqual(sent_groups[0][2].get("message_thread_id"), 77)
        finally:
            for p in created_paths:
                if os.path.exists(p):
                    os.unlink(p)

    def test_filter_missing_topic_messages_skips_existing_and_keeps_absent_in_order(self):
        src_msgs = [
            SimpleNamespace(id=6465, video=SimpleNamespace(file_name="Type I.mp4", file_size=50_000_000, duration=600), caption="Lecture 1"),
            SimpleNamespace(id=6466, video=SimpleNamespace(file_name="Type II.mp4", file_size=62_000_000, duration=720), caption="Lecture 2"),
            SimpleNamespace(id=6467, document=SimpleNamespace(file_name="Notes.pdf", file_size=2_500_000), caption="Handout"),
            SimpleNamespace(id=6468, video=SimpleNamespace(file_name="Type IV.mp4", file_size=41_000_000, duration=510), caption="Lecture 4"),
        ]
        # Target already has Type I.mp4 and Notes.pdf (uploaded earlier with different msg IDs)
        tgt_msgs = [
            SimpleNamespace(id=901, video=SimpleNamespace(file_name="Type I.mp4", file_size=50_000_000, duration=600), caption="Lecture 1"),
            SimpleNamespace(id=902, document=SimpleNamespace(file_name="Notes.pdf", file_size=2_500_000), caption="Handout"),
        ]

        missing, already_present = _filter_missing_topic_messages(src_msgs, tgt_msgs)
        self.assertEqual(already_present, 2)
        self.assertEqual([m.id for m in missing], [6466, 6468])

    def test_target_inventory_multiset_matches_duplicate_counts_one_to_one(self):
        # Source has 2 identical copies of Worksheet.pdf; target only has 1 copy.
        # Must skip 1 copy and upload the 2nd missing copy so target matches source 1-to-1.
        src_msgs = [
            SimpleNamespace(id=10, document=SimpleNamespace(file_name="Worksheet.pdf", file_size=120_000)),
            SimpleNamespace(id=11, document=SimpleNamespace(file_name="Worksheet.pdf", file_size=120_000)),
            SimpleNamespace(id=12, document=SimpleNamespace(file_name="Final.pdf", file_size=340_000)),
        ]
        tgt_msgs = [
            SimpleNamespace(id=501, document=SimpleNamespace(file_name="Worksheet.pdf", file_size=120_000)),
        ]

        missing, already_present = _filter_missing_topic_messages(src_msgs, tgt_msgs)
        self.assertEqual(already_present, 1)
        self.assertEqual([m.id for m in missing], [11, 12])

    def test_filter_missing_handles_autonamed_videos_recompressed_photos_and_split_texts(self):
        long_text = "paragraph " * 600  # >4096 chars
        first_chunk = _split_text_chunks(long_text, 4096)[0]
        long_caption = "C" * 1400  # >1024 chars
        first_cap = _split_text_chunks(long_caption, 1024)[0]

        src_msgs = [
            # Auto-named video (source file_name=None -> uploaded earlier as 6756.mp4)
            SimpleNamespace(id=6756, video=SimpleNamespace(file_name=None, file_size=35_000_000, duration=480)),
            # Photo re-compressed by Telegram (different byte size, same caption & dimensions)
            SimpleNamespace(id=6757, photo=SimpleNamespace(file_size=190_000, width=1280, height=720), caption=long_caption),
            # Long text split into multiple target chunks
            SimpleNamespace(id=6758, text=long_text),
            # Genuinely absent file
            SimpleNamespace(id=6759, video=SimpleNamespace(file_name="Missing_Lecture.mp4", file_size=88_000_000, duration=900)),
        ]
        tgt_msgs = [
            SimpleNamespace(id=201, video=SimpleNamespace(file_name="6756.mp4", file_size=35_000_000, duration=480)),
            SimpleNamespace(id=202, photo=SimpleNamespace(file_size=142_000, width=1280, height=720), caption=first_cap),
            SimpleNamespace(id=203, text=first_chunk),
        ]

        missing, already_present = _filter_missing_topic_messages(src_msgs, tgt_msgs)
        self.assertEqual(already_present, 3)
        self.assertEqual([m.id for m in missing], [6759])

    def test_filter_missing_partial_media_album_queues_only_absent_items(self):
        src_album = [
            SimpleNamespace(id=101, media_group_id="g1", photo=SimpleNamespace(file_size=50_000, width=1080, height=1080), caption="Slide 1"),
            SimpleNamespace(id=102, media_group_id="g1", photo=SimpleNamespace(file_size=52_000, width=1080, height=1080), caption="Slide 2"),
            SimpleNamespace(id=103, media_group_id="g1", photo=SimpleNamespace(file_size=55_000, width=1080, height=1080), caption="Slide 3"),
            SimpleNamespace(id=104, media_group_id="g1", photo=SimpleNamespace(file_size=58_000, width=1080, height=1080), caption="Slide 4"),
        ]
        tgt_msgs = [
            SimpleNamespace(id=301, photo=SimpleNamespace(file_size=48_000, width=1080, height=1080), caption="Slide 1"),
            SimpleNamespace(id=302, photo=SimpleNamespace(file_size=49_000, width=1080, height=1080), caption="Slide 3"),
        ]
        missing, already_present = _filter_missing_topic_messages(src_album, tgt_msgs)
        self.assertEqual(already_present, 2)
        self.assertEqual([m.id for m in missing], [102, 104])
        self.assertTrue(all(m.media_group_id == "g1" for m in missing))

    def test_collect_existing_target_messages_and_normalize_topic_title(self):
        self.assertEqual(_normalize_topic_title("  Sketchy   Lectures  "), "sketchy lectures")

        class _FakeUserClient:
            async def resolve_peer(self, chat_id):
                return "peer"

            async def invoke(self, req):
                if req._name == "messages.GetReplies" and req.offset_id == 0:
                    return SimpleNamespace(
                        count=2,
                        messages=[
                            SimpleNamespace(id=501, text="hello"),
                            SimpleNamespace(id=502, text="world"),
                        ],
                    )
                return SimpleNamespace(count=2, messages=[])

            async def get_messages(self, chat_id, ids):
                return [
                    SimpleNamespace(id=501, video=SimpleNamespace(file_name="A.mp4", file_size=5_000_000, duration=100)),
                    SimpleNamespace(id=502, service="PINNED_MESSAGE"),
                ]

        existing = asyncio.run(
            _collect_existing_target_messages(_FakeUserClient(), -100999, 42, True)
        )
        self.assertEqual([m.id for m in existing], [501])

    def test_progress_and_summary_display_already_synced_without_marking_empty(self):
        progress = [
            TopicProgress(topic_id=10, title="Sketchy Lectures", status="done", uploaded_count=0, already_present_count=120, total_items=120),
            TopicProgress(topic_id=20, title="Cerebellum Hinglish", status="running", uploaded_count=15, already_present_count=80, total_items=120),
        ]
        pct = calculate_clone_percent(True, 2, 2, progress)
        # Meta(10) + Topics(10) + Topic10(40) + Topic20(40 * 95/120 = 31.67) = 92%
        self.assertEqual(pct, 92)

        transfer = TransferStatus(
            stage="analyzing",
            topic_title="Cerebellum Hinglish",
            detail_note="Sync analysis: 80 already in target · 40 missing to upload",
        )
        text = format_clone_progress_text("Target Group", pct, "Cloned Name", progress, transfer=transfer)
        self.assertIn("Analyzing Target Topic for Missing Files", text)
        self.assertIn("Already synced (`120` present)", text)
        self.assertIn("`200` already present", text)

        summary = format_completion_summary(
            "Source Group",
            "Target Group",
            ["Name"],
            [
                TopicProgress(topic_id=10, title="Sketchy Lectures", status="done", uploaded_count=0, already_present_count=120, total_items=120),
                TopicProgress(topic_id=20, title="Cerebellum Hinglish", status="done", uploaded_count=40, already_present_count=80, total_items=120),
            ],
            elapsed_seconds=180,
        )
        self.assertIn("Already Present:", summary)
        self.assertIn("`200` item(s) (duplicates skipped)", summary)
        self.assertIn("Already synced (`120` present)", summary)
        self.assertNotIn("Empty (kept clean)", summary)

    def test_plan_ordered_sync_exact_prefix_tail_resume_zero_deletions(self):
        src = [
            SimpleNamespace(id=101, video=SimpleNamespace(file_name=f"Lec_{i}.mp4", file_size=10_000_000 + i, duration=300 + i))
            for i in range(1, 6)
        ]
        tgt = [
            SimpleNamespace(id=500 + i, video=SimpleNamespace(file_name=f"Lec_{i}.mp4", file_size=10_000_000 + i, duration=300 + i))
            for i in range(1, 4)
        ]
        plan = _plan_ordered_topic_sync(src, tgt)
        self.assertIsInstance(plan, TopicSyncPlan)
        self.assertTrue(plan.in_exact_order)
        self.assertEqual(plan.already_present_count, 3)
        self.assertEqual(plan.delete_target_ids, [])
        self.assertEqual([m.video.file_name for m in plan.missing_messages], ["Lec_4.mp4", "Lec_5.mp4"])

    def test_plan_ordered_sync_middle_gap_trims_out_of_order_suffix_for_exact_sequence(self):
        # Source: [A, B, C, D, E]; Target: [A, C, D] (B was missed earlier)
        # To maintain exact source sequence on Telegram, keep [A], delete [C, D], upload [B, C, D, E]
        def _vid(mid, name, size):
            return SimpleNamespace(id=mid, video=SimpleNamespace(file_name=name, file_size=size, duration=400))

        src = [
            _vid(1, "A.mp4", 11_000_000),
            _vid(2, "B.mp4", 12_000_000),
            _vid(3, "C.mp4", 13_000_000),
            _vid(4, "D.mp4", 14_000_000),
            _vid(5, "E.mp4", 15_000_000),
        ]
        tgt = [
            _vid(901, "A.mp4", 11_000_000),
            _vid(902, "C.mp4", 13_000_000),
            _vid(903, "D.mp4", 14_000_000),
        ]
        plan = _plan_ordered_topic_sync(src, tgt)
        self.assertFalse(plan.in_exact_order)
        self.assertEqual(plan.already_present_count, 1)
        self.assertEqual(plan.repost_count, 2)
        self.assertEqual(plan.stray_delete_target_ids, [])
        self.assertEqual(plan.delete_target_ids, [902, 903])
        # Only truly absent B & E are downloaded/uploaded; C & D are forwarded in-target without sender name
        self.assertEqual([m.video.file_name for m in plan.missing_messages], ["B.mp4", "E.mp4"])
        self.assertEqual(
            [(a.action, a.source_msg.video.file_name, a.target_msg_ids) for a in plan.actions],
            [
                ("upload", "B.mp4", []),
                ("repost", "C.mp4", [902]),
                ("repost", "D.mp4", [903]),
                ("upload", "E.mp4", []),
            ],
        )

    def test_plan_ordered_sync_deletes_only_stray_duplicates_and_keeps_ordered_items(self):
        # Source: [A, B, C, D]; Target: [A1, B1, A2(dup), B2(dup), C1]
        # Optimal exact-sequence plan: keep [A1, B1, C1], delete ONLY [A2, B2], upload ONLY [D]
        def _doc(mid, name, size):
            return SimpleNamespace(id=mid, document=SimpleNamespace(file_name=name, file_size=size))

        src = [_doc(1, "A.pdf", 100), _doc(2, "B.pdf", 200), _doc(3, "C.pdf", 300), _doc(4, "D.pdf", 400)]
        tgt = [
            _doc(501, "A.pdf", 100),
            _doc(502, "B.pdf", 200),
            _doc(503, "A.pdf", 100),
            _doc(504, "B.pdf", 200),
            _doc(505, "C.pdf", 300),
        ]
        plan = _plan_ordered_topic_sync(src, tgt)
        self.assertEqual(plan.already_present_count, 3)
        self.assertEqual(plan.repost_count, 0)
        self.assertEqual(plan.stray_delete_target_ids, [503, 504])
        self.assertEqual(plan.delete_target_ids, [503, 504])
        self.assertEqual([m.document.file_name for m in plan.missing_messages], ["D.pdf"])

    def test_plan_ordered_sync_reorders_swapped_items_to_match_source(self):
        # Source: [A, B, C]; Target: [B1, C1, A1] -> keep A1, repost [B1, C1] without sender name (0 uploads!)
        def _doc(mid, name, size):
            return SimpleNamespace(id=mid, document=SimpleNamespace(file_name=name, file_size=size))

        src = [_doc(1, "A.pdf", 100), _doc(2, "B.pdf", 200), _doc(3, "C.pdf", 300)]
        tgt = [_doc(601, "B.pdf", 200), _doc(602, "C.pdf", 300), _doc(603, "A.pdf", 100)]
        plan = _plan_ordered_topic_sync(src, tgt)
        self.assertEqual(plan.already_present_count, 1)
        self.assertEqual(plan.repost_count, 2)
        self.assertEqual(plan.missing_messages, [])
        self.assertEqual(plan.stray_delete_target_ids, [])
        self.assertEqual(plan.delete_target_ids, [601, 602])
        self.assertEqual(
            [(a.action, a.source_msg.document.file_name, a.target_msg_ids) for a in plan.actions],
            [("repost", "B.pdf", [601]), ("repost", "C.pdf", [602])],
        )

    def test_plan_ordered_sync_preserves_caption_overflow_and_split_text_chunks(self):
        long_caption = "Caption word " * 110  # >1024 chars
        cap_parts = _split_text_chunks(long_caption, 1024)
        cap_first = cap_parts[0]
        cap_overflow = "\n".join(cap_parts[1:])

        long_text = "Body sentence " * 400  # >4096 chars
        text_parts = _split_text_chunks(long_text, 4096)

        src = [
            SimpleNamespace(id=1, photo=SimpleNamespace(file_size=120_000, width=1280, height=720), caption=long_caption),
            SimpleNamespace(id=2, text=long_text),
            SimpleNamespace(id=3, video=SimpleNamespace(file_name="Next.mp4", file_size=25_000_000, duration=300)),
        ]
        tgt = [
            SimpleNamespace(id=701, photo=SimpleNamespace(file_size=95_000, width=1280, height=720), caption=cap_first),
            SimpleNamespace(id=702, text=cap_overflow),
            SimpleNamespace(id=703, text=text_parts[0]),
            SimpleNamespace(id=704, text=text_parts[1]),
        ]
        plan = _plan_ordered_topic_sync(src, tgt)
        self.assertTrue(plan.in_exact_order)
        self.assertEqual(plan.delete_target_ids, [])
        self.assertEqual(plan.already_present_count, 2)
        self.assertEqual([m.id for m in plan.missing_messages], [3])

    def test_plan_ordered_sync_repost_preserves_caption_overflow_chunks(self):
        long_caption = "Detailed lecture notes " * 60  # >1024 chars
        cap_parts = _split_text_chunks(long_caption, 1024)
        cap_first = cap_parts[0]
        cap_overflow = "\n".join(cap_parts[1:])

        src = [
            SimpleNamespace(id=1, video=SimpleNamespace(file_name="A.mp4", file_size=10_000_000, duration=60)),
            SimpleNamespace(id=2, video=SimpleNamespace(file_name="Missing.mp4", file_size=20_000_000, duration=120)),
            SimpleNamespace(id=3, photo=SimpleNamespace(file_size=120_000, width=1280, height=720), caption=long_caption),
        ]
        tgt = [
            SimpleNamespace(id=801, video=SimpleNamespace(file_name="A.mp4", file_size=10_000_000, duration=60)),
            SimpleNamespace(id=802, photo=SimpleNamespace(file_size=95_000, width=1280, height=720), caption=cap_first),
            SimpleNamespace(id=803, text=cap_overflow),
        ]
        plan = _plan_ordered_topic_sync(src, tgt)
        self.assertEqual(plan.already_present_count, 1)
        self.assertEqual(plan.repost_count, 1)
        self.assertEqual(plan.stray_delete_target_ids, [])
        self.assertEqual([m.id for m in plan.missing_messages], [2])
        self.assertEqual(
            [(a.action, a.source_msg.id, a.target_msg_ids) for a in plan.actions],
            [("upload", 2, []), ("repost", 3, [802, 803])],
        )

    def test_delete_target_messages_chunks_by_100_and_falls_back_to_userbot(self):
        bot_calls = []
        user_calls = []

        class _FailingBot:
            name = "bot"
            async def delete_messages(self, chat_id, ids):
                bot_calls.append(len(ids))
                raise BadRequest("MESSAGE_DELETE_FORBIDDEN")

        class _WorkingUser:
            name = "user"
            async def delete_messages(self, chat_id, ids):
                user_calls.append((chat_id, len(ids)))

        ids = list(range(1, 145))  # 144 IDs -> chunks of 100 + 44
        ok = asyncio.run(_delete_target_messages(_FailingBot(), _WorkingUser(), -100999, ids))
        self.assertTrue(ok)
        self.assertEqual(bot_calls, [100, 44])
        self.assertEqual(user_calls, [(-100999, 100), (-100999, 44)])

    def test_repost_target_messages_without_sender_prefers_hide_sender_name_then_raw_drop_author(self):
        fwd_calls = []

        class _HideSenderBot:
            name = "bot1"
            async def forward_messages(
                self, chat_id, from_chat_id, message_ids, hide_sender_name=None, **kwargs
            ):
                fwd_calls.append(
                    {
                        "chat_id": chat_id,
                        "from_chat_id": from_chat_id,
                        "message_ids": message_ids,
                        "hide_sender_name": hide_sender_name,
                        **kwargs,
                    }
                )

        ok1 = asyncio.run(
            _repost_target_messages_without_sender(
                _HideSenderBot(), None, -100777, [902], True, 55
            )
        )
        self.assertTrue(ok1)
        self.assertEqual(len(fwd_calls), 1)
        self.assertTrue(fwd_calls[0]["hide_sender_name"])
        self.assertEqual(fwd_calls[0]["chat_id"], -100777)
        self.assertEqual(fwd_calls[0]["from_chat_id"], -100777)
        self.assertEqual(fwd_calls[0]["message_ids"], 902)
        self.assertEqual(fwd_calls[0]["message_thread_id"], 55)

        raw_reqs = []

        class _LegacyForwardBot:
            name = "bot2"
            async def forward_messages(self, chat_id, from_chat_id, message_ids):
                # Deliberately does NOT accept hide_sender_name -> triggers TypeError fallback
                return None

            async def resolve_peer(self, chat_id):
                return f"peer:{chat_id}"

            async def invoke(self, req):
                raw_reqs.append(req)
                return SimpleNamespace()

        ok2 = asyncio.run(
            _repost_target_messages_without_sender(
                _LegacyForwardBot(), None, -100777, [902, 903], True, 55
            )
        )
        self.assertTrue(ok2)
        self.assertEqual(len(raw_reqs), 1)
        self.assertEqual(raw_reqs[0]._name, "messages.ForwardMessages")
        self.assertTrue(raw_reqs[0].drop_author)
        self.assertEqual(raw_reqs[0].id, [902, 903])
        self.assertEqual(raw_reqs[0].top_msg_id, 55)

    def test_repost_target_messages_without_sender_falls_back_to_copy_message_and_copy_media_group(self):
        copy_calls = []
        album_calls = []

        class _FailingBot:
            name = "bot"
            async def forward_messages(self, **kwargs):
                raise BadRequest("CHAT_FORWARDS_RESTRICTED")

        class _CopyUser:
            name = "user"
            async def copy_message(self, **kwargs):
                copy_calls.append(kwargs)

            async def copy_media_group(self, **kwargs):
                album_calls.append(kwargs)

        ok_single = asyncio.run(
            _repost_target_messages_without_sender(
                _FailingBot(), _CopyUser(), -100888, [401, 402], True, 12,
                userbot_can_post=True, is_album=False
            )
        )
        self.assertTrue(ok_single)
        self.assertEqual([c["message_id"] for c in copy_calls], [401, 402])
        self.assertEqual(copy_calls[0]["message_thread_id"], 12)

        ok_album = asyncio.run(
            _repost_target_messages_without_sender(
                _FailingBot(), _CopyUser(), -100888, [501, 502, 503], True, 12,
                userbot_can_post=True, is_album=True
            )
        )
        self.assertTrue(ok_album)
        self.assertEqual(len(album_calls), 1)
        self.assertEqual(album_calls[0]["message_id"], 501)
        self.assertEqual(album_calls[0]["message_thread_id"], 12)

    def test_format_progress_and_summary_displays_reordered_in_target_count(self):
        tp = TopicProgress(
            topic_id=10,
            title="Lectures",
            status="running",
            uploaded_count=1,
            already_present_count=80,
            reordered_count=14,
            total_items=100,
        )
        transfer = TransferStatus(
            stage="reordering",
            topic_title="Lectures",
            msg_id=902,
            item_index=95,
            item_total=100,
            media_type="Video",
            file_name="Lecture_15.mp4",
            detail_note="Forwarding existing target file without sender name (0 download / 0 upload) & removing old copy...",
        )
        pct = calculate_clone_percent(True, 1, 1, [tp])
        self.assertGreaterEqual(pct, 90)
        prog_text = format_clone_progress_text("Target", pct, "Done", [tp], transfer=transfer)
        self.assertIn("Reordering Existing File (No Re-upload)", prog_text)
        self.assertIn("`14` reordered", prog_text)

        tp.status = "done"
        summary = format_completion_summary("Source", "Target", ["Name"], [tp], 42.0)
        self.assertIn("Reordered In-Target", summary)
        self.assertIn("forwarded without sender name", summary)

    def test_build_source_message_link_for_private_public_and_forum_topics(self):
        # Private supergroup forum topic
        self.assertEqual(
            _build_source_message_link(-1003703278154, 6465, topic_id=42, source_is_forum=True),
            "https://t.me/c/3703278154/42/6465",
        )
        # Private supergroup General topic (topic_id=1 omits /1/)
        self.assertEqual(
            _build_source_message_link(-1003703278154, 6465, topic_id=1, source_is_forum=True),
            "https://t.me/c/3703278154/6465",
        )
        # Public forum topic
        self.assertEqual(
            _build_source_message_link(
                -1003703278154, 6465, source_username="@cs50_archive", topic_id=42, source_is_forum=True
            ),
            "https://t.me/cs50_archive/42/6465",
        )
        # Public non-forum channel
        self.assertEqual(
            _build_source_message_link(
                -1003703278154, 6465, source_username="cs50_archive", topic_id=0, source_is_forum=False
            ),
            "https://t.me/cs50_archive/6465",
        )

    def test_record_failed_file_deduplicates_and_formats_live_progress_and_summary(self):
        transfer = TransferStatus(
            stage="uploading",
            topic_title="Lectures (HD)",
            msg_id=6470,
            item_index=15,
            item_total=100,
            media_type="Video",
            file_name="Lecture_15.mp4",
        )
        # Record 10 failed files (with 1 duplicate msg_id) to verify deduplication & 8-item live cap
        for i in range(10):
            msg = SimpleNamespace(
                id=6400 + i,
                video=SimpleNamespace(file_name=f"Failed_Video_{i}.mp4"),
            )
            _record_failed_file(
                transfer,
                "Lectures (HD)",
                msg,
                -1003703278154,
                topic_id=42,
                source_is_forum=True,
                reason=f"MEDIA_EMPTY_{i}",
            )
        # Duplicate of 6400 should be ignored
        _record_failed_file(
            transfer,
            "Lectures (HD)",
            SimpleNamespace(id=6400, video=SimpleNamespace(file_name="Failed_Video_0.mp4")),
            -1003703278154,
            topic_id=42,
            source_is_forum=True,
            reason="DUPLICATE",
        )
        self.assertEqual(len(transfer.failed_files), 10)

        tp = TopicProgress(
            topic_id=42,
            title="Lectures (HD)",
            status="running",
            uploaded_count=5,
            failed_count=10,
            total_items=100,
        )
        live_text = format_clone_progress_text("Target", 25, "Done", [tp], transfer=transfer)
        self.assertIn("Failed Files (10)", live_text)
        self.assertIn("showing latest 8 of 10", live_text)
        self.assertIn("https://t.me/c/3703278154/42/6409", live_text)
        self.assertIn("Failed_Video_9.mp4", live_text)
        self.assertNotIn("https://t.me/c/3703278154/42/6400", live_text)
        self.assertLess(len(live_text), 4096)

        tp.status = "failed"
        summary = format_completion_summary(
            "Source", "Target", ["Name"], [tp], 120.0, failed_files=transfer.failed_files
        )
        self.assertIn("Failed Files (10)", summary)
        self.assertIn("https://t.me/c/3703278154/42/6400", summary)
        self.assertIn("https://t.me/c/3703278154/42/6409", summary)

    def test_clone_single_message_reports_failure_reason_on_oversized_or_empty_download(self):
        oversized_msg = SimpleNamespace(
            id=9100,
            chat=SimpleNamespace(id=-1003703278154),
            video=SimpleNamespace(file_name="Huge_4K.mp4", file_size=3_000_000_000, duration=3600),
            caption=None,
            caption_entities=None,
        )
        reasons = []
        ok = asyncio.run(
            _clone_single_message(
                user_client=SimpleNamespace(),
                upload_bot=SimpleNamespace(),
                src_msg=oversized_msg,
                target_chat_id=-100999,
                target_is_forum=True,
                target_topic_id=42,
                is_premium=False,
                failure_reason_out=reasons,
            )
        )
        self.assertFalse(ok)
        self.assertEqual(len(reasons), 1)
        self.assertIn("size limit", reasons[0].lower())

        async def _empty_dl(file_name=None, progress=None):
            return None

        empty_dl_msg = SimpleNamespace(
            id=9101,
            chat=SimpleNamespace(id=-1003703278154),
            document=SimpleNamespace(file_name="Broken.pdf", file_size=1024),
            caption=None,
            caption_entities=None,
            download=_empty_dl,
        )
        reasons2 = []
        ok2 = asyncio.run(
            _clone_single_message(
                user_client=SimpleNamespace(),
                upload_bot=SimpleNamespace(),
                src_msg=empty_dl_msg,
                target_chat_id=-100999,
                target_is_forum=True,
                target_topic_id=42,
                is_premium=False,
                failure_reason_out=reasons2,
            )
        )
        self.assertFalse(ok2)
        self.assertEqual(len(reasons2), 1)
        self.assertIn("empty", reasons2[0].lower())

    def test_clone_media_group_reports_individual_failed_album_items(self):
        import tempfile

        async def _good_dl(file_name=None, progress=None):
            tf = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
            tf.write(b"fake-image-bytes")
            tf.close()
            return tf.name

        async def _bad_dl(file_name=None, progress=None):
            raise BadRequest("MEDIA_INVALID")

        msg_ok = SimpleNamespace(
            id=8001,
            chat=SimpleNamespace(id=-1003703278154),
            photo=SimpleNamespace(file_size=16),
            document=None,
            video=None,
            audio=None,
            voice=None,
            video_note=None,
            animation=None,
            sticker=None,
            caption=None,
            caption_entities=None,
            download=_good_dl,
        )
        msg_bad = SimpleNamespace(
            id=8002,
            chat=SimpleNamespace(id=-1003703278154),
            photo=SimpleNamespace(file_size=16),
            document=None,
            video=None,
            audio=None,
            voice=None,
            video_note=None,
            animation=None,
            sticker=None,
            caption=None,
            caption_entities=None,
            download=_bad_dl,
        )

        class _UploadBot:
            async def send_photo(self, *args, **kwargs):
                return SimpleNamespace(id=1)

        failed_out = []
        sent = asyncio.run(
            _clone_media_group(
                user_client=SimpleNamespace(),
                upload_bot=_UploadBot(),
                group_msgs=[msg_ok, msg_bad],
                target_chat_id=-100999,
                target_is_forum=True,
                target_topic_id=42,
                failed_items_out=failed_out,
            )
        )
        self.assertEqual(sent, 1)
        self.assertEqual(len(failed_out), 1)
        self.assertEqual(failed_out[0][0].id, 8002)
        self.assertIn("MEDIA_INVALID", failed_out[0][1])

    def test_repost_target_messages_without_sender_prefers_pyroblack_send_copy(self):
        fwd_calls = []

        class _PyroBlackBot:
            name = "pyroblack_bot"
            async def forward_messages(
                self,
                chat_id,
                from_chat_id,
                message_ids,
                message_thread_id=None,
                send_copy=None,
                **kwargs,
            ):
                fwd_calls.append(
                    {
                        "chat_id": chat_id,
                        "from_chat_id": from_chat_id,
                        "message_ids": message_ids,
                        "message_thread_id": message_thread_id,
                        "send_copy": send_copy,
                        "extra": kwargs,
                    }
                )

        ok = asyncio.run(
            _repost_target_messages_without_sender(
                _PyroBlackBot(), None, -100777, [902], True, 55
            )
        )
        self.assertTrue(ok)
        self.assertEqual(len(fwd_calls), 1)
        self.assertTrue(fwd_calls[0]["send_copy"])
        self.assertNotIn("hide_sender_name", fwd_calls[0]["extra"])
        self.assertEqual(fwd_calls[0]["message_thread_id"], 55)

    def test_pyroblack_formatted_text_polls_sync_and_clone_cleanly(self):
        src_poll_msg = SimpleNamespace(
            id=9101,
            poll=SimpleNamespace(
                question=SimpleNamespace(text="Best MTProto engine?"),
                options=[
                    SimpleNamespace(text=SimpleNamespace(text="PyroBlack")),
                    SimpleNamespace(text=SimpleNamespace(text="Legacy")),
                ],
                is_anonymous=True,
                allows_multiple_answers=False,
            ),
        )
        tgt_poll_msg = SimpleNamespace(
            id=4101,
            poll=SimpleNamespace(
                question=SimpleNamespace(text="Best MTProto engine?"),
                options=[
                    SimpleNamespace(text=SimpleNamespace(text="PyroBlack")),
                    SimpleNamespace(text=SimpleNamespace(text="Legacy")),
                ],
                is_anonymous=True,
                allows_multiple_answers=False,
            ),
        )
        plan = _plan_ordered_topic_sync([src_poll_msg], [tgt_poll_msg])
        self.assertEqual(plan.already_present_count, 1)
        self.assertEqual(plan.missing_messages, [])

        sent_polls = []

        class _PollBot:
            async def send_poll(self, **kwargs):
                sent_polls.append(kwargs)
                return SimpleNamespace(id=5001)

        ok = asyncio.run(
            _clone_single_message(
                user_client=SimpleNamespace(),
                upload_bot=_PollBot(),
                src_msg=src_poll_msg,
                target_chat_id=-100999,
                target_is_forum=True,
                target_topic_id=42,
                is_premium=False,
            )
        )
        self.assertTrue(ok)
        self.assertEqual(len(sent_polls), 1)
        self.assertEqual(sent_polls[0]["question"], "Best MTProto engine?")
        self.assertEqual(sent_polls[0]["options"], ["PyroBlack", "Legacy"])

    def test_client_pool_uses_configurable_pyroblack_max_concurrent_transmissions(self):
        from helpers.clients import ClientPool

        pool_default = ClientPool(
            primary_bot=SimpleNamespace(),
            primary_user=SimpleNamespace(),
            api_id=12345,
            api_hash="hash",
        )
        self.assertEqual(pool_default.max_concurrent_transmissions, 8)

        pool_custom = ClientPool(
            primary_bot=SimpleNamespace(),
            primary_user=SimpleNamespace(),
            api_id=12345,
            api_hash="hash",
            max_concurrent_transmissions=12,
        )
        self.assertEqual(pool_custom.max_concurrent_transmissions, 12)

    def test_normalize_legacy_peer_type_and_install_pyroblack_peer_compat(self):
        from helpers.clients import install_pyroblack_peer_compat, normalize_legacy_peer_type

        self.assertEqual(normalize_legacy_peer_type("forum"), "supergroup")
        self.assertEqual(normalize_legacy_peer_type(" FORUM "), "supergroup")
        self.assertEqual(normalize_legacy_peer_type("monoforum"), "channel")
        self.assertEqual(normalize_legacy_peer_type("direct"), "channel")
        self.assertEqual(normalize_legacy_peer_type("chat"), "group")
        self.assertEqual(normalize_legacy_peer_type("supergroup"), "supergroup")
        self.assertEqual(normalize_legacy_peer_type("user"), "user")

        def _strict_get_input_peer(peer_id, access_hash, peer_type):
            if peer_type in ("user", "bot", "group", "channel", "supergroup"):
                return (peer_id, access_hash, peer_type)
            raise ValueError(f"Invalid peer type: {peer_type}")

        storage_pkg = types.ModuleType("pyrogram.storage")
        sqlite_mod = types.ModuleType("pyrogram.storage.sqlite_storage")
        caching_mod = types.ModuleType("pyrogram.storage.caching")
        remote_mod = types.ModuleType("pyrogram.storage.remote_storage")
        sqlite_mod.get_input_peer = _strict_get_input_peer
        caching_mod.get_input_peer = _strict_get_input_peer
        remote_mod.get_input_peer = _strict_get_input_peer

        saved = {
            k: sys.modules.get(k)
            for k in (
                "pyrogram.storage",
                "pyrogram.storage.sqlite_storage",
                "pyrogram.storage.caching",
                "pyrogram.storage.remote_storage",
            )
        }
        try:
            sys.modules["pyrogram.storage"] = storage_pkg
            sys.modules["pyrogram.storage.sqlite_storage"] = sqlite_mod
            sys.modules["pyrogram.storage.caching"] = caching_mod
            sys.modules["pyrogram.storage.remote_storage"] = remote_mod

            patched_first = install_pyroblack_peer_compat()
            self.assertEqual(patched_first, 3)
            # Idempotent second call
            self.assertEqual(install_pyroblack_peer_compat(), 0)

            self.assertEqual(
                sqlite_mod.get_input_peer(-100123, 999, "forum"),
                (-100123, 999, "supergroup"),
            )
            self.assertEqual(
                caching_mod.get_input_peer(-100456, 888, "monoforum"),
                (-100456, 888, "channel"),
            )
            self.assertEqual(
                remote_mod.get_input_peer(-12345, 0, "chat"),
                (-12345, 0, "group"),
            )
            with self.assertRaises(ValueError):
                sqlite_mod.get_input_peer(1, 2, "totally_unknown")
        finally:
            for k, old_mod in saved.items():
                if old_mod is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = old_mod

    def test_migrate_legacy_session_peer_types_updates_sqlite_session_file(self):
        import sqlite3
        import tempfile
        from helpers.clients import migrate_legacy_session_peer_types

        with tempfile.TemporaryDirectory() as tmpdir:
            sess_path = os.path.join(tmpdir, "media_bot.session")
            conn = sqlite3.connect(sess_path)
            conn.execute(
                "CREATE TABLE peers (id INTEGER PRIMARY KEY, access_hash INTEGER, type TEXT NOT NULL)"
            )
            conn.executemany(
                "INSERT INTO peers (id, access_hash, type) VALUES (?, ?, ?)",
                [
                    (-100111, 1, "forum"),
                    (-100222, 2, "monoforum"),
                    (-333, 0, "chat"),
                    (-100444, 4, "supergroup"),
                    (555, 5, "user"),
                ],
            )
            conn.commit()
            conn.close()

            migrated = migrate_legacy_session_peer_types(search_dirs=[tmpdir])
            self.assertEqual(migrated, 3)

            conn2 = sqlite3.connect(sess_path)
            rows = dict(conn2.execute("SELECT id, type FROM peers").fetchall())
            conn2.close()
            self.assertEqual(
                rows,
                {
                    -100111: "supergroup",
                    -100222: "channel",
                    -333: "group",
                    -100444: "supergroup",
                    555: "user",
                },
            )
            # Re-running is a clean no-op
            self.assertEqual(migrate_legacy_session_peer_types(search_dirs=[tmpdir]), 0)

    def test_check_clone_target_permissions_recovers_from_invalid_forum_peer_type(self):
        import sqlite3
        from helpers.forward import check_clone_target_permissions
        from pyrogram.enums import ChatMemberStatus, ChatType

        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE peers (id INTEGER PRIMARY KEY, access_hash INTEGER, type TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO peers (id, access_hash, type) VALUES (?, ?, ?)",
            (-1004293572181, 42, "forum"),
        )
        conn.commit()

        attempts = {"get_chat": 0}

        class _LegacyForumBot:
            storage = SimpleNamespace(conn=conn)

            async def get_chat(self, ref):
                attempts["get_chat"] += 1
                row = conn.execute("SELECT type FROM peers WHERE id = ?", (-1004293572181,)).fetchone()
                if row and row[0] == "forum":
                    raise ValueError("Invalid peer type: forum")
                return SimpleNamespace(
                    id=-1004293572181,
                    title="Target Forum",
                    type=ChatType.SUPERGROUP,
                    is_forum=True,
                )

            async def get_chat_member(self, chat_id, user_id):
                return SimpleNamespace(
                    status=ChatMemberStatus.ADMINISTRATOR,
                    privileges=SimpleNamespace(
                        can_change_info=True,
                        can_manage_topics=True,
                        can_post_messages=True,
                        can_delete_messages=True,
                    ),
                )

        report = asyncio.run(
            check_clone_target_permissions(
                upload_bot=_LegacyForumBot(),
                user_client=None,
                target_ref=-1004293572181,
                require_topics=True,
            )
        )
        conn.close()
        self.assertTrue(report.ok, f"Expected ok=True, got error={report.error}")
        self.assertTrue(report.is_forum)
        self.assertEqual(report.chat_title, "Target Forum")
        self.assertEqual(attempts["get_chat"], 2)


if __name__ == "__main__":
    unittest.main()
