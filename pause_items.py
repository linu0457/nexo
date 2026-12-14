"""Pauses ALL ACTIVE *item* offers on Eldorado in one go. Account offers are NEVER touched.

Items and accounts are two different lists on Eldorado:
  items     GET /api/v1/item-management/me/offers       (the same call stock_board.py uses)    <- the only list used here
  accounts  GET /api/flexibleOffers/me/search           (never called from this file)

Pause is   POST /api/v1/item-management/me/offers/{id}/pause     (resume is the same path with /resume)
That path comes from another seller's public tool, not from this repo's own history, and it has not been tried on the
real shop yet. So the run is built to stop at once if Eldorado does not accept it (401/403/404/405 on the first
offer), and it checks afterwards how many offers are still active.

The ids that were paused are kept in items_paused.json, so "resume the ones the button paused" can be built later
without also waking offers you had paused by hand.
"""
import json
import os
import re
import time
from pathlib import Path

import requests

from apierror import api_error_text

ITEMS_PATH = "/api/v1/item-management/me/offers"
STATE_FILE = Path("items_paused.json")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
MAX_PAGES = 200
GAP = 0.25                 # seconds between two pause calls (gentle on Eldorado)
GIVE_UP_AFTER = 3          # this many failures in a row: stop, something is wrong
ABORT_ON_FIRST = (401, 403, 404, 405)    # if the very first call gets one of these, the rest will get it too
MAX_ERRORS_SHOWN = 8


def _is_item(o):
    """An offer from the item list that may be paused. Anything marked as an account is skipped even if it showed up here."""
    if not isinstance(o, dict) or not UUID_RE.match(str(o.get("id") or "")):
        return False
    if str(o.get("category") or "").strip().lower() == "account":
        return False
    return o.get("offerState") in (None, "Active")


def list_active_items(client):
    """All ACTIVE item offers (follows pages): [{id, title, quantity, category}]."""
    out, seen, page = [], set(), 1
    while page <= MAX_PAGES:
        data = client.request("GET", ITEMS_PATH, params={"offerState": "Active", "pageIndex": page, "pageSize": 50}) or {}
        for o in data.get("results") or []:
            if _is_item(o) and o["id"] not in seen:
                seen.add(o["id"])
                out.append({"id": o["id"],
                            "title": str(o.get("offerTitle") or o.get("gameCategoryTitle") or "?"),
                            "quantity": o.get("quantity") or 0,
                            "category": str(o.get("category") or "")})
        if page >= (data.get("totalPages") or 1):
            break
        page += 1
    return out


def preview(client):
    """What a run would pause right now - nothing is changed."""
    offers = list_active_items(client)
    by_cat = {}
    for o in offers:
        k = o["category"] or "Item"
        by_cat[k] = by_cat.get(k, 0) + 1
    return {"count": len(offers), "by_category": by_cat, "sample": [o["title"][:80] for o in offers[:5]]}


def _pause_one(client, offer_id, sleep):
    """(ok, error text, http status). A rate limit (429) is waited out and tried again; any other error is reported at once."""
    err, code = "", None
    for attempt in range(3):
        try:
            client.request("POST", f"{ITEMS_PATH}/{offer_id}/pause")
            return True, "", None
        except requests.HTTPError as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            err = api_error_text(e)
            if code == 429 and attempt < 2:
                wait = 5
                try:
                    wait = min(30, max(1, int(float(e.response.headers.get("Retry-After") or 5))))
                except (TypeError, ValueError, AttributeError):
                    pass
                sleep(wait)
                continue
            return False, err, code
        except requests.RequestException as e:
            return False, f"{type(e).__name__} (network)", None
    return False, err, code


def _remember(ids):
    """Adds the paused ids to items_paused.json (merged with earlier runs). Never raises."""
    if not ids:
        return
    try:
        old = {}
        if STATE_FILE.exists():
            old = json.loads(STATE_FILE.read_text(encoding="utf-8")) or {}
        have = {str(x) for x in old.get("ids", [])}
        have |= {str(x) for x in ids}
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"ids": sorted(have), "last_run": time.strftime("%Y-%m-%d %H:%M:%S")}), encoding="utf-8")
        os.replace(tmp, STATE_FILE)
    except (OSError, ValueError):
        pass


def pause_all(client, progress=None, gap=GAP, sleep=time.sleep):
    """Pauses every ACTIVE item offer. progress(result) is called after each offer. Returns the result dict:
    total, paused, failed, errors (a few texts), aborted (text, empty when the run finished), still_active (count or None)."""
    offers = list_active_items(client)
    res = {"total": len(offers), "paused": 0, "failed": 0, "errors": [], "aborted": "", "still_active": None}
    ids, in_a_row = [], 0
    if progress:
        progress(res)
    for o in offers:
        ok, err, code = _pause_one(client, o["id"], sleep)
        if ok:
            res["paused"] += 1
            ids.append(o["id"])
            in_a_row = 0
        else:
            res["failed"] += 1
            in_a_row += 1
            if len(res["errors"]) < MAX_ERRORS_SHOWN:
                res["errors"].append(f"{o['title'][:60]}: {err}")
            if res["paused"] == 0 and code in ABORT_ON_FIRST:
                res["aborted"] = f"Eldorado did not accept the pause call ({err}). Nothing was paused."
            elif in_a_row >= GIVE_UP_AFTER:
                res["aborted"] = f"Stopped after {in_a_row} failures in a row ({err})."
        if progress:
            progress(res)
        if res["aborted"]:
            break
        sleep(gap)
    _remember(ids)
    # check afterwards: how many of the offers we meant to pause are still active?
    try:
        now = {x["id"] for x in list_active_items(client)}
        res["still_active"] = sum(1 for o in offers if o["id"] in now)
    except requests.RequestException:
        res["still_active"] = None
    if progress:
        progress(res)
    return res
