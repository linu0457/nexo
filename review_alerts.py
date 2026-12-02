"""Review alerts: sends a Discord message when you get a new review (or a review changes).

READ ONLY on Eldorado. Reviews are read from your finished orders
(state Received and Completed), where the buyer's feedback is stored.
Each message shows: good/bad review and what the buyer wrote.

In .env:
  REVIEW_WEBHOOK_URL=<webhook of the channel for reviews>   (optional)
      If not set, DISCORD_WEBHOOK_URL (your orders channel) is used.
  REVIEW_POLL_SECONDS=60                                     (optional)
  SHOP_NAME, FOOTER_ICON_URL                                 (shared with the other scripts)
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID                       (optional)

Run:  py review_alerts.py
Stop: Ctrl+C
"""
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

from apierror import api_error_text
from eldorado_client import EldoradoClient

load_dotenv()

STATE_FILE = Path("reviews_state.json")
POLL_SECONDS = int(os.getenv("REVIEW_POLL_SECONDS", "60"))
WEBHOOK = os.getenv("REVIEW_WEBHOOK_URL") or os.getenv("DISCORD_WEBHOOK_URL")
SHOP_NAME = os.getenv("SHOP_NAME", "Eldorado Orders")
FOOTER_ICON_URL = os.getenv("FOOTER_ICON_URL")
STATES = ["Received", "Completed"]
GREEN, RED = 0x2ECC71, 0xE74C3C
STATE_FORMAT = 2                     # the saved signatures were made with this version of signature() (see main)
STATE_FORMAT_KEY = "__format__"      # stored next to the order ids in reviews_state.json (never an order id)

# ---------- fetching ----------

def fetch_reviewed_orders(client):
    """Orders (newest first, first 50 per state) that have a review."""
    found = {}
    for state in STATES:
        data = client.request(
            "GET",
            "/api/v1/orders/me/seller/orders",
            params={
                "displayFilter": "DisplaySellingOrders",
                "orderState": state,
                "isAscendingDateOrder": "false",
                "pageSize": 50,
            },
        ) or {}
        for o in data.get("results") or []:
            if o.get("id") and o.get("review"):
                found[o["id"]] = o
    return list(found.values())


def rating_of(r):
    """'Positive', 'Negative' or '' (not known). Eldorado's current field is reviewRating (always there); feedbackRating is the
    old one, which can be missing - reading only that one made every review look like '?'."""
    for key in ("reviewRating", "feedbackRating"):
        v = r.get(key)
        if isinstance(v, bool):
            return "Positive" if v else "Negative"
        s = str(v or "").strip().lower()
        if s in ("positive", "good", "like", "thumbsup"):
            return "Positive"
        if s in ("negative", "bad", "dislike", "thumbsdown"):
            return "Negative"
    return ""


def tags_of(r):
    """The tags of a review: reviewTags (current) or feedbackTags (old, deprecated)."""
    return r.get("reviewTags") or r.get("feedbackTags") or []


def signature(o):
    r = o["review"]
    return json.dumps(
        [rating_of(r), r.get("reviewMessage"), r.get("isReviewMessageVisible"), tags_of(r)],
        sort_keys=True,
    )


# ---------- messages ----------

def pretty_tag(tag):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(tag))  # FastDelivery -> Fast Delivery


def build_message(o, updated=False):
    """Returns (plain_text, discord_embed)."""
    r = o.get("review") or {}
    details = o.get("orderOfferDetails") or {}
    rating = rating_of(r) or "?"
    positive = rating == "Positive"
    item = str(details.get("offerTitle") or details.get("gameCategoryTitle") or "?").replace("`", "'")
    buyer = o.get("buyerUsername", "?")
    tags = ", ".join(pretty_tag(t) for t in tags_of(r)) or "None"
    message = (r.get("reviewMessage") or "").strip()
    if len(message) > 1000:
        message = message[:997] + "..."

    title = f"Review Updated ({rating})" if updated else f"New {rating} Review"
    verdict = "Good review" if positive else ("Bad review" if rating == "Negative" else "Review")

    if message:
        label = "Review" if r.get("isReviewMessageVisible", True) else "Review (hidden on Eldorado)"
        body = "\n".join("> " + line for line in message.splitlines())
    else:
        label, body = "Review", "> *No written message*"

    desc = (
        f"**{verdict}**\n\n"
        f"Item: `{item}`\n"
        f"Rating: `{rating}`\n"
        f"Tags: `{tags}`\n"
        f"\n"
        f"**Buyer:** {buyer}\n"
        f"**Order ID:** `{o.get('id')}`\n"
        f"\n"
        f"**{label}:**\n{body}"
    )

    text = (
        f"{title}\n{verdict}\nItem: {item}\nRating: {rating}\nTags: {tags}\nBuyer: {buyer}\n"
        f"Order ID: {o.get('id')}\n{label}: {message or '(no written message)'}"
    )

    footer = {"text": SHOP_NAME}
    if FOOTER_ICON_URL:
        footer["icon_url"] = FOOTER_ICON_URL
    embed = {
        "title": title,
        "description": desc,
        "color": GREEN if positive else RED,
        "footer": footer,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    return text, embed


def notify(text, embed=None):
    print(text + "\n" + "-" * 30, flush=True)

    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if token and chat_id:
        try:
            requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": text},
                timeout=10,
            )
        except requests.RequestException as e:
            print("Telegram error:", type(e).__name__)

    if WEBHOOK:
        payload = {"embeds": [embed]} if embed else {"content": text}
        try:
            r = requests.post(WEBHOOK, json=payload, timeout=10)
            if r.status_code >= 400:
                print("Discord error:", r.status_code)
        except requests.RequestException as e:
            print("Discord error:", type(e).__name__)


# ---------- state + main loop ----------

def load_state():
    try:
        d = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return None  # None = first run
    if isinstance(d.get("reviews"), dict):
        return d["reviews"]  # file format with extra data
    return d


def save_state(seen):
    STATE_FILE.write_text(json.dumps(seen))


def migrate_state(client, seen):
    """The signature now reads the current rating field (reviewRating). Remember the reviews as they are NOW without sending
    anything, so the older reviews are not announced a second time as "Review Updated". True when the state was changed."""
    if seen.get(STATE_FORMAT_KEY) == STATE_FORMAT:
        return False
    for o in fetch_reviewed_orders(client):
        if o["id"] in seen:
            seen[o["id"]] = signature(o)
    seen[STATE_FORMAT_KEY] = STATE_FORMAT
    return True


def check_once(client, seen, send=notify):
    for o in fetch_reviewed_orders(client):
        oid, sig = o["id"], signature(o)
        if oid not in seen:
            send(*build_message(o))
        elif seen[oid] != sig:
            send(*build_message(o, updated=True))
        seen[oid] = sig
    return seen


def main():
    client = EldoradoClient()
    seen = load_state()

    if seen is None:
        # First run: remember existing reviews without sending notifications
        seen = {o["id"]: signature(o) for o in fetch_reviewed_orders(client)}
        seen[STATE_FORMAT_KEY] = STATE_FORMAT
        save_state(seen)
        print(f"Started. Remembering {len(seen) - 1} existing reviews (no notifications for them).")
    else:
        if migrate_state(client, seen):
            save_state(seen)
            print("Updated the remembered reviews to the new format (no messages sent for them).")
        print(f"Started. {len(seen) - (1 if STATE_FORMAT_KEY in seen else 0)} reviews remembered.")

    print(f"Checking every {POLL_SECONDS} seconds. Stop with Ctrl+C.")
    delay = POLL_SECONDS
    while True:
        try:
            before = json.dumps(seen, sort_keys=True)
            seen = check_once(client, seen)
            if json.dumps(seen, sort_keys=True) != before:
                save_state(seen)
            delay = POLL_SECONDS
        except requests.HTTPError as e:
            print(api_error_text(e) + ". Retrying shortly.")
            delay = min(delay * 2, 30)
        except requests.RequestException as e:
            print(f"Network error ({type(e).__name__}). Retrying shortly.")
            delay = min(delay * 2, 30)
        time.sleep(delay)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
