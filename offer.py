"""Adds accounts to an offer you ALREADY have on Eldorado (like "+ Add additional account").

Every key in keys.txt (one per line) is added as one extra account to your existing
offer (the one with "netflix" and "12 month" in the title). The key is put in the FIRST field (Login); Password
and all other required fields are filled with "Scroll Down". The text of additional_info.txt is used as Additional
info (the key is not put in it: a {KEY} line in an old text is left out). The changes are REAL and visible on Eldorado
immediately.

  py offer.py          -> preview only (nothing is changed)
  py offer.py test     -> add ONLY the first key
  py offer.py go       -> add ALL keys in keys.txt
  py offer.py auto     -> keep running and top up the stock by itself: it keeps the stock at
                          the target (default 100) by adding keys from keys.txt as they sell
  Options: --from "netflix,12 month"   (words in the title of the offer, all must fit; default netflix,12 month)
           --target 100  --batch 1  --every 10   (auto mode: wanted stock, smallest top-up,
                                                  seconds between checks)

Keys that were added successfully are moved from keys.txt to keys_used.txt.
Add new keys to keys.txt at any time, also while auto mode is running.
In auto mode a Discord message is sent after every refill (and when it runs out of keys or stops).
Channel: REFILL_WEBHOOK_URL in .env, otherwise DISCORD_WEBHOOK_URL.
"""
import argparse
import json
import os
import re
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

from eldorado_client import EldoradoClient
from ret_tekst import fix_all

load_dotenv()
WEBHOOK = os.getenv("REFILL_WEBHOOK_URL") or os.getenv("DISCORD_WEBHOOK_URL")
SHOP_NAME = os.getenv("SHOP_NAME", "Eldorado Orders")
FOOTER_ICON_URL = os.getenv("FOOTER_ICON_URL")
GREEN, AMBER, RED = 0x2ECC71, 0xF39C12, 0xE74C3C
LOW_KEYS = 10  # the message turns orange when this few keys or fewer are left

KEYS_FILE = Path("keys.txt")
USED_FILE = Path("keys_used.txt")
INFO_FILE = Path("additional_info.txt")
PLACEHOLDER = "{KEY}"


def find_offer_id(client, word):
    """Finds YOUR offer by words in its TITLE (several words separated by comma: all must be in the title).
    If more than one offer fits, it stops instead of picking one - so keys never land on the wrong offer."""
    words = [w.strip().lower() for w in word.split(",") if w.strip()]
    hits = []
    for state in ("Active", "Paused"):
        page = 1
        while True:
            data = client.request("GET", "/api/flexibleOffers/me/search",
                                  params={"offerState": state, "category": "Account",
                                          "pageIndex": page, "pageSize": 50}) or {}
            for o in data.get("results") or []:
                title = (o.get("offerTitle") or json.dumps(o)).lower()
                if all(w in title for w in words) and o["id"] not in [h[0] for h in hits]:
                    hits.append((o["id"], o.get("offerTitle")))
            if page >= (data.get("totalPages") or 1) or page >= 50:
                break
            page += 1
    if len(hits) == 1:
        return hits[0][0]
    if len(hits) > 1:
        raise SystemExit(f"STOPPED: more than one offer fits '{word}': " + " | ".join(str(h[1]) for h in hits) +
                         ". Use --from with more words from the title, e.g. --from \"netflix,12 month\".")
    raise SystemExit(f"No account offer containing '{word}' found.")


INBOX_FILE = Path("keys_inbox.txt")  # keys uploaded on the website land here; only this script writes keys.txt


def absorb_inbox():
    """Moves keys uploaded from the dashboard (keys_inbox.txt) into keys.txt."""
    tmp = Path("keys_inbox.merging")
    try:
        if not tmp.exists():
            if not INBOX_FILE.exists():
                return
            INBOX_FILE.replace(tmp)  # atomic: the website starts a fresh inbox file from here
        new = [l.strip() for l in tmp.read_text(encoding="utf-8").splitlines() if l.strip()]
        if new:
            have = KEYS_FILE.read_text(encoding="utf-8") if KEYS_FILE.exists() else ""
            with KEYS_FILE.open("a", encoding="utf-8") as f:
                if have and not have.endswith("\n"):
                    f.write("\n")
                f.writelines(k + "\n" for k in new)
            print(f"Picked up {len(new)} keys uploaded from the website.", flush=True)
        tmp.unlink()
    except OSError as e:
        print("Could not read the website's key inbox yet:", type(e).__name__, flush=True)


def read_keys():
    absorb_inbox()
    if not KEYS_FILE.exists():
        raise SystemExit("keys.txt not found. Create it with one key per line.")
    lines = [l.strip() for l in KEYS_FILE.read_text(encoding="utf-8").splitlines()]
    return [l for l in lines if l and not l.startswith("#")]  # lines starting with # are notes


def read_info():
    text = INFO_FILE.read_text(encoding="utf-8").rstrip() if INFO_FILE.exists() else ""
    if not text.strip():
        raise SystemExit(f"{INFO_FILE.name} is missing or empty (Eldorado needs an Additional info text).")
    return text


PAUSE_ON_ERROR = 300   # seconds to wait when Eldorado refuses keys (limit per round)
FILL = "Scroll Down"   # shown in the password/email/MFA fields (the key itself is in the first field, Login)


MAX_INFO = 1000   # Eldorado: Additional info may be at most 1000 characters


def tidy_info(text):
    """Removes what only takes up room: Windows line breaks, spaces at line ends, extra blank lines."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(l.rstrip() for l in text.split("\n"))
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def strip_key_block(text):
    """The key is in the Login field, never in Additional info. An old text that still has {KEY} in it loses that line,
    and a short heading right above it that mentions the key (like "Your Key"), so no empty heading is left behind."""
    if PLACEHOLDER not in text:
        return text
    out = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if PLACEHOLDER in line:
            j = len(out) - 1
            while j >= 0 and not out[j].strip():
                j -= 1
            if j >= 0 and len(out[j].strip()) <= 40 and "key" in out[j].lower():
                out = out[:j]
            continue
        out.append(line)
    return "\n".join(out)


def final_info(text):
    """The Additional info text exactly as it is sent to Eldorado. The old tutorial link (elitekeys.site/s/nexoshop) and the old
    step 3 ("... using your email ...") are always replaced by the new wording, even if a text file on the VPS was not corrected yet."""
    return tidy_info(fix_all(strip_key_block(text))[0])


def check_info_length(info, key=None):
    n = len(final_info(info))
    if n > MAX_INFO:
        raise SystemExit(f"STOPPED: additional_info.txt is too long. The text is {n} characters, but "
                         f"Eldorado allows at most {MAX_INFO}. Shorten additional_info.txt by at least {n - MAX_INFO} "
                         f"characters (or remove blank lines) and start again.")
    return n


def account_body(info, key, fill=FILL):
    """One account slot: the KEY is the first field (Login); the other fields hold the filler.
    The key is NOT put in Additional info (a {KEY} line in an old text is left out)."""
    return {"structuredDetails": {
        "accountDetails": {"accountLogin": key, "accountPassword": fill},
        "emailDetails": {"emailProviderUrl": fill, "emailLogin": fill, "emailPassword": fill},
        "mfaDetails": {"mfaLogin": fill, "mfaPassword": fill},
        "additionalInfo": final_info(info),
    }}


def mark_used(done):
    rest = [l for l in KEYS_FILE.read_text(encoding="utf-8").splitlines() if l.strip() and l.strip() not in done]
    with USED_FILE.open("a", encoding="utf-8") as f:
        f.writelines(k + "\n" for k in done)
    KEYS_FILE.write_text("\n".join(rest) + ("\n" if rest else ""), encoding="utf-8")


def quantity(client, offer_id):
    return ((client.request("GET", f"/api/flexibleOffers/{offer_id}/private") or {}).get("offer") or {}).get("quantity")


def add_keys(client, offer_id, info, keys):
    """Adds the keys one by one. Returns (added_keys, error_code_or_None). Moves added keys to keys_used.txt."""
    done, error = [], None
    if keys:
        check_info_length(info, max(keys, key=len))
    try:
        for key in keys:
            try:
                try:
                    client.request("POST", f"/api/flexibleOffersUser/me/offers/{offer_id}/secretDetails",
                                   json=account_body(info, key))
                except requests.HTTPError as e0:
                    # if Eldorado does not accept the text in some field, fall back to the old "." filler
                    if e0.response is not None and e0.response.status_code in (400, 422) and "maximum length" not in e0.response.text:
                        print(f"Eldorado did not accept '{FILL}' in the fields ({e0.response.status_code}), retrying with '.'")
                        client.request("POST", f"/api/flexibleOffersUser/me/offers/{offer_id}/secretDetails",
                                       json=account_body(info, key, "."))
                    else:
                        raise
            except requests.HTTPError as e:
                error = e.response.status_code if e.response is not None else "?"
                body = e.response.text[:600] if e.response is not None else ""
                print(f"Eldorado refused key {key}: {error} {body}")
                if error == 403:
                    print("403 means your API credentials are not allowed to add account details. "
                          "Send me this message.")
                break
            print(f"Added key {key}")
            done.append(key)
    finally:
        if done:
            mark_used(done)
            print(f"{len(done)} key(s) moved to {USED_FILE}.")
    return done, error


REFILL_LOG = Path("refill_log.json")


def log_refill(added, before, after, left):
    """Keeps a small history of refills, shown on the web dashboard."""
    try:
        try:
            log = json.loads(REFILL_LOG.read_text())
        except (OSError, ValueError):
            log = []
        log.append({"time": datetime.now(timezone.utc).isoformat(), "added": added,
                    "before": before, "after": after, "left": left})
        REFILL_LOG.write_text(json.dumps(log[-200:]))
    except OSError:
        pass


def notify(title, lines, color):
    """Sends a Discord embed (no-op without a webhook). Lines are (label, value) pairs; value None = plain text."""
    print(f"{title}: " + " | ".join(f"{l} {v}" if v is not None else l for l, v in lines), flush=True)
    if not WEBHOOK:
        return
    code = lambda v: str(v).replace("`", "'")
    desc = "\n".join(f"{l} `{code(v)}`" if v is not None else l for l, v in lines)
    footer = {"text": SHOP_NAME}
    if FOOTER_ICON_URL:
        footer["icon_url"] = FOOTER_ICON_URL
    embed = {"title": title, "description": desc, "color": color, "footer": footer,
             "timestamp": datetime.now(timezone.utc).isoformat()}
    try:
        r = requests.post(WEBHOOK, json={"embeds": [embed]}, timeout=10)
        if r.status_code >= 400:
            print("Discord error:", r.status_code)
    except requests.RequestException as e:
        print("Discord error:", type(e).__name__)


LOCK_FILE = Path("keys.lock")


class keys_lock:
    """Only one program at a time may take keys from keys.txt (12 Months and 2 Years share the same file),
    so they can never add the same key twice. A lock left behind by a crash is ignored after 5 minutes."""

    def __enter__(self):
        t0 = time.time()
        while True:
            try:
                os.close(os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except FileExistsError:
                try:
                    if time.time() - LOCK_FILE.stat().st_mtime > 300:
                        LOCK_FILE.unlink()
                        continue
                except OSError:
                    pass
                if time.time() - t0 > 600:
                    raise SystemExit("keys.txt has been locked by another program for more than 10 minutes.")
                time.sleep(0.5)

    def __exit__(self, *a):
        try:
            LOCK_FILE.unlink()
        except OSError:
            pass


def only_one_copy(port=47234):
    global _LOCK
    _LOCK = socket.socket()
    try:
        _LOCK.bind(("127.0.0.1", port))
        _LOCK.listen(1)
    except OSError:
        raise SystemExit("offer.py auto is ALREADY running on this computer (another window?).")


_LOCK = None
RESTOCK_CONFIG = Path("auto_restock.json")   # made by the dashboard's Auto restock page


def _managed_entry(offer_id):
    """("ok", entry) while the offer is on the Auto restock list, ("gone", None) once it was taken off, ("unknown", None) when the
    list cannot be read right now (then nothing changes)."""
    try:
        data = json.loads(RESTOCK_CONFIG.read_text(encoding="utf-8"))
        for e in data.get("entries") or []:
            if e.get("id") == offer_id:
                t = int(e["target"])
                return ("ok", e) if 1 <= t <= 9999 else ("unknown", None)
        return "gone", None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return "unknown", None


def managed_target(offer_id):
    """For programs started by the Auto restock page: ("ok", max_stock) while the offer is on the list, ("gone", None) once it was
    taken off, ("unknown", None) when the list cannot be read right now (then nothing changes)."""
    state, e = _managed_entry(offer_id)
    return (state, int(e["target"])) if state == "ok" else (state, None)


INFO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,60}\.txt$")


def managed_info(offer_id):
    """The Additional info file the Auto restock page chose for this offer ('' when it did not say)."""
    state, e = _managed_entry(offer_id)
    name = e.get("info_file") if state == "ok" else ""
    return name if isinstance(name, str) and INFO_NAME_RE.match(name) else ""


def load_info_named(name):
    """Reads another Additional info file. Returns (text, '') or (None, why). Never stops the program."""
    f = next((b / name for b in (Path.cwd(), Path(__file__).resolve().parent) if (b / name).is_file()), None)
    if f is None:
        return None, f"{name} was not found"
    text = f.read_text(encoding="utf-8").rstrip()
    if not text.strip():
        return None, f"{name} is empty"
    try:
        check_info_length(text)
    except SystemExit:
        return None, f"{name} is too long for Eldorado"
    return text, ""


def auto(client, offer_id, info, target, batch, every, offer_title="?", port=47234, managed=False):
    """Tops the stock up to the target, in steps of `batch` keys.
    managed=True (started by the Auto restock page): the max stock is read from auto_restock.json every round, and the program
    stops by itself (between two rounds, never in the middle of adding keys) when the offer is taken off the list."""
    only_one_copy(port)
    print(f"Auto mode: keeping the stock at {target}. When it is {batch} or more below, "
          f"I add keys from keys.txt. Checking every {every} seconds. Stop with Ctrl+C.")
    warned = False
    delay = every
    pause_after_error = False
    info_name, bad_info = INFO_FILE.name, set()
    while True:
        if managed:
            state, new_target = managed_target(offer_id)
            if state == "gone":
                print("This offer was taken off the Auto restock page. Stopping.", flush=True)
                return
            if state == "ok" and new_target != target:
                print(f"New max stock from the Auto restock page: {target} -> {new_target}.", flush=True)
                target, warned = new_target, False
            if state == "ok":
                fname = managed_info(offer_id)
                if fname and fname != info_name and fname not in bad_info:
                    new_text, why = load_info_named(fname)
                    if new_text is None:
                        bad_info.add(fname)
                        print(f"The Auto restock page chose {fname}, but {why}. Keeping {info_name}.", flush=True)
                    else:
                        print(f"New Additional info text from the Auto restock page: {info_name} -> {fname}.", flush=True)
                        info, info_name = new_text, fname
                elif fname == info_name:
                    bad_info.clear()
        try:
            stock = quantity(client, offer_id)
            if stock is None:
                print("Could not read the stock number. Retrying.")
            else:
                missing = target - stock
                wanted = (missing // batch) * batch if missing >= batch else 0
                lock = keys_lock() if wanted > 0 else None
                if lock:
                    lock.__enter__()
                try:
                    if wanted > 0:
                        keys = read_keys()
                        take = min(wanted, (len(keys) // batch) * batch)
                        if take == 0:
                            if not warned:
                                print(f"Stock is {stock} but keys.txt has fewer than {batch} keys. "
                                      "Add more keys to keys.txt, I will pick them up.")
                                notify("Out of Keys", [
                                    ("Item:", offer_title),
                                    ("Stock:", f"{stock} / {target}"),
                                    ("Keys left:", len(keys)),
                                    ("**Add more keys to keys.txt, the refill continues by itself.**", None),
                                ], RED)
                                warned = True
                        else:
                            warned = False
                            print(f"Stock is {stock} (target {target}). Adding {take} key(s).")
                            done, error = add_keys(client, offer_id, info, keys[:take])
                            if done:
                                time.sleep(3)
                                after = quantity(client, offer_id)
                                left = len(read_keys())
                                if after is not None and after < stock + len(done):
                                    notify("Auto Refill STOPPED", [
                                        ("Item:", offer_title),
                                        ("Added:", f"{len(done)} keys"),
                                        (f"Stock did not go up ({stock} -> {after}). Eldorado does not raise the "
                                         "stock by itself, so the refill was stopped.", None),
                                        ("Keys left:", left),
                                    ], RED)
                                    raise SystemExit(
                                        f"STOPPED: I added {len(done)} key(s), but the stock went {stock} -> {after}. "
                                        "Eldorado does not raise the stock number by itself, so I stop here "
                                        "instead of adding more keys by mistake. Send me this message.")
                                log_refill(len(done), stock, after, left)
                                notify("Stock Refilled", [
                                    ("Item:", offer_title),
                                    ("Added:", f"{len(done)} key{'s' if len(done) != 1 else ''}"),
                                    ("Stock:", f"{stock} → {after if after is not None else '?'}"),
                                    ("", None),
                                    ("**Keys left in keys.txt:**", left),
                                ], RED if left == 0 else AMBER if left <= LOW_KEYS else GREEN)
                            if error == 403:
                                notify("Auto Refill STOPPED", [("No permission to add accounts (403).", None)], RED)
                                raise SystemExit("STOPPED: no permission to add accounts.")
                            if error is not None:
                                # Eldorado only lets a limited number of keys through at a time: wait 5 minutes,
                                # then the next round adds the keys that were not added (they are still in keys.txt)
                                print(f"Eldorado refused some keys ({error}). Pausing {PAUSE_ON_ERROR // 60} minutes, "
                                      f"then I add the remaining keys.", flush=True)
                                pause_after_error = True
                    else:
                        warned = False
                finally:
                    if lock:
                        lock.__exit__()
            delay = every
            if pause_after_error:
                delay = PAUSE_ON_ERROR
                pause_after_error = False
        except requests.HTTPError as e:
            print(f"API error {e.response.status_code if e.response is not None else '?'}. Retrying shortly.")
            delay = min(delay * 2, 60)
        except requests.RequestException as e:
            print(f"Network error ({type(e).__name__}). Retrying shortly.")
            delay = min(delay * 2, 60)
        time.sleep(delay)


def gendan(client, offer_id, info, n, skip=0):
    """Adds the latest N keys from keys_used.txt to the offer again (they were marked used but never really
    reached Eldorado). Keys Eldorado refuses stay in keys.txt; on a limit error it waits 5 minutes and goes on."""
    if not USED_FILE.exists():
        raise SystemExit("keys_used.txt not found - nothing to restore.")
    lines = USED_FILE.read_text(encoding="utf-8").splitlines()
    used = [l for l in lines if l.strip()]
    end = len(used) - skip
    pick = [l.strip() for l in used[max(0, end - n):max(0, end)]]
    if not pick:
        raise SystemExit("No keys to restore (keys_used.txt is too short).")
    if skip:
        print(f"Skipping the {skip} very latest used keys ({used[-skip].strip()} ... {used[-1].strip()}).")
    print(f"These {len(pick)} keys will be added to the offer again:")
    for k in pick:
        print("  ", k)
    if input("\nType JA and press Enter to add them: ").strip().lower() not in ("ja", "j", "yes", "y"):
        raise SystemExit("Cancelled - nothing was changed.")
    rest = used[:max(0, end - n)] + used[max(0, end):]
    USED_FILE.write_text("\n".join(rest) + ("\n" if rest else ""), encoding="utf-8")
    todo = list(pick)
    try:
        while todo:
            done, error = add_keys(client, offer_id, info, todo)   # moves the added keys back to keys_used.txt
            todo = [k for k in todo if k not in done]
            if not todo:
                break
            if error == 403:
                print("STOPPED: no permission to add accounts (403).")
                break
            print(f"Eldorado refused some keys ({error}). Pausing {PAUSE_ON_ERROR // 60} minutes, "
                  f"then I add the remaining {len(todo)}.", flush=True)
            time.sleep(PAUSE_ON_ERROR)
    finally:
        if todo:   # never lose a key: whatever was not added goes to the front of keys.txt
            have = KEYS_FILE.read_text(encoding="utf-8") if KEYS_FILE.exists() else ""
            KEYS_FILE.write_text("\n".join(todo) + "\n" + have, encoding="utf-8")
            print(f"{len(todo)} key(s) were NOT added and are back in keys.txt.")
    print(f"Done. {len(pick) - len(todo)} of {len(pick)} keys added. Check the stock number on Eldorado.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", nargs="?", default="preview", choices=["preview", "test", "go", "auto", "gendan"])
    ap.add_argument("--from", dest="word", default="netflix,12 month")
    ap.add_argument("--id", default="", help="the exact offer id (use it when several offers have the same words in the title)")
    ap.add_argument("--info", default="additional_info.txt", help="file with the Additional info text ({KEY} = the key)")
    ap.add_argument("--port", type=int, default=47234, help="auto: lock port, one per offer")
    ap.add_argument("--managed", action="store_true", help="auto: the max stock and whether to keep running come from auto_restock.json (the Auto restock page)")
    ap.add_argument("--target", type=int, default=100)
    ap.add_argument("--batch", type=int, default=1)
    ap.add_argument("--every", type=int, default=10)
    ap.add_argument("--antal", type=int, default=25, help="gendan: how many used keys to add again")
    ap.add_argument("--spring", type=int, default=0, help="gendan: skip this many of the very latest used keys first")
    a = ap.parse_args()

    global INFO_FILE
    INFO_FILE = Path(a.info)
    client = EldoradoClient()
    offer_id = a.id.strip() or find_offer_id(client, a.word)
    offer = (client.request("GET", f"/api/flexibleOffers/{offer_id}/private") or {}).get("offer") or {}
    info = read_info()

    if a.mode == "gendan":
        gendan(client, offer_id, info, a.antal, a.spring)
        return

    if a.mode == "auto":
        print(f"Offer    : {offer.get('offerTitle')}  (state: {offer.get('offerState')})")
        print(f"Stock now: {offer.get('quantity')}")
        print(f"Additional info: {check_info_length(info)} of {MAX_INFO} characters (with a key in it)")
        try:
            auto(client, offer_id, info, a.target, a.batch, a.every, offer.get("offerTitle") or "?", a.port, managed=a.managed)
        except KeyboardInterrupt:
            print("\nStopped.")
        return

    keys = read_keys()
    if a.mode == "test":
        keys = keys[:1]
    if not keys:
        raise SystemExit("keys.txt is empty.")

    before = offer.get("quantity")
    print(f"Offer    : {offer.get('offerTitle')}  (state: {offer.get('offerState')})")
    print(f"Stock now: {before}")
    print(f"Adding   : {len(keys)} account(s)")

    if a.mode == "preview":
        print("\nPREVIEW ONLY - nothing was changed. Run  py offer.py test  to add the first key.")
        print(f"\nAccount 1: Login = {keys[0]}  (Password and the other fields: {FILL})")
        print(f"Additional info of account 1:\n{'-' * 30}\n{final_info(info)}\n{'-' * 30}")
        return

    done, _ = add_keys(client, offer_id, info, keys)
    if done:
        after = quantity(client, offer_id)
        print(f"Stock: {before} -> {after}")
        if before is not None and after is not None and after != before + len(done):
            print("NOTE: the stock number did not go up by the number of accounts added. "
                  "Check the offer on Eldorado and, if needed, change the quantity there.")


if __name__ == "__main__":
    main()
