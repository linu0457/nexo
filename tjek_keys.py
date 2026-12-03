"""Tjekker dine keys og ordrer for dubletter og for keys der allerede er brugt (redeemet). Den LAESER kun - den aendrer ingenting
(hverken paa Eldorado eller i dine filer).

  py tjek_keys.py                      -> tjekker alt
  py tjek_keys.py --status FIL.csv     -> bruger en eksport fra key-siden (kolonnerne code og status) til redeem-tjekket
                                          (uden --status bruges keys_status.csv i mappen, ellers den nyeste keys-<tal>.csv i mappen eller i Downloads - det navn faar en download fra key-siden)

Det den tjekker:
  1. Dubletter paa Eldorado: den samme key ligger i to konti (paa samme offer eller paa to forskellige)
  2. Dubletter i filerne: keys.txt / keys_inbox.txt / keys_igang.txt / keys_used.txt (samme key to gange, eller baade i koeen og i brugt)
  3. Ordrer: staar der keys i ordredataen fra Eldorado? Hvis ja: er den samme key sendt til to ordrer?
  4. Redeem-tjek (kraever eksporten fra key-siden): ligger der keys til salg som allerede er redeemet? Hvor mange solgte er redeemet?

Eldorado siger ikke selv om en key er redeemet - det staar kun hos key-siden. Derfor skal redeem-tjekket bruge eksporten.
Hele resultatet (med de fulde keys) gemmes i tjek_keys_rapport.txt. Den fil skal IKKE paa GitHub (den er sat til at blive ignoreret).
"""
import csv
import io
import re
import sys
import time
from pathlib import Path

import requests

import offer as O
import ret_offers as RO
from eldorado_client import EldoradoClient
from ligg_op_nye import all_offers, title_of

HERE = Path(__file__).resolve().parent
REPORT = Path("tjek_keys_rapport.txt")
STATUS_FILE = Path("keys_status.csv")
INFLIGHT_FILE = Path("keys_igang.txt")
ORDER_STATES = ("Paid", "Disputed", "Delivered", "Received", "Completed", "Canceled", "PendingReview")
MAX_PAGES = 100                       # 100 pages x 50 = 5000 orders per state
SHOW = 15                             # how many examples per problem on the screen (the report file has all)
PAUSE = 0.4
sleep = time.sleep
_SPLIT = re.compile(r"""[\s"'<>,;()\[\]{}|]+""")


# ---------- reading ----------

def read_keys(path):
    try:
        return [l.strip() for l in Path(path).read_text(encoding="utf-8-sig").splitlines() if l.strip() and not l.strip().startswith("#")]
    except OSError:
        return None


def read_status(path):
    """(statuses, extra): statuses = {key_lower: status_lower}; extra = how many keys appear more than once in the export."""
    text = Path(path).read_text(encoding="utf-8-sig")
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    col, st, start = 0, None, 0
    for i, r in enumerate(rows[:5]):
        low = [c.strip().lower() for c in r]
        if "code" in low:
            col, st, start = low.index("code"), (low.index("status") if "status" in low else None), i + 1
            break
    else:
        if rows and len(rows[0]) > 1:
            st = 1
    out, dup = {}, 0
    for r in rows[start:]:
        if col >= len(r) or not r[col].strip() or r[col].strip().startswith("#"):
            continue
        k = r[col].strip().lower()
        s = r[st].strip().lower() if (st is not None and st < len(r)) else ""
        if k in out:
            dup += 1
        out[k] = s
    return out, dup


def key_of_slot(slot):
    """(kind, key). kind: key | manual (a real account, not one of the program's keys) | legacy | unknown."""
    sd = slot.get("structuredDetails")
    if not isinstance(sd, dict):
        return "legacy", None
    ad = sd.get("accountDetails") if isinstance(sd.get("accountDetails"), dict) else {}
    login, pw = (ad.get("accountLogin") or "").strip(), (ad.get("accountPassword") or "").strip()
    if login in RO.FILLERS:
        k = RO.extract_key(sd.get("additionalInfo") or "")
        return ("key", k) if k else ("unknown", None)
    if pw in RO.FILLERS:
        return "key", login
    return "manual", None


def get(client, path, params=None, say=print):
    """A GET that waits out 429 (too many calls) instead of failing."""
    for attempt in range(RO.MAX_TRIES):
        try:
            return client.request("GET", path, params=params) or {}
        except requests.HTTPError as e:
            r = e.response
            if r is not None and r.status_code == 429 and attempt < RO.MAX_TRIES - 1:
                RO.too_many(r, attempt, say)
                continue
            raise


def read_orders(client, state, say=print):
    """Every order in one state (newest first), as many pages as Eldorado lets us read. -> list of order dicts."""
    def page(cursor=None):
        p = {"displayFilter": "DisplaySellingOrders", "orderState": state, "isAscendingDateOrder": "false", "pageSize": 50}
        if cursor:
            p["cursor"], p["pageDirection"] = cursor, "Previous"
        return get(client, "/api/v1/orders/me/seller/orders", p, say)
    d = page()
    out = list(d.get("results") or [])
    seen = {o.get("id") for o in out}
    cands, tried, pages = [d.get("nextPageCursor")], set(), 1
    while pages < MAX_PAGES:
        nxt, new = None, []
        for cur in cands:
            if not cur or cur in tried:
                continue
            tried.add(cur)
            d2 = page(cur)
            new = [o for o in (d2.get("results") or []) if o.get("id") and o["id"] not in seen]
            if new:
                nxt = d2
                break
        if not nxt:
            break
        pages += 1
        for o in new:
            seen.add(o["id"])
            out.append(o)
        cands = [nxt.get("previousPageCursor"), nxt.get("nextPageCursor")]
        sleep(PAUSE)
    return out


def strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from strings(v)


def keys_in(obj, known):
    """Which of the known keys (lowercase set) appear anywhere in an order's data."""
    hits = set()
    for s in strings(obj):
        for t in _SPLIT.split(s):
            t = t.strip(".:!?").lower()
            if t in known:
                hits.add(t)
    return hits


# ---------- the check ----------

class Report:
    def __init__(self, say=print):
        self.lines, self.say, self.problems = [], say, []

    def out(self, text="", file_only=False):
        self.lines.append(text)
        if not file_only:
            self.say(text)

    def examples(self, items, fmt):
        """First SHOW examples on screen, everything in the report file."""
        for i, it in enumerate(items):
            self.out(fmt(it), file_only=i >= SHOW)
        if len(items) > SHOW:
            self.say(f"         ... og {len(items) - SHOW} flere (de staar alle i {REPORT.name})")


def find_status(home=None):
    """The export from the key site: keys_status.csv in the folder, else the NEWEST file called keys-<tal>.csv (the name the key site gives
    a download) in the folder or in the Downloads folder."""
    if STATUS_FILE.is_file():
        return STATUS_FILE
    folders = [Path(".")]
    try:
        folders.append((Path(home) if home else Path.home()) / "Downloads")
    except (RuntimeError, OSError):
        pass
    found = []
    for folder in folders:
        try:
            found += [p for pat in ("keys-*.csv", "keys_status*.csv") for p in folder.glob(pat) if p.is_file()]
        except OSError:
            continue
    try:
        return max(found, key=lambda p: p.stat().st_mtime) if found else None
    except OSError:
        return None


def main(argv=None, client=None, say=print):
    argv = list(argv if argv is not None else sys.argv[1:])
    status_path = None
    if "--status" in argv:
        i = argv.index("--status")
        status_path = Path(argv[i + 1]) if i + 1 < len(argv) else None
    else:
        status_path = find_status()
    rep = Report(say)
    rep.out("Tjekker dine keys og ordrer (laeser kun, aendrer ingenting) ...")
    rep.out(time.strftime("Tidspunkt: %Y-%m-%d %H:%M:%S"))
    rep.out("")

    # 1. the files
    files = {"keys.txt": O.KEYS_FILE, "keys_inbox.txt": O.INBOX_FILE, "keys_igang.txt": INFLIGHT_FILE, "keys_used.txt": O.USED_FILE}
    local = {n: read_keys(p) for n, p in files.items()}
    queue = [(k, n) for n in ("keys.txt", "keys_inbox.txt", "keys_igang.txt") for k in (local[n] or [])]
    used = list(local["keys_used.txt"] or [])
    rep.out("FILER")
    for n, v in local.items():
        rep.out(f"  {n}: " + ("findes ikke" if v is None else f"{len(v)} keys"))
    qcount, ucount, orig = {}, {}, {}
    for k, n in queue:
        qcount.setdefault(k.lower(), []).append(n)
        orig.setdefault(k.lower(), k)
    for k in used:
        ucount[k.lower()] = ucount.get(k.lower(), 0) + 1
        orig.setdefault(k.lower(), k)
    dq = sorted((k, v) for k, v in qcount.items() if len(v) > 1)
    du = sorted((k, c) for k, c in ucount.items() if c > 1)
    both = sorted(k for k in qcount if k in ucount)
    rep.out("")

    # 2. Eldorado
    client = client or EldoradoClient()
    live = {}                                   # key_lower -> [ {offer, title, slot, state} ]
    kinds = {"key": 0, "manual": 0, "legacy": 0, "unknown": 0}
    offers_n, problems_read = 0, []
    rep.out("ELDORADO - konti der ligger oppe nu")
    try:
        offers = all_offers(client)
    except requests.RequestException as e:
        rep.out(f"  [FEJL] kunne ikke laese dine offers ({type(e).__name__}). Koer tjek_api.bat for at se hvad der er galt.")
        offers = []
        problems_read.append("offers")
    for o, state in offers:
        oid, title = o.get("id"), title_of(o)
        try:
            slots = RO.get_slots(client, oid, say)
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else "?"
            rep.out(f"  [FEJL] {title[:50]}: kunne ikke laese kontoerne (fejl {code})")
            problems_read.append(title)
            continue
        offers_n += 1
        for s in slots:
            kind, key = key_of_slot(s)
            kinds[kind] += 1
            if key:
                live.setdefault(key.lower(), []).append({"key": key, "offer": oid, "title": title, "slot": s.get("id"), "state": state})
        sleep(PAUSE)
    n_live = sum(len(v) for v in live.values())
    rep.out(f"  {offers_n} offers laest, {n_live} konti med en key. (Andet: {kinds['manual']} rigtige konti uden key, "
            f"{kinds['legacy']} i gammelt format, {kinds['unknown']} hvor keyen ikke kunne findes)")
    dl = sorted((k, v) for k, v in live.items() if len(v) > 1)
    live_and_queue = sorted(k for k in live if k in qcount)
    rep.out("")

    # 3. orders
    rep.out("ORDRER")
    known = set(live) | set(qcount) | set(ucount)
    order_keys, n_orders, qty, per_state = {}, 0, 0, {}
    orders_ok = True
    try:
        for state in ORDER_STATES:
            lst = read_orders(client, state, say)
            per_state[state] = len(lst)
            n_orders += len(lst)
            for o in lst:
                if state != "Canceled":
                    qty += int(o.get("purchaseQuantity") or 1)
                for k in keys_in(o, known):
                    order_keys.setdefault(k, []).append({"order": o.get("id"), "state": state, "buyer": o.get("buyerUsername") or "?",
                                                         "date": (o.get("createdDate") or "")[:10]})
            sleep(PAUSE)
        rep.out("  Ordrer laest: " + ", ".join(f"{s} {n}" for s, n in per_state.items() if n) + f"  (i alt {n_orders})")
    except requests.RequestException as e:
        orders_ok = False
        code = getattr(getattr(e, "response", None), "status_code", None)
        rep.out(f"  [FEJL] kunne ikke laese ordrerne ({'fejl ' + str(code) if code else type(e).__name__}). Koer tjek_api.bat for at se hvad der er galt.")
    twice = sorted((k, v) for k, v in order_keys.items() if len({x["order"] for x in v}) > 1)
    if orders_ok:
        if not order_keys:
            rep.out("  Eldorados ordredata indeholder ikke selve keyen (kun hvem der koebte hvad), saa jeg kan ikke se paa ordrerne hvilken key")
            rep.out("  hver koeber fik. Jeg tjekker derfor dubletter paa Eldorado og i dine filer (ovenfor/nedenfor) og taeller solgte keys.")
        else:
            rep.out(f"  {len(order_keys)} af dine keys staar i ordredata (i {sum(len(v) for v in order_keys.values())} ordrer).")
    sold = sorted(k for k in ucount if k not in live)         # added once, no longer for sale = sold (or removed)
    rep.out(f"  Solgte stk ifoelge ordrerne (uden annullerede): {qty}.  Keys der er brugt men ikke ligger oppe mere: {len(sold)}.")
    if orders_ok and qty and ucount:
        if qty > len(sold):
            rep.out("  (Flere solgte end forsvundne keys: der er solgt keys der ikke staar i keys_used.txt, fx lagt op i haanden eller foer filen blev nulstillet.)")
        elif len(sold) > qty:
            rep.out("  (Flere forsvundne keys end solgte: nogle keys er fjernet uden at blive solgt - slettet, rettet eller annulleret.)")
    rep.out("")

    # 4. redeem status
    status, dups_export = {}, 0
    rep.out("REDEEM-TJEK")
    if status_path and status_path.is_file():
        try:
            status, dups_export = read_status(status_path)
        except (OSError, csv.Error, UnicodeDecodeError) as e:
            rep.out(f"  [FEJL] kan ikke laese {status_path}: {type(e).__name__}")
    if status:
        rep.out(f"  Eksport: {status_path.name}, {len(status)} keys, heraf {sum(1 for s in status.values() if s in ('active', ''))} aktive (ikke redeemet).")
        try:
            rep.out(f"  (filen ligger i {status_path.resolve().parent} og er gemt {time.strftime('%Y-%m-%d %H:%M', time.localtime(status_path.stat().st_mtime))} - er den gammel, saa hent en ny eksport)")
        except OSError:
            pass
    else:
        rep.out("  Ingen eksport fra key-siden fundet, saa jeg kan ikke se om keys er redeemet (Eldorado ved det ikke).")
        rep.out("  Saadan goer du: eksporter ALLE keys (ogsaa de brugte) som CSV fra key-siden, hent den paa DENNE computer (saa ligger den i Downloads),")
        rep.out("  og koer tjek_keys.bat igen - jeg finder den selv i denne mappe eller i Downloads. Filen skal have kolonnerne code og status ('active' = ikke redeemet).")
    live_dead = sorted((k, status[k]) for k in live if k in status and status[k] not in ("active", ""))
    queue_dead = sorted((k, status[k]) for k in qcount if k in status and status[k] not in ("active", ""))
    sold_in = [k for k in sold if k in status]
    sold_redeemed = [k for k in sold_in if status[k] not in ("active", "")]
    unknown_live = sorted(k for k in live if status and k not in status)
    unknown_q = sorted(k for k in qcount if status and k not in status)
    rep.out("")

    # ---- the answer
    rep.out("=" * 64)
    rep.out("RESULTAT")
    bad = 0

    def section(title, items, fmt, hint=""):
        nonlocal bad
        if not items:
            rep.out(f"  [OK]   {title}: ingen")
            return
        bad += 1
        rep.out(f"  [FEJL] {title}: {len(items)}")
        rep.examples(items, fmt)
        if hint:
            rep.out(f"         {hint}")

    section("Samme key ligger oppe to gange paa Eldorado", dl,
            lambda it: f"         {it[1][0]['key']}  ->  " + "; ".join(f"{x['title'][:38]} (konto {str(x['slot'])[:8]})" for x in it[1]),
            "Slet den ene konto paa Eldorado (Rediger offer -> konti). Ellers kan den samme key saelges to gange.")
    section("Key ligger baade oppe paa Eldorado og i koeen (keys.txt/inbox/igang)", live_and_queue,
            lambda k: f"         {live[k][0]['key']}  ->  oppe paa {live[k][0]['title'][:40]}; staar ogsaa i {', '.join(qcount[k])}",
            "Fjern den fra keys.txt, ellers bliver den lagt op igen.")
    section("Samme key staar to gange i koeen", dq, lambda it: f"         {orig[it[0]]}  ->  {', '.join(it[1])}",
            "Den bliver lagt op to gange. Fjern den ene.")
    section("Key er lagt op mere end en gang (staar flere gange i keys_used.txt)", du, lambda it: f"         {orig[it[0]]}  ->  {it[1]} gange",
            "Det kan komme af at du har brugt gendan_keys.bat. Tjek at den ikke ligger oppe to gange (ovenfor).")
    section("Key staar baade i koeen og i keys_used.txt (er lagt op foer)", both, lambda k: f"         {orig[k]}",
            "Fjern den fra keys.txt, ellers bliver den lagt op igen.")
    if order_keys:
        section("Samme key sendt til to ordrer", twice,
                lambda it: f"         {orig.get(it[0], it[0])}  ->  " + "; ".join(f"{x['date']} {x['buyer']} ({x['state']})" for x in it[1]),
                "To koebere har faaet den samme key - den ene faar en key der ikke virker. Kontakt koeberen.")
    if status:
        section("Keys til salg paa Eldorado som ALLEREDE er redeemet", live_dead,
                lambda it: f"         {live[it[0]][0]['key']}  (status: {it[1] or '?'})  ->  {live[it[0]][0]['title'][:40]}",
                "Slet de konti nu, ellers faar en koeber en brugt key.")
        section("Keys i koeen som allerede er redeemet", queue_dead, lambda it: f"         {orig[it[0]]}  (status: {it[1] or '?'})",
                "Fjern dem fra keys.txt, ellers bliver de lagt op.")
        rep.out(f"  [--]   Solgte keys i eksporten: {len(sold_in)}, heraf redeemet: {len(sold_redeemed)} (det er normalt at koeberne redeemer dem)."
                " Eksporten viser ikke HVORNAAR en key blev redeemet, saa jeg kan ikke se om en key var brugt foer salget.")
        if unknown_live or unknown_q:
            rep.out(f"  [--]   Findes ikke i eksporten: {len(unknown_live)} til salg og {len(unknown_q)} i koeen "
                    "(kan skyldes at eksporten ikke har alle keys, eller en tastefejl i en key).")
            rep.examples([live[k][0]["key"] for k in unknown_live] + [orig[k] for k in unknown_q], lambda x: f"         {x}")
        if dups_export:
            rep.out(f"  [--]   {dups_export} key(s) staar mere end en gang i selve eksporten fra key-siden.")
    if problems_read or not orders_ok:
        bad += 1
        rep.out("  [FEJL] Jeg kunne ikke laese alt fra Eldorado - tjekket er ikke fuldstaendigt. Koer tjek_api.bat og proev igen.")
    rep.out("")
    if bad == 0:
        rep.out("Alt ser fint ud: ingen dubletter fundet" + ("" if status else " (redeem-tjekket mangler eksporten fra key-siden)") + ".")
    else:
        rep.out(f"{bad} ting at kigge paa. Alle keys staar i {REPORT.name}.")
    try:
        REPORT.write_text("\n".join(rep.lines) + "\n", encoding="utf-8")
        say(f"\n(Alt er gemt i {REPORT.name} - den indeholder keys, saa del den ikke offentligt.)")
    except OSError:
        pass
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
