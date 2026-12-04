# lug-zalobot

Zalo Bot service built with **MicroPie** (ASGI web framework), **python-zalo-bot**, and **APSW** (SQLite).

## Features

- **Zalo Webhook (`POST /webhook`)**: Receives incoming Zalo Bot events (verifying `X-Bot-Api-Secret-Token` when `ZALO_WEBHOOK_SECRET` is configured), stores the user's `user_id`, `chat_id`, `display_name`, and `phone_number` in SQLite via `apsw`.
- **Phone Number Capture**:
  - Zalo Bot Platform (`bot-api.zapps.me`) does not automatically expose a user's phone number in webhook `from` payloads for privacy reasons.
  - When a user first messages the bot without a stored phone number, the service saves their `user_id` & `chat_id` immediately and (when `AUTO_REPLY=true`) prompts them to send their phone number.
  - Any phone number sent in chat (e.g. `0912345678`, `+84 912 345 678`, `84912345678`) or present in structured payload fields is normalized to canonical E.164 format (`+84912345678`) and saved.
- **Third-Party Send API (`POST /send` or `POST /api/send`)**: Allows external applications to send a message to a registered user by phone number.
- **User Lookup API (`GET /users`, `GET /users/<phone>`)**: Lists registered users or fetches a user by phone number.
- **Zero Extra Dependencies**: Runs directly via the built-in `asyncio` + `h11` ASGI server (`lug-zalobot serve`), or via any external ASGI server targeting `lug_zalobot.asgi:app`.

## Configuration

| Environment Variable | Default | Description |
| --- | --- | --- |
| `ZALO_BOT_TOKEN` | `""` | Zalo Bot token from `https://bot.zapps.vn` |
| `ZALO_BASE_URL` | `https://bot-api.zapps.me` | Optional Zalo Bot API base URL |
| `ZALO_WEBHOOK_SECRET` | `""` | Secret token (8-256 chars) checked against `X-Bot-Api-Secret-Token` |
| `API_KEY` | `""` | Optional key required via `X-API-Key` or `Authorization: Bearer` on `/send` and `/users` |
| `DB_PATH` | `~/mise-data/lug-zalobot/zalobot.db` | SQLite database file path (supports `~` expansion) |
| `HOST` | `0.0.0.0` | Server bind host |
| `PORT` | `8000` | Server bind port |
| `AUTO_REPLY` | `true` | Auto-prompt users without a phone number and confirm when saved |

## Usage

### 1. Configure `.env`

```bash
cp .env.example .env
# Edit .env and fill in ZALO_BOT_TOKEN, ZALO_WEBHOOK_SECRET, API_KEY, etc.
```

`lug-zalobot` automatically loads `.env` from the current directory (or you can pass `--env-file /path/to/.env`).

### 2. Run as a `uv` daemon via `mise` / `pitchfork`

```bash
mise trust
mise run dev                 # Starts the zalobot uv daemon and opens pitchfork TUI

# Or manage the daemon directly:
mise daemons start zalobot
mise daemons status
mise daemons logs zalobot
mise daemons stop zalobot
```

### 3. Or run in the foreground

```bash
uv run --env-file .env lug-zalobot serve --host 0.0.0.0 --port 8000
```

### 4. Register your public HTTPS webhook URL with Zalo

```bash
uv run --env-file .env lug-zalobot set-webhook https://your-public-domain.com/webhook
uv run --env-file .env lug-zalobot webhook-info
uv run --env-file .env lug-zalobot test-webhook
```

### 5. Trigger a Zalo message from a third-party app

```bash
curl -X POST http://localhost:8000/send \
  -H "Content-Type: application/json" \
  -H "X-API-Key: my-third-party-api-key" \
  -d '{
    "phone": "0912345678",
    "message": "Hello from third-party app!"
  }'
```

### 6. Inspect stored users

```bash
curl -H "X-API-Key: my-third-party-api-key" \
  "http://localhost:8000/users?phone=0912345678"
```
