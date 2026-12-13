"""Lægger keys tilbage i koeen, selvom de staar i keys_used.txt (fx keys der laa paa et offer paa den gamle konto, men aldrig blev solgt).
Siden "Keys" i dashboardet springer keys over, der staar i keys_used.txt, fordi de ser ud som allerede lagt op. Det her program goer det
du ellers ikke kan: det tager de keys du giver det, fjerner dem fra keys_used.txt og lægger dem forrest i keys.txt. Auto restock
lægger dem saa op, naar et offer mangler lager.

  py genbrug_keys.py              laeser keys fra filen keys_genbrug.txt (en pr. linje), tjekker dem og spoerger foer noget aendres
  py genbrug_keys.py --se         viser kun hvad der ville ske (aendrer intet)
  py genbrug_keys.py --ja         spoerger ikke
  py genbrug_keys.py --uden-eldorado   springer tjekket "ligger den oppe nu" over (kun hvis Eldorado ikke kan naas)

Foer en key lægges i koeen tjekker programmet, at den:
  - ikke allerede staar i koeen (keys.txt / keys_inbox.txt / keys_igang.txt)
  - ikke ligger oppe paa et offer paa din konto lige nu (ellers ville den ligge to steder)
  - ikke er redeemet (hvis du har en eksport fra key-siden: keys-<tal>.csv eller keys_status.csv i mappen eller i Downloads)
Findes den ikke i eksporten, bliver den lagt i koeen alligevel, men programmet siger hvor mange der var ukendte.
Der laves foerst en kopi af keys.txt og keys_used.txt i mappen keys_backup. Programmet roerer ikke Eldorado (kun laesning).
Afslutning: 0 = ok, 1 = der blev ikke aendret noget / noget gik galt.
"""
import argparse
import re
import sys
import time
from pathlib import Path

import requests

import keyfiles as KF
import offer as O
import ret_offers as RO
import tjek_keys as TK
from ligg_op_nye import all_offers

INPUT = Path("keys_genbrug.txt")
BACKUP_DIR = Path("keys_backup")
QUEUE_FILES = (("keys.txt", O.KEYS_FILE), ("keys_inbox.txt", O.INBOX_FILE), ("keys_igang.txt", TK.INFLIGHT_FILE))
TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+){2,}")
sleep = time.sleep


def parse_keys(text):
    """Keys from pasted text: every token that looks like a key (letters/digits with dashes). Lines starting with # are notes.
    Returns (keys_in_order_without_repeats, how_many_repeats)."""
    out, seen, repeats = [], set(), 0
    for raw in str(text).splitlines():
        line = raw.strip().lstrip("﻿")
        if not line or line.startswith("#"):
            continue
        for tok in TOKEN_RE.findall(line):
            if tok.lower() in seen:
                repeats += 1
            else:
                seen.add(tok.lower())
                out.append(tok)
    return out, repeats


def live_keys(client, say):
    """{key_lower} of every account that is for sale now (reads only). Raises requests.RequestException on trouble."""
    live = set()
    for o, _state in all_offers(client):
        slots = RO.get_slots(client, o.get("id"), say)
        for s in slots:
            _kind, key = TK.key_of_slot(s)
            if key:
                live.add(key.lower())
        sleep(TK.PAUSE)
    return live


def apply_changes(keys, stamp):
    """Everything happens while keys.lock is held, so no refill can touch keys.txt in the middle of it:
    1) a copy of keys.txt and keys_used.txt in keys_backup\\<stamp>\\   2) the keys go first in keys.txt   3) they leave keys_used.txt.
    (Step 2 comes before 3, so a crash in between never loses a key: at worst a key stands in both files.)
    Returns (lines removed from keys_used.txt, backup folder or None)."""
    gone = {k.lower() for k in keys}
    try:
        with O.keys_lock():
            folder = BACKUP_DIR / stamp
            made = False
            for f in (O.KEYS_FILE, O.USED_FILE):
                if f.exists():
                    folder.mkdir(parents=True, exist_ok=True)
                    KF.write_bytes(folder / f.name, KF.read_bytes(f))
                    made = True
            have = KF.read_text(O.KEYS_FILE) if O.KEYS_FILE.exists() else ""
            KF.write_text(O.KEYS_FILE, "\n".join(keys) + "\n" + have)
            removed = 0
            if O.USED_FILE.exists():
                lines = KF.read_text(O.USED_FILE).splitlines()
                rest = [l for l in lines if l.strip().lower() not in gone]
                removed = len(lines) - len(rest)
                KF.write_text(O.USED_FILE, "\n".join(rest) + ("\n" if rest else ""))
            return removed, (folder if made else None)
    except SystemExit as e:
        raise RuntimeError(str(e))


def main(argv=None, client=None, say=print, ask=input):
    ap = argparse.ArgumentParser(description="Laeg keys tilbage i koeen (ogsaa dem der staar i keys_used.txt).")
    ap.add_argument("--se", action="store_true")
    ap.add_argument("--ja", action="store_true")
    ap.add_argument("--uden-eldorado", action="store_true")
    ap.add_argument("--fil", default=str(INPUT))
    args = ap.parse_args(argv)

    src = Path(args.fil)
    try:
        text = src.read_text(encoding="utf-8-sig")
    except OSError:
        say(f"Fandt ikke filen {src.name}. Laeg keys i den (en pr. linje) og koer igen.")
        return 1
    keys, repeats = parse_keys(text)
    if not keys:
        say(f"Der staar ingen keys i {src.name}.")
        return 1
    say(f"Laeste {len(keys)} keys fra {src.name}" + (f" ({repeats} der stod flere gange er kun talt een gang)." if repeats else "."))

    # 1. already in the queue / used
    queued = set()
    for _name, path in QUEUE_FILES:
        queued |= {k.lower() for k in (TK.read_keys(path) or [])}
    used = {k.lower() for k in (TK.read_keys(O.USED_FILE) or [])}
    skip = {}
    for k in keys:
        if k.lower() in queued:
            skip[k.lower()] = "staar allerede i koeen"

    # 2. live on Eldorado now
    if not args.uden_eldorado:
        say("Tjekker hvad der ligger oppe paa Eldorado lige nu (laeser kun) ...")
        try:
            client = client or __import__("eldorado_client").EldoradoClient()
            live = live_keys(client, say)
        except (requests.RequestException, KeyError) as e:
            say(f"STOPPET: kunne ikke laese hvad der ligger oppe ({type(e).__name__}). Der er ikke aendret noget.")
            say("Proev igen om lidt. Er det Eldorado der er nede, kan du koere  py genbrug_keys.py --uden-eldorado  hvis du selv er sikker paa at de ikke ligger oppe.")
            return 1
        for k in keys:
            if k.lower() in live and k.lower() not in skip:
                skip[k.lower()] = "ligger allerede oppe paa et offer"

    # 3. redeemed (needs the export from the key site)
    status_file = TK.find_status()
    status = {}
    if status_file:
        try:
            status, _d = TK.read_status(status_file)
        except (OSError, UnicodeDecodeError, ValueError) as e:
            say(f"  OBS: kunne ikke laese eksporten {status_file.name} ({type(e).__name__}) - jeg kan ikke tjekke om keys er redeemet.")
            status_file = None
    if status_file:
        say(f"Redeem-tjek med {status_file.name} (gemt {time.strftime('%Y-%m-%d %H:%M', time.localtime(status_file.stat().st_mtime))}).")
    else:
        say("OBS: ingen eksport fra key-siden fundet, saa jeg kan IKKE se om nogen af keysene er redeemet. Hent en frisk CSV (alle keys) og koer igen, hvis du vil have det tjekket.")
    unknown = 0
    for k in keys:
        if k.lower() in skip or not status_file:
            continue
        st = status.get(k.lower())
        if st is None:
            unknown += 1
        elif st not in ("active", ""):
            skip[k.lower()] = f"er allerede brugt ({st})"

    ok = [k for k in keys if k.lower() not in skip]
    say(f"\nResultat af tjekket: {len(ok)} keys kan lægges i koeen, {len(keys) - len(ok)} springes over.")
    by_reason = {}
    for k in keys:
        if k.lower() in skip:
            by_reason.setdefault(skip[k.lower()], []).append(k)
    for reason, ks in by_reason.items():
        say(f"  SPRINGES OVER ({reason}): {len(ks)}")
        for k in ks[:10]:
            say(f"      {k}")
        if len(ks) > 10:
            say(f"      ... og {len(ks) - 10} flere")
    if unknown:
        say(f"  OBS: {unknown} af keysene staar ikke i eksporten (jeg kan ikke se om de er brugt). De lægges i koeen alligevel.")
    in_used = sum(1 for k in ok if k.lower() in used)
    say(f"  {in_used} af dem staar i keys_used.txt og bliver fjernet derfra (saa de ikke staar der to gange).")
    if not ok:
        say("\nIntet at lægge i koeen.")
        return 1
    if args.se:
        say("\n--se: der er ikke aendret noget.")
        return 0
    if not args.ja and ask(f"\nSkriv ja for at lægge {len(ok)} keys forrest i koeen: ").strip().lower() not in ("ja", "j", "yes", "y"):
        say("Afbrudt - intet er aendret.")
        return 0

    try:
        removed, folder = apply_changes(ok, time.strftime("%Y%m%d-%H%M%S"))
    except (RuntimeError, OSError) as e:
        say(f"STOPPET: {e}. Der er ikke aendret noget i koeen." if isinstance(e, RuntimeError) else f"STOPPET: kunne ikke skrive filerne ({type(e).__name__}). Tjek keys.txt og keys_used.txt med tjek_keys.bat.")
        return 1
    try:
        src.write_text("", encoding="utf-8")   # the pasted keys are not left lying around
    except OSError:
        pass
    say(f"\nFaerdig: {len(ok)} keys ligger nu forrest i keys.txt" + (f", {removed} linje(r) fjernet fra keys_used.txt" if removed else "") + ".")
    if folder:
        say(f"En kopi af de gamle filer ligger i {folder}.")
    say("Auto restock lægger dem op, naar et offer mangler lager. Tjek med tjek_keys.bat bagefter, hvis du vil.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
