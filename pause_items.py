"""Pauses / resumes ALL *item* offers on Eldorado in one go. Account offers are NEVER touched.

Items and accounts are two different lists on Eldorado:
  items     GET /api/v1/item-management/me/offers       (the same call stock_board.py uses)    <- the only list used here
  accounts  GET /api/flexibleOffers/me/search           (never called from this file)

Pause is   POST /api/v1/item-management/me/offers/{id}/pause     Resume is the same path with /resume.
Those paths come from another seller's public tool, not from this repo's own history, and they have not been tried on
the real shop yet. So a run is built to stop at once if Eldorado does not accept them (401/403/404/405 on the first
offer), and it checks afterwards how many offers did not change.

The lists are fetched from Eldorado EVERY time, never kept: an item you list tomorrow is on the list the next time you
pause. The ids that the pause button paused are remembered in items_paused.json, and "resume" only wakes those that are
still paused - never an offer you paused by hand. An offer you started again by hand, or deleted, drops out of it.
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
GAP = 0.25                 # seconds between two calls (gentle on Eldorado)
GIVE_UP_AFTER = 3          # this many failures in a row (5xx, network ...): stop, something is wrong
OFFER_SPECIFIC = (400, 409, 422)         # "this offer cannot be changed" (e.g. a sold-out one): it is that offer's problem ...
GIVE_UP_OFFER_SPECIFIC = 10              # ... so only this many of them in a row stop the run
ABORT_ON_FIRST = (401, 403, 404, 405)    # if the very first call gets one of these, the rest will get it too
MAX_ERRORS_SHOWN = 8


def _is_item(o, state):
    """An offer from the item list that may be changed. Anything marked as an account is skipped even if it showed up here."""
    if not isinstance(o, dict) or not UUID_RE.match(str(o.get("id") or "")):
        return False
    if str(o.get("category") or "").strip().lower() == "account":
        return False
    return o.get("offerState") in ((None, "Active") if state == "Active" else ("Paused",))


def _list_items(client, state):
    """All item offers in one state (follows pages): [{id, title, quantity, category}]."""
    out, seen, page = [], set(), 1
    while page <= MAX_PAGES:
        data = client.request("GET", ITEMS_PATH, params={"offerState": state, "pageIndex": page, "pageSize": 50}) or {}
        for o in data.get("results") or []:
            if _is_item(o, state) and o["id"] not in seen:
                seen.add(o["id"])
                out.append({"id": o["id"],
                            "title": str(o.get("offerTitle") or o.get("gameCategoryTitle") or "?"),
                            "quantity": o.get("quantity") or 0,
                            "category": str(o.get("category") or "")})
        if page >= (data.get("totalPages") or 1):
            break
        page += 1
    return out


def list_active_items(client):
    return _list_items(client, "Active")


def list_paused_items(client):
    return _list_items(client, "Paused")


def _summary(offers):
    by_cat = {}
    for o in offers:
        k = o["category"] or "Item"
        by_cat[k] = by_cat.get(k, 0) + 1
    return {"count": len(offers), "by_category": by_cat, "sample": [o["title"][:80] for o in offers[:5]]}


def preview(client):
    """What a PAUSE run would change right now - nothing is changed."""
    return _summary(list_active_items(client))


def resume_preview(client):
    """What a RESUME run would change right now: the offers the pause button paused that are still paused."""
    recorded = _load_ids()
    return _summary([o for o in list_paused_items(client) if o["id"] in recorded])


# ---------------------------------------------------------------- the remembered ids (items_paused.json)

def _load_ids():
    try:
        if STATE_FILE.exists():
            return {str(x) for x in (json.loads(STATE_FILE.read_text(encoding="utf-8")) or {}).get("ids", [])}
    except (OSError, ValueError, AttributeError):
        pass
    return set()


def _write_ids(ids):
    """Never raises (the shop must not stop because a small file could not be written)."""
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"ids": sorted(ids), "last_run": time.strftime("%Y-%m-%d %H:%M:%S")}), encoding="utf-8")
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def _remember(ids):
    if ids:
        _write_ids(_load_ids() | {str(x) for x in ids})


# ---------------------------------------------------------------- one call, and the loop around it

def _change_one(client, offer_id, action, sleep):
    """(ok, error text, http status). A rate limit (429) is waited out and tried again; any other error is reported at once."""
    err, code = "", None
    for attempt in range(3):
        try:
            client.request("POST", f"{ITEMS_PATH}/{offer_id}/{action}")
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


def _loop(client, offers, action, ok_key, res, progress, gap, sleep):
    """Changes the offers one by one. Updates res and returns the ids that worked."""
    done, in_a_row = [], 0
    word = "paused" if action == "pause" else "resumed"
    if progress:
        progress(res)
    for o in offers:
        ok, err, code = _change_one(client, o["id"], action, sleep)
        if ok:
            res[ok_key] += 1
            done.append(o["id"])
            in_a_row = 0
        else:
            res["failed"] += 1
            in_a_row += 1
            if len(res["errors"]) < MAX_ERRORS_SHOWN:
                res["errors"].append(f"{o['title'][:60]}: {err}")
            if res[ok_key] == 0 and code in ABORT_ON_FIRST:
                res["aborted"] = f"Eldorado did not accept the {action} call ({err}). Nothing was {word}."
            elif code in OFFER_SPECIFIC:
                if in_a_row >= GIVE_UP_OFFER_SPECIFIC:
                    res["aborted"] = f"Stopped after {in_a_row} offers in a row that Eldorado would not change ({err})."
            elif in_a_row >= GIVE_UP_AFTER:
                res["aborted"] = f"Stopped after {in_a_row} failures in a row ({err})."
        if progress:
            progress(res)
        if res["aborted"]:
            break
        sleep(gap)
    return done


def pause_all(client, progress=None, gap=GAP, sleep=time.sleep):
    """Pauses every ACTIVE item offer. progress(result) is called after each offer. Returns the result dict:
    total, paused, failed, errors (a few texts), aborted (text, empty when the run finished), still_active (count or None)."""
    offers = list_active_items(client)
    res = {"total": len(offers), "paused": 0, "failed": 0, "errors": [], "aborted": "", "still_active": None}
    done = _loop(client, offers, "pause", "paused", res, progress, gap, sleep)
    _remember(done)
    # check afterwards: how many of the offers we meant to pause are still active?
    try:
        now = {x["id"] for x in list_active_items(client)}
        res["still_active"] = sum(1 for o in offers if o["id"] in now)
    except requests.RequestException:
        res["still_active"] = None
    if progress:
        progress(res)
    return res


def resume_all(client, progress=None, gap=GAP, sleep=time.sleep):
    """Starts again the item offers the pause button paused - and only those that are still paused. Result: total, resumed,
    failed, errors, aborted, still_paused (count or None)."""
    recorded = _load_ids()
    offers = [o for o in list_paused_items(client) if o["id"] in recorded]
    res = {"total": len(offers), "resumed": 0, "failed": 0, "errors": [], "aborted": "", "still_paused": None}
    done = _loop(client, offers, "resume", "resumed", res, progress, gap, sleep)
    try:
        now = {x["id"] for x in list_paused_items(client)}
        res["still_paused"] = sum(1 for o in offers if o["id"] in now)
        if offers:      # with nothing to resume the list is left alone (an odd answer from Eldorado must never wipe it)
            _write_ids(recorded & now)      # what is still paused stays on the list (try again); started by hand or deleted drops out
    except requests.RequestException:
        res["still_paused"] = None
        if done:
            _write_ids(recorded - set(done))
    if progress:
        progress(res)
    return res
