# SavedContent Extruder — Deployment & `/clonechat` Usage Guide

---

## 1) First-time Setup

1. Extract the deploy ZIP and open `config.env`.
2. Fill in `API_ID`, `API_HASH`, `BOT_TOKEN`, and `SESSION_STRING`.
3. *(Optional)* Add `EXTRA_BOT_TOKENS` or `EXTRA_SESSION_STRINGS` (comma-separated) if you want multiple upload bots or reader accounts selectable in `/clonechat`.
4. Start the container:

```sh
docker compose up -d --build --remove-orphans
docker compose logs -f
```

---

## 2) Using `/clonechat` (Step-by-Step)

### Step 1: Target Group Admin Setup
In your target Telegram Group / Forum (enable Topics in Group Settings if cloning a Forum), add **both your Upload Bot and Userbot** as Administrators and enable:
- **Change Group Info**
- **Manage Topics**
- **Post Messages**
- **Delete Messages**

### Step 2: Select Upload Bot & Userbot Account
Send `/clonechat` in private chat with your bot:
1. Tap your Upload Bot (e.g., `@MyUploadBot`).
2. Tap your Userbot Account (e.g., `Account 1 (+91••••42)`).

### Step 3: Paste Source Link & Pick Topics
1. Send the source chat `@username`, `-100...` ID, or `t.me` link (including private `https://t.me/c/...` links).
2. If the source is a Forum, tap specific topics (marked `[OK]`) or tap **Select All**, then tap **Done ->**.

### Step 4: Send Target Group & Clone
1. Send your Target Group link/ID (or tap **Use Configured Chat** if `FORWARD_CHAT_ID` is set).
2. Review the verified permissions summary and tap **Start Clone ->**.
3. Watch live progress (`Meta + Topics + Files`) until **Batch Completed!** appears.

---

## 3) Other Commands

- `/dl https://t.me/c/123456789/10` — Single post
- `/bdl https://t.me/c/123456789/3 https://t.me/c/123456789/250` — Batch range
- `/dls https://t.me/username/s/12` — Single story
- `/bdls https://t.me/username/s/10 https://t.me/username/s/25` — Batch stories
- `/killall` — Cancel active clone/download tasks
- `/cleanup` — Clean temp files
- `/stats` / `/logs` — Diagnostics
