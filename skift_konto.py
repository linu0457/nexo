"""Skift til en anden Eldorado-konto: gem ALT fra den gamle konto, og start siden frisk.

  py skift_konto.py              arkiv + nulstil (spoerger foerst, og alt gemmes foer noget aendres)
  py skift_konto.py --se         viser kun hvad der er, og hvad der ville ske (aendrer intet)
  py skift_konto.py --kun-arkiv  laver kun arkivet, nulstiller ikke
  py skift_konto.py --tjek       tjekker at de nye noegler i .env virker (aendrer intet)

Intet bliver slettet. Arkivet ligger i mappen  arkiv\\<dato_tid>\\  :
  gammel_konto_<dato_tid>.zip   alle datafiler (kan gendannes), plus de laesbare filer herunder
  arkiv.json                    ALT samlet i en fil til senere brug (ordrer, omsaetning, historik, omkostninger ...)
  ordrer.csv                    ordrerne til Excel
  LAESMIG.txt                   hvad der er hvad
  original\\                     de filer der blev nulstillet (flyttet, ikke slettet)
Der laves ogsaa en kopi som  backups\\backup-<dato_tid>-manual.zip , saa knappen Gendan paa Server-siden virker.
Hemmeligheder (.env, noegler, adgangskoder til Eldorado) kommer aldrig med i arkivet, og arkivet kommer aldrig paa GitHub.
"""
import csv
import fnmatch
import hashlib
import io
import json
import math
import os
import re
import shutil
import socket
import sys
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARKIV = HERE / "arkiv"
BACKUPS = HERE / "backups"

# The same files the dashboard's own backup takes (dashboard_3d.py BACKUP_NAMES / BACKUP_GLOBS) plus the small extras.
DATA_NAMES = ("ledger.json", "orders_db.json", "history.json", "history_backfill.done", "costs.json", "unitcosts.json",
              "refill_log.json", "ignore_orders.txt", "auto_restock.json", "fyld_log.json", "opret_log.json", "opret_log.txt",
              "seen_orders.json", "offer_dump.json", "disputes_seen.json", "disputes_push_seen.json", "items_paused.json", "users.json", "devices.json", "prefs.json", "presence.json",
              "push_subs.json", "warroom.json", "mindmap.json", "additional_info.txt")
DATA_GLOBS = ("keys*.txt", "*_state.json", "spinner_photo.img", "info_*.txt", "additional_info*.txt")
SECRET_GLOBS = (".env*", "*.key", "*.pem", "vapid*", "*.lock", "*.tmp", "*.restore", "*.merging")

# What is reset (moved to arkiv\<tid>\original\). Everything here belongs to the OLD Eldorado account: its orders, its totals,
# its offers and what was done to them. users, keys, notes, Discord board messages, info texts and settings stay where they are.
RESET_NAMES = ("ledger.json", "history.json", "history_backfill.done", "orders_db.json", "refill_log.json", "ignore_orders.txt",
               "fyld_log.json", "opret_log.json", "opret_log.txt", "reviews_state.json", "seen_orders.json", "offer_dump.json",
               "disputes_seen.json", "disputes_push_seen.json", "items_paused.json")
# Handled separately: auto_restock.json (replaced by an EMPTY saved list, so the two old restock programs do not start for
# offers that do not exist on the new account) and costs.json (the cost lines are cleared, the price per key is kept).

SAFE_ENV = ("SHOP_NAME", "FEE_PERCENT", "TIMEZONE", "POLL_SECONDS", "DASHBOARD_PORT", "DASHBOARD_HOST", "PROGRAMS")


def say(x=""):
    print(x, flush=True)


# ---------------------------------------------------------------- small helpers

def read_env():
    """.env as a plain dict (no dependencies, and nothing is ever printed from it except the safe names)."""
    out = {}
    try:
        for line in (HERE / ".env").read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k.strip()] = v
    except OSError:
        pass
    return out


def jread(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def is_secret(name):
    base = name.split("/")[-1]
    return any(fnmatch.fnmatch(base, g) for g in SECRET_GLOBS)


def members():
    """Relative names (with /) of every data file that goes into the archive."""
    out = set()
    for n in DATA_NAMES:
        if (HERE / n).is_file():
            out.add(n)
    for g in DATA_GLOBS:
        out |= {p.name for p in HERE.glob(g) if p.is_file()}
    wr = HERE / "warroom_files"
    if wr.is_dir():
        out |= {"warroom_files/" + p.name for p in wr.iterdir() if p.is_file() and len(p.name) < 120}
    return sorted(n for n in out if not is_secret(n))


def listening_ports(env):
    """Ports of this system's own programs that something is listening on right now (= still running)."""
    try:
        dash = int(env.get("DASHBOARD_PORT") or os.environ.get("DASHBOARD_PORT") or 8000)
    except ValueError:
        dash = 8000
    names = {dash: "dashboardet", 47231: "order_alerts", 47232: "et af programmerne", 47233: "stats_board",
             47234: "offer (auto restock)", 47235: "offer2 (auto restock)"}
    for p in range(47240, 47281):
        names[p] = "auto restock-program"
    busy = []
    for port, what in names.items():
        s = socket.socket()
        s.settimeout(0.3)
        try:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                busy.append((port, what))
        except OSError:
            pass
        finally:
            s.close()
    return busy


# ---------------------------------------------------------------- the export (arkiv.json + ordrer.csv)

def fee_percent(env):
    try:
        return float(str(env.get("FEE_PERCENT", "10")).replace(",", "."))
    except ValueError:
        return 10.0


def day_of(entry, tz):
    """Same rule as the dashboard: the day is worked out in the chosen timezone from the exact time."""
    ts = entry.get("ts") or entry.get("time")
    if ts:
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return (dt.astimezone(tz) if tz else dt.astimezone()).date().isoformat()
        except ValueError:
            pass
    return str(entry.get("date") or (str(ts)[:10] if ts else ""))


def build_export(env):
    """Everything about the old account in one structure. Returns (export_dict, csv_text)."""
    pct = fee_percent(env)
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(env.get("TIMEZONE") or "Europe/Copenhagen")
    except Exception:
        tz = None

    def fee_of(amount):
        return math.ceil(round(float(amount) * pct, 6)) / 100 if pct > 0 else 0.0

    ledger = jread(HERE / "ledger.json", {})
    ledger = ledger if isinstance(ledger, dict) else {}
    db = jread(HERE / "orders_db.json", {})
    db = db if isinstance(db, dict) else {}

    rows = {}
    for oid, e in ledger.items():
        if not isinstance(e, dict):
            continue
        rows[oid] = {"id": oid, "tid": e.get("ts") or "", "dato": day_of(e, tz), "vare": e.get("item") or "",
                     "antal": e.get("qty") or 1, "koeber": e.get("buyer") or "", "beloeb": float(e.get("amount") or 0),
                     "valuta": e.get("currency") or "USD", "status": "", "talt_med": True}
    for oid, e in db.items():
        if not isinstance(e, dict):
            continue
        r = rows.get(oid)
        if r is None:
            price = e.get("price") if isinstance(e.get("price"), dict) else {}
            r = rows[oid] = {"id": oid, "tid": e.get("time") or "", "dato": day_of({"ts": e.get("time")}, tz), "vare": e.get("item") or "",
                             "antal": e.get("quantity") or 1, "koeber": e.get("buyer") or "", "beloeb": float(price.get("amount") or 0),
                             "valuta": price.get("currency") or "USD", "status": "", "talt_med": False}
        r["status"] = e.get("state") or ""
    orders = sorted(rows.values(), key=lambda r: (r["tid"], r["id"]))
    for r in orders:
        r["gebyr"] = round(fee_of(r["beloeb"]), 2)
        r["netto"] = round(r["beloeb"] - fee_of(r["beloeb"]), 2)

    totals, per_month, per_item = {}, {}, {}
    for r in orders:
        if not r["talt_med"]:
            continue
        t = totals.setdefault(r["valuta"], {"brutto": 0.0, "gebyr": 0.0, "netto": 0.0, "ordrer": 0, "enheder": 0})
        t["brutto"] += r["beloeb"]; t["gebyr"] += r["gebyr"]; t["netto"] += r["netto"]; t["ordrer"] += 1
        try:
            t["enheder"] += int(r["antal"])
        except (TypeError, ValueError):
            t["enheder"] += 1
        m = per_month.setdefault(r["dato"][:7] or "?", {}).setdefault(r["valuta"], {"netto": 0.0, "ordrer": 0})
        m["netto"] += r["netto"]; m["ordrer"] += 1
        i = per_item.setdefault(r["vare"] or "?", {}).setdefault(r["valuta"], {"netto": 0.0, "ordrer": 0})
        i["netto"] += r["netto"]; i["ordrer"] += 1
    for grp in (totals, *per_month.values(), *per_item.values()):       # each group is {currency: {numbers}}
        for v in grp.values():
            for k in ("brutto", "gebyr", "netto"):
                if k in v:
                    v[k] = round(v[k], 2)
    dates = [r["dato"] for r in orders if r["talt_med"] and r["dato"]]

    safe = {k: v for k, v in env.items() if k in SAFE_ENV and not re.search(r"(KEY|SECRET|TOKEN|PASSWORD|WEBHOOK)", k, re.I)}
    export = {
        "format": 1,
        "lavet": datetime.now(timezone.utc).isoformat(),
        "beskrivelse": "Alt fra den gamle Eldorado-konto, samlet af skift_konto.py. Beloeb er i ordrens egen valuta. 'netto' = efter Eldorados gebyr.",
        "indstillinger": safe,
        "oversigt": {"ordrer_talt_med": sum(1 for r in orders if r["talt_med"]), "ordrer_i_alt": len(orders),
                     "foerste_dato": min(dates) if dates else None, "sidste_dato": max(dates) if dates else None,
                     "gebyr_procent": pct, "pr_valuta": totals,
                     "pr_maaned": dict(sorted(per_month.items())),
                     "pr_vare": dict(sorted(per_item.items(), key=lambda kv: -sum(x["netto"] for x in kv[1].values())))},
        "ordrer": orders,
        "historik": jread(HERE / "history.json", []),
        "omkostninger": jread(HERE / "costs.json", {}),
        "enhedsomkostninger": jread(HERE / "unitcosts.json", {}),
        "refill_log": jread(HERE / "refill_log.json", []),
        "auto_restock": jread(HERE / "auto_restock.json", {}),
        "fyld_log": jread(HERE / "fyld_log.json", []),
        "opret_log": jread(HERE / "opret_log.json", []),
        "ignorerede_ordrer": [l.split("#")[0].strip() for l in _lines(HERE / "ignore_orders.txt") if l.split("#")[0].strip()],
        "noegler": {"tilbage": len(_lines(HERE / "keys.txt")) + len(_lines(HERE / "keys_inbox.txt")),
                    "brugt": len(_lines(HERE / "keys_used.txt")), "i_gang": len(_lines(HERE / "keys_igang.txt")),
                    "usikre": len(_lines(HERE / "keys_usikre.txt"))},
    }

    def cell(x):
        s = str(x)
        return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s       # nothing a buyer typed may run as a formula in Excel

    def num(x):
        return f"{x:.2f}".replace(".", ",")

    buf = io.StringIO(newline="")
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(["id", "tid_utc", "dato", "vare", "antal", "koeber", "beloeb", "valuta", "gebyr", "netto", "status", "talt_med"])
    for r in orders:
        w.writerow([cell(r["id"]), r["tid"], r["dato"], cell(r["vare"]), r["antal"], cell(r["koeber"]), num(r["beloeb"]), r["valuta"],
                    num(r["gebyr"]), num(r["netto"]), r["status"], "ja" if r["talt_med"] else "nej"])
    return export, buf.getvalue()


def _lines(path):
    try:
        return [l for l in Path(path).read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    except OSError:
        return []


LAESMIG = """Arkiv fra den gamle Eldorado-konto
Lavet: {lavet}

I denne mappe:
  gammel_konto_{stamp}.zip   Alle datafiler fra den gamle konto (ordrer, historik, omkostninger, nøgle-lister, brugere, noter ...)
                             plus arkiv.json og ordrer.csv. Pak den ud for at få filerne, eller brug Gendan på Server-siden.
  arkiv.json                 ALT samlet i én læsbar fil til senere brug (se nedenfor).
  ordrer.csv                 Alle ordrer til Excel (semikolon-adskilt, komma som decimal, UTF-8).
  original\\                  Filerne der blev nulstillet. De er FLYTTET hertil, ikke slettet.
  meta.json                  Lille afkrydsning til skift_konto.py --tjek (ingen nøgler).

arkiv.json:
  oversigt    antal ordrer, første/sidste dato, summer pr. valuta, pr. måned og pr. vare (netto = efter gebyr)
  ordrer      hver ordre: id, tid_utc, dato, vare, antal, koeber, beloeb, valuta, gebyr, netto, status, talt_med
  historik    når penge kom og blev trukket fra igen (history.json)
  omkostninger, enhedsomkostninger, refill_log, auto_restock, fyld_log, opret_log, ignorerede_ordrer, noegler (kun antal)
  indstillinger  kun uskyldige indstillinger fra .env (butiksnavn, gebyr, tidszone) - aldrig nøgler eller webhooks

VIGTIGT: Filerne indeholder købernes brugernavne og dine tal. Del dem ikke, og læg dem aldrig på GitHub
(mappen arkiv\\ er sat til at blive ignoreret af git).

Tilbage til den gamle konto: sæt de gamle nøgler i .env igen og gendan zip-filen
(Server-siden -> Backup -> Gendan, eller pak ud i programmappen med programmerne stoppet).
"""


# ---------------------------------------------------------------- the archive

def make_archive(env, stamp):
    """Writes the archive folder and checks it. Raises on any problem. Nothing is changed outside arkiv\\ and backups\\."""
    names = members()
    outdir = ARKIV / stamp
    n = 1
    while outdir.exists():
        n += 1
        outdir = ARKIV / f"{stamp}-{n}"
    outdir.mkdir(parents=True)
    stamp = outdir.name

    export, csv_text = build_export(env)
    export_bytes = json.dumps(export, ensure_ascii=False, indent=1).encode("utf-8")
    csv_bytes = csv_text.encode("utf-8-sig")
    readme = LAESMIG.format(lavet=datetime.now().strftime("%d-%m-%Y kl. %H:%M"), stamp=stamp).replace("\n", "\r\n").encode("utf-8-sig")

    zname = f"gammel_konto_{stamp}.zip"
    tmp = outdir / (zname + ".tmp")
    sums = {}
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name in names:
            data = (HERE / name).read_bytes()
            sums[name] = hashlib.sha256(data).hexdigest()
            z.writestr(name, data)
        for name, data in (("arkiv.json", export_bytes), ("ordrer.csv", csv_bytes), ("LAESMIG.txt", readme)):
            sums[name] = hashlib.sha256(data).hexdigest()
            z.writestr(name, data)
    # check the zip by reading it back and comparing every file with what was written
    with zipfile.ZipFile(tmp) as z:
        if z.testzip() is not None:
            raise RuntimeError("zip-filen er beskadiget")
        got = set(z.namelist())
        if got != set(sums):
            raise RuntimeError("zip-filen mangler filer")
        for name, h in sums.items():
            if hashlib.sha256(z.read(name)).hexdigest() != h:
                raise RuntimeError(f"zip-filen stemmer ikke for {name}")
    leaked = [x for x in sums if is_secret(x)]
    if leaked:
        raise RuntimeError("hemmelig fil i arkivet: " + ", ".join(leaked))
    tmp.replace(outdir / zname)
    (outdir / "arkiv.json").write_bytes(export_bytes)
    (outdir / "ordrer.csv").write_bytes(csv_bytes)
    (outdir / "LAESMIG.txt").write_bytes(readme)
    cid = env.get("ELDORADO_CLIENT_ID", "")
    (outdir / "meta.json").write_text(json.dumps({"stamp": stamp, "klient_hash": hashlib.sha256(cid.encode()).hexdigest()[:16] if cid else "",
                                                  "butik": env.get("SHOP_NAME", "")}, ensure_ascii=False, indent=1), encoding="utf-8")

    # the same zip as a normal dashboard backup, so the Restore button on the Server page can bring it back
    BACKUPS.mkdir(exist_ok=True)
    bname = ""
    try:
        when = datetime.strptime(stamp[:17], "%Y-%m-%d_%H%M%S")
        while (BACKUPS / f"backup-{when.strftime('%Y-%m-%d_%H%M%S')}-manual.zip").exists():
            when += timedelta(seconds=1)                       # never overwrite an earlier backup
        bname = f"backup-{when.strftime('%Y-%m-%d_%H%M%S')}-manual.zip"
        btmp = BACKUPS / (bname + ".tmp")
        shutil.copyfile(outdir / zname, btmp)
        btmp.replace(BACKUPS / bname)
    except (ValueError, OSError):
        bname = ""                                             # the archive folder is the real copy; this one is a convenience
    return {"dir": outdir, "zip": outdir / zname, "backup": bname, "files": len(names), "export": export}


# ---------------------------------------------------------------- the reset

def reset(outdir, env):
    """Moves the old account's files into  <arkiv>\\original\\  and writes the clean start files. Returns what was done."""
    orig = outdir / "original"
    orig.mkdir(exist_ok=True)
    moved = []
    for name in RESET_NAMES:
        p = HERE / name
        if p.is_file():
            p.replace(orig / name)
            moved.append(name)
    # costs: the cost lines belong to the old account's months and would show as losses on the new one; the price per key stays
    cp = HERE / "costs.json"
    if cp.is_file():
        old = jread(cp, {})
        kc = old.get("key_cost") if isinstance(old, dict) and isinstance(old.get("key_cost"), dict) else None
        cp.replace(orig / "costs.json")
        moved.append("costs.json (omkostningslinjer; pris pr. key beholdt)")
        if kc:
            _write_json(cp, {"items": [], "key_cost": kc})
    # auto restock: an EMPTY saved list, so neither the old offer/offer2 programs start for offers the new account does not have
    ap = HERE / "auto_restock.json"
    if ap.is_file():
        ap.replace(orig / "auto_restock.json")
        moved.append("auto_restock.json")
    _write_json(ap, {"version": 1, "saved": time.strftime("%Y-%m-%d %H:%M:%S"), "entries": []}, indent=1)
    return moved


def _write_json(path, data, indent=None):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------- the pieces the user sees

def overview(env):
    names = members()
    total = sum((HERE / n).stat().st_size for n in names)
    ledger = jread(HERE / "ledger.json", {})
    db = jread(HERE / "orders_db.json", {})
    say(f"  Datafiler der gemmes: {len(names)} ({human(total)})")
    say(f"  Ordrer i totalerne:   {len(ledger) if isinstance(ledger, dict) else 0}")
    say(f"  Ordrer i ordre-siden: {len(db) if isinstance(db, dict) else 0}")
    hist = jread(HERE / "history.json", [])
    say(f"  Historik-linjer:      {len(hist) if isinstance(hist, list) else 0}")
    keys = {"tilbage": len(_lines(HERE / "keys.txt")) + len(_lines(HERE / "keys_inbox.txt")), "brugt": len(_lines(HERE / "keys_used.txt"))}
    say(f"  Keys: {keys['tilbage']} tilbage, {keys['brugt']} brugt (bliver ved at ligge, de er dine)")
    for f, what in (("keys_igang.txt", "i gang"), ("keys_usikre.txt", "usikre")):
        n = len(_lines(HERE / f))
        if n:
            say(f"  OBS: {n} keys er markeret som {what} ({f}). De kan ligge paa et offer paa den GAMLE konto - tjek dem dér.")


def tjek():
    """Does the login in .env work, and is it a different account than the archived one? Changes nothing."""
    env = read_env()
    say("Tjekker nøglerne i .env (der ændres ingenting) ...")
    if not env.get("ELDORADO_CLIENT_ID") or not env.get("ELDORADO_CLIENT_SECRET"):
        say("FEJL: ELDORADO_CLIENT_ID og ELDORADO_CLIENT_SECRET skal stå i .env.")
        return 1
    same_id_as_archive = False
    for m in sorted(ARKIV.glob("*/meta.json")):
        h = jread(m, {}).get("klient_hash", "")
        if h and h == hashlib.sha256(env["ELDORADO_CLIENT_ID"].encode()).hexdigest()[:16]:
            same_id_as_archive = True       # only a hint: the archive may have been made AFTER the keys were changed
    try:
        dup = [l for l in (HERE / ".env").read_text(encoding="utf-8-sig").splitlines() if re.match(r"\s*ELDORADO_CLIENT_(ID|SECRET)\s*=", l)]
        if len(dup) > 2:
            say("OBS: ELDORADO_CLIENT_ID / ELDORADO_CLIENT_SECRET står flere gange i .env. Den SIDSTE linje tæller. Slet de gamle linjer.")
    except OSError:
        pass
    try:
        from eldorado_client import EldoradoClient
        c = EldoradoClient()
        c._refresh_token()
    except KeyError:
        say("FEJL: nøglerne mangler i .env.")
        return 1
    except Exception as e:
        resp = getattr(e, "response", None)
        code = getattr(resp, "status_code", None)
        if code in (400, 401, 403):
            say(f"FEJL {code}: Eldorado afviser nøglerne. Tjek at ID og hemmelighed er kopieret helt, uden mellemrum, og at de er fra den nye konto.")
        else:
            say(f"FEJL: kunne ikke tale med Eldorado ({type(e).__name__}). Tjek internettet og prøv igen.")
        return 1
    say("OK: login på Eldorado virker.")

    def attempt(fn):
        """(ok, result, why) - a failed call never stops the check, we report what each one did."""
        try:
            return True, fn(), ""
        except Exception as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            return False, None, f"HTTP {code}" if code else type(e).__name__

    ok_e, flag, _ = attempt(c.seller_api_eligibility)
    if ok_e and isinstance(flag, dict) and "isEligible" in flag:
        say(f"Eldorados svar om Seller API-adgang: isEligible = {str(flag['isEligible']).lower()} (kun til information - de rigtige opslag herunder afgør det)")
    seen, why_o = set(), ""
    for st in ("Paid", "Delivered", "Received", "Completed"):
        ok_s, d, why = attempt(lambda st=st: c.list_seller_orders(st, 50))
        if not ok_s:
            why_o = why
            break
        seen |= {o.get("id") for o in ((d or {}).get("results") or []) if isinstance(o, dict) and o.get("id")}
    ok_o = not why_o
    ok_f, offers, why_f = attempt(lambda: c.request("GET", "/api/flexibleOffers/me/search",
                                                   params={"offerState": "Active", "category": "Account", "pageIndex": 1, "pageSize": 1}))
    say("Ordre-opslag:  " + (f"virker ({len(seen)} nyeste ordrer fundet)" if ok_o else f"FEJL ({why_o})"))
    say("Offer-opslag:  " + ("virker" if ok_f else f"FEJL ({why_f})"))
    if not (ok_o and ok_f):
        denied = "403" in why_o + why_f or "401" in why_o + why_f
        if denied:
            say("FEJL: Eldorado afviser opslagene. Kontoen har ikke adgang til Seller API med de nøgler.")
            say("Tjek at nøglerne er lavet på den nye konto (Dashboard -> Seller API), og at de ikke er udløbet.")
            say("Hjælper det ikke, så kontakt Eldorado support (https://www.eldorado.gg/contact-us) og vis dem teksten ovenfor.")
        else:
            say("FEJL: kunne ikke gennemføre opslagene (se ovenfor). Tjek internettet og prøv igen.")
        return 1
    archived = set()
    for f in sorted(ARKIV.glob("*/arkiv.json")):
        try:
            archived |= {o.get("id") for o in (json.loads(f.read_text(encoding="utf-8")).get("ordrer") or []) if isinstance(o, dict) and o.get("id")}
        except (OSError, ValueError):
            pass
    if archived and seen:
        both = archived & seen
        if both:
            say(f"FEJL: {len(both)} af kontoens {len(seen)} nyeste ordrer findes i arkivet fra den GAMLE konto. Nøglerne i .env hører altså til den gamle konto.")
            say("Log ind på den NYE konto, lav nøgler under Dashboard -> Seller API, og sæt dem i .env.")
            return 1
        say(f"Kontoen er en anden end den arkiverede: ingen af de {len(seen)} nyeste ordrer findes i arkivet fra den gamle konto.")
    elif archived:
        say("Kontoen har ingen ordrer endnu, så jeg kan ikke se, om den er en anden end den gamle. Opslagene virker.")
    if same_id_as_archive:
        say("Bemærk: Client ID er det samme som da arkivet blev lavet. Det er forventet, hvis du skiftede nøglerne i .env FØR du kørte skift_konto.bat.")
    say(f"Butiksnavn i Discord-beskeder: {env.get('SHOP_NAME') or '(ikke sat)'}   <- ret SHOP_NAME i .env, hvis det er en anden butik")
    say("Nu kan du køre opdater.bat.")
    return 0


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    args = set(sys.argv[1:])
    os.chdir(HERE)
    if "--tjek" in args:
        return tjek()
    env = read_env()
    se, kun_arkiv, ja, tving = "--se" in args, "--kun-arkiv" in args, "--ja" in args, "--tving" in args

    say("=== Skift Eldorado-konto ===")
    say()
    overview(env)
    say()
    if not se:
        busy = listening_ports(env)
        if busy and not tving:
            say("Programmerne kører stadig. Luk dem først, ellers skriver de i filerne under arkiveringen:")
            for port, what in busy[:6]:
                say(f"   - {what} (port {port})")
            say("Luk vinduet med start_all/opdater.bat, eller stop opgaven NexoShop (Task Scheduler / skift_konto.bat gør det for dig).")
            say("Intet er ændret. (Er du sikker på at de er stoppet, kan du køre med --tving.)")
            return 2

    will_move = [n for n in RESET_NAMES if (HERE / n).is_file()] + [n for n in ("costs.json", "auto_restock.json") if (HERE / n).is_file()]
    say("Det der nulstilles (flyttes til arkivet, slettes ikke): " + (", ".join(will_move) if will_move else "ingenting - der er intet at nulstille"))
    say("Det der IKKE røres: .env, keys*.txt, brugere/adgangskoder, noter, Discord-brætternes beskeder, info-tekster, backups.")
    if se:
        say()
        say("(--se: der er ikke ændret noget)")
        return 0
    say()
    if not kun_arkiv and not ja:
        try:
            ans = input("Skriv NULSTIL og tryk Enter for at gemme alt og starte frisk (alt andet afbryder): ").strip()
        except EOFError:
            ans = ""
        if ans != "NULSTIL":
            say("Afbrudt - intet er ændret.")
            return 1

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    say("Gemmer alt i arkivet ...")
    try:
        res = make_archive(env, stamp)
    except Exception as e:
        say(f"FEJL under arkivering: {type(e).__name__}: {e}")
        say("Intet er nulstillet. Ret problemet og kør igen.")
        return 1
    ex = res["export"]["oversigt"]
    say(f"Arkiv klar og kontrolleret: {res['dir']}")
    say(f"   {res['files']} datafiler + arkiv.json + ordrer.csv ({ex['ordrer_i_alt']} ordrer) i {res['zip'].name}")
    if res["backup"]:
        say(f"   Kopi lagt i backups\\{res['backup']} (Gendan-knappen på Server-siden)")
    if kun_arkiv:
        say("Kun arkiv - der er ikke nulstillet noget.")
        return 0
    try:
        moved = reset(res["dir"], env)
    except OSError as e:
        say(f"FEJL under nulstilling: {type(e).__name__}: {e}")
        say("Arkivet er helt og i sikkerhed, og de filer der allerede er flyttet ligger i arkivets mappe original. Luk alt der bruger filerne, og kør skift_konto igen.")
        return 1
    say()
    say("Nulstillet (flyttet til arkiv\\" + res["dir"].name + "\\original): " + (", ".join(moved) if moved else "intet"))
    say("Auto restock-listen er sat til TOM, så de gamle offer/offer2-programmer ikke starter. Vælg de nye offers på siden Auto restock.")
    say()
    say("Næste skridt:")
    say("  1. Åbn .env og skift ELDORADO_CLIENT_ID og ELDORADO_CLIENT_SECRET til den nye kontos nøgler")
    say("     (og SHOP_NAME / Discord-webhooks hvis det er en anden butik).")
    say("  2. py skift_konto.py --tjek       tjekker at nøglerne virker")
    say("  3. opdater.bat                    starter alt igen")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nAfbrudt.")
        sys.exit(1)
