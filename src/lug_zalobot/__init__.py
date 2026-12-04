"""Zalo Bot MicroPie application package."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Optional, Sequence

from zalo_bot import Bot

from .app import ZaloBotApp, create_app
from .config import Settings
from .server import serve_asgi

__all__ = ["ZaloBotApp", "create_app", "main"]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lug-zalobot",
        description="Zalo Bot webhook & third-party messaging API powered by MicroPie and APSW.",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Path to .env file to load (defaults to ./.env if present)",
    )
    sub = parser.add_subparsers(dest="command")

    serve_cmd = sub.add_parser("serve", help="Run the MicroPie ASGI HTTP server (default)")
    serve_cmd.add_argument("--host", default=None, help="Bind host (default: HOST env or 0.0.0.0)")
    serve_cmd.add_argument("--port", type=int, default=None, help="Bind port (default: PORT env or 8000)")

    set_wh = sub.add_parser("set-webhook", help="Register webhook URL with Zalo Bot Platform")
    set_wh.add_argument(
        "url",
        nargs="?",
        default=None,
        help="Public HTTPS webhook URL (defaults to https://bot.lug.info.vn/webhook or WEBHOOK_URL)",
    )
    set_wh.add_argument(
        "--secret-token",
        default=None,
        help="Webhook secret token (8-256 chars; defaults to ZALO_WEBHOOK_SECRET)",
    )

    sub.add_parser("webhook-info", help="Fetch current Zalo webhook configuration")
    sub.add_parser("test-webhook", help="Trigger Zalo testWebhook against the registered URL")
    sub.add_parser("delete-webhook", help="Delete the registered Zalo webhook")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> None:
    """CLI entrypoint for running the MicroPie server or managing Zalo webhooks."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    settings = Settings.from_env(env_file=args.env_file)
    cmd = args.command or "serve"

    if cmd == "serve":
        host = getattr(args, "host", None) or settings.host
        port = getattr(args, "port", None) or settings.port
        app = create_app(settings=settings)
        try:
            asyncio.run(serve_asgi(app, host=host, port=port))
        except KeyboardInterrupt:
            pass
        return

    if not settings.bot_token:
        print("Error: ZALO_BOT_TOKEN environment variable is required.", file=sys.stderr)
        raise SystemExit(1)

    bot = Bot(token=settings.bot_token, base_url=settings.zalo_base_url)

    if cmd == "set-webhook":
        secret = args.secret_token or settings.webhook_secret
        if not secret or not (8 <= len(secret) <= 256):
            print(
                "Error: secret token must be 8-256 characters (pass --secret-token or set ZALO_WEBHOOK_SECRET).",
                file=sys.stderr,
            )
            raise SystemExit(1)
        target_url = args.url or settings.webhook_url
        ok = bot.set_webhook(url=target_url, secret_token=secret)
        print(json.dumps({"ok": ok, "url": target_url}))
    elif cmd == "webhook-info":
        info = bot.get_webhook_info()
        print(info.to_json() if info else json.dumps({}))
    elif cmd == "test-webhook":
        result = bot.test_webhook()
        print(json.dumps(result))
    elif cmd == "delete-webhook":
        ok = bot.delete_webhook()
        print(json.dumps({"ok": ok}))
