"""Print concrete Gmail and Outlook setup values for the current Jean-Marc environment.

Usage:
    uv run python scripts/print_provider_setup.py
    uv run python scripts/print_provider_setup.py --public-base-url https://your-public-host.example.com
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path


def _resolve_base_url(cli_value: str | None) -> str:
    if cli_value:
        return cli_value.rstrip("/")
    if os.environ.get("JEAN_PUBLIC_BASE_URL"):
        return os.environ["JEAN_PUBLIC_BASE_URL"].rstrip("/")
    if os.environ.get("JEAN_GMAIL_REDIRECT_URI"):
        return os.environ["JEAN_GMAIL_REDIRECT_URI"].rsplit("/connectors/providers/gmail/callback", 1)[0]
    if os.environ.get("JEAN_OUTLOOK_REDIRECT_URI"):
        return os.environ["JEAN_OUTLOOK_REDIRECT_URI"].rsplit("/connectors/providers/outlook/callback", 1)[0]
    return "http://localhost:8100"


def main() -> None:
    parser = argparse.ArgumentParser(description="Print Jean-Marc Gmail/Outlook setup values")
    parser.add_argument(
        "--public-base-url",
        default=None,
        help="Public base URL of the Jean-Marc aggregator, e.g. https://abc123.ngrok.app",
    )
    args = parser.parse_args()

    base_url = _resolve_base_url(args.public_base_url)
    gmail_redirect = f"{base_url}/connectors/providers/gmail/callback"
    gmail_webhook = f"{base_url}/connectors/providers/gmail/webhooks"
    outlook_redirect = f"{base_url}/connectors/providers/outlook/callback"
    outlook_notification = f"{base_url}/connectors/providers/outlook/notifications"
    outlook_lifecycle = f"{base_url}/connectors/providers/outlook/lifecycle"
    provider_store = os.environ.get("JEAN_PROVIDER_STORE_PATH", "jean-marc-provider-connections.json")

    print("Jean-Marc Provider Setup")
    print("========================")
    print(f"Base URL: {base_url}")
    print()
    print("Google Cloud / Gmail")
    print("--------------------")
    print(f"Authorized redirect URI: {gmail_redirect}")
    print("OAuth scopes:")
    print(f"  {os.environ.get('JEAN_GMAIL_SCOPES', 'https://www.googleapis.com/auth/gmail.readonly')}")
    print("Pub/Sub push endpoint:")
    print(f"  {gmail_webhook}")
    print("Pub/Sub topic:")
    print(f"  {os.environ.get('JEAN_GMAIL_PUBSUB_TOPIC', 'projects/<project-id>/topics/jean-marc')}")
    print()
    print("Azure App Registration / Outlook")
    print("--------------------------------")
    print(f"Redirect URI (Web): {outlook_redirect}")
    print("OAuth scopes:")
    print(
        f"  {os.environ.get('JEAN_OUTLOOK_SCOPES', 'offline_access openid profile https://graph.microsoft.com/Mail.Read')}"
    )
    print("Microsoft Graph notification URL:")
    print(f"  {outlook_notification}")
    print("Microsoft Graph lifecycle URL:")
    print(f"  {outlook_lifecycle}")
    print()
    print("Jean-Marc .env values")
    print("---------------------")
    print(f"JEAN_PUBLIC_BASE_URL={base_url}")
    print(f"JEAN_PROVIDER_STORE_PATH={provider_store}")
    print(f"JEAN_GMAIL_REDIRECT_URI={gmail_redirect}")
    print(f"JEAN_OUTLOOK_REDIRECT_URI={outlook_redirect}")
    print(f"JEAN_OUTLOOK_NOTIFICATION_URL={outlook_notification}")
    print(f"JEAN_OUTLOOK_LIFECYCLE_URL={outlook_lifecycle}")
    print()
    if base_url.startswith("http://localhost") or base_url.startswith("http://127.0.0.1"):
        print("Warning")
        print("-------")
        print("OAuth callbacks can work locally in a browser, but Gmail Pub/Sub and Microsoft Graph webhooks need a public HTTPS URL.")
        print("Use a tunnel or reverse proxy, then rerun this script with --public-base-url.")


if __name__ == "__main__":
    main()
