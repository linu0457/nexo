"""Kopierer offers fra din GAMLE Eldorado-konto over paa din NYE konto - kun selve offeret (titel, beskrivelse, pris, billeder,
valg), ikke alle kontiene. Hvert nyt offer faar 1 key fra keys.txt (Eldorado kraever en konto for at oprette et offer) og bliver
sat paa PAUSE. Du saetter dem live paa siden Create, og Auto restock fylder dem op bagefter.

  py kopier_til_ny.py                 viser den gamle kontos offers med numre og spoerger hvilke du vil kopiere
  py kopier_til_ny.py --se            viser kun hvad der ville blive oprettet (der oprettes intet, ingen key bruges)
  py kopier_til_ny.py --alle          vaelger alle offers (spoerger stadig om du vil oprette)
  py kopier_til_ny.py --nr 1,3-5      vaelger de numre
  py kopier_til_ny.py --ja            spoerger ikke - opretter med det samme
  py kopier_til_ny.py --skift "Nexo-Shop=>Platino"   skifter et ord i titel og beskrivelse (kan skrives flere gange)
  py kopier_til_ny.py --igen          kopierer ogsaa offers der allerede er kopieret een gang

De NYE noegler er dem i .env (ELDORADO_CLIENT_ID / ELDORADO_CLIENT_SECRET). De GAMLE noegler skriver du ogsaa i .env, som to
ekstra linjer (aldrig i chatten):
  GAMMEL_ELDORADO_CLIENT_ID=...
  GAMMEL_ELDORADO_CLIENT_SECRET=...
Slet de to linjer igen, naar du er faerdig.

Den gamle konto bliver KUN laest (der sendes aldrig andet end GET dertil). Paa den nye konto oprettes offeret, saettes paa pause
og laeses tilbage fra Eldorado og sammenlignes med originalen. Er der forskel, eller afviser Eldorado det, stopper det med det
samme, saa der ikke kommer flere forkerte. Offers der allerede er kopieret springes over, saa du kan koere den igen.
Afslutning: 0 = ok, 1 = noget gik galt eller blev sprunget over, 3 = de gamle noegler mangler / er ugyldige.
"""
import argparse
import os
import re
import sys
import time

import requests

import offer as O
import opret_offer as C
from ligg_op_nye import all_offers, title_of

ENV_ID, ENV_SECRET = "GAMMEL_ELDORADO_CLIENT_ID", "GAMMEL_ELDORADO_CLIENT_SECRET"
SKIP_TEXT = {
    "read": "kunne ikke laese det fra den gamle konto",
    "nofile": "teksten til Additional info mangler (info_1ar.txt / info_2ar.txt / additional_info.txt)",
    "toolong": "Additional info-teksten er for lang",
    "done": "er allerede kopieret (brug --igen for at tage det en gang til)",
    "nokeys": "ikke flere keys i keys.txt",
}


class ReadOnly:
    """Wraps the OLD account's client: only GET goes through. Anything else is refused before it leaves the computer."""

    def __init__(self, client):
        self._c = client

    def request(self, method, path, **kw):
        if str(method).upper() != "GET":
            raise RuntimeError(f"Den gamle konto maa kun laeses ({method} {path} blev stoppet).")
        return self._c.request(method, path, **kw)

    def __getattr__(self, name):
        return getattr(self._c, name)


def parse_numbers(text, n):
    """'1,3-5' -> [1,3,4,5] (only 1..n, no repeats). Returns None when the text is not understood."""
    out = []
    for part in re.split(r"[,\s;]+", (text or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            return None
        a = int(m.group(1))
        b = int(m.group(2) or a)
        if a > b or a < 1 or b > n:
            return None
        out += [i for i in range(a, b + 1) if i not in out]
    return out or None


def parse_rules(values):
    """['a=>b', ...] -> [(a, b)]. Raises ValueError on a text without =>."""
    rules = []
    for v in values or []:
        if "=>" not in v:
            raise ValueError(f"'{v}': skriv det som  gammelt=>nyt")
        a, b = v.split("=>", 1)
        if not a.strip():
            raise ValueError(f"'{v}': der skal staa et ord foer =>")
        rules.append((a.strip(), b.strip()))
    return rules


def swap_text(text, rules):
    n = 0
    for old, new in rules:
        text, k = re.subn(re.escape(old), lambda _m, new=new: new, text or "", flags=re.I)
        n += k
    return text, n


def build_plan(old, entries, rules, loader, done_ids, keys_left, again=False):
    """Reads each chosen offer from the OLD account (reads only). Each item: status ok | skip (reason) | nokeys."""
    items = []
    for o, state in entries:
        oid = o.get("id")
        it = {"id": oid, "status": "ok", "reason": "", "title": title_of(o), "new_title": "", "kind": "", "info_file": "", "new_id": "",
              "msg": "", "state": state, "swapped": 0}
        items.append(it)
        if oid in done_ids and not again:
            it.update(status="skip", reason="done")
            continue
        try:
            src = C.private(old, oid)
        except requests.RequestException as e:
            it.update(status="skip", reason="read", msg=C.err_text(e))
            continue
        if not src.get("offerTitle"):
            it.update(status="skip", reason="read", msg="ingen titel")
            continue
        it["_src"] = src
        it["title"] = src["offerTitle"]
        it["new_title"], n1 = swap_text(src["offerTitle"], rules)
        it["_desc"], n2 = swap_text(src.get("description") or "", rules)
        it["swapped"] = n1 + n2
        kind = C.kind_of_title(it["new_title"]) or "default"
        text, fname = loader(kind)
        it["kind"], it["info_file"] = kind, fname
        if text is None or not text.strip():
            it.update(status="skip", reason="nofile", msg=fname)
            continue
        n = len(O.final_info(text))
        if n > O.MAX_INFO:
            it.update(status="skip", reason="toolong", msg=f"{fname}: {n}/{O.MAX_INFO}")
    left = keys_left
    for it in items:
        if it["status"] == "ok":
            if left > 0:
                left -= 1
            else:
                it["status"] = "nokeys"
    return {"items": items, "ok": sum(1 for i in items if i["status"] == "ok")}


def price_of(src):
    p = (src or {}).get("pricePerUnit") or {}
    return f"{p.get('amount')} {p.get('currency')}" if p.get("amount") is not None else "?"


def print_plan(plan, say):
    say("\nDet her ville blive oprettet paa den NYE konto (paa pause, 1 key i hver):\n")
    for n, it in enumerate(plan["items"], 1):
        if it["status"] == "ok":
            extra = f"  ({it['swapped']} ord skiftet)" if it["swapped"] else ""
            say(f"  {n:>2}) {it['new_title'][:64]:<64} {price_of(it['_src']):>10}  tekst: {it['info_file']}{extra}")
        else:
            why = SKIP_TEXT.get(it["reason"] or it["status"], it["reason"] or it["status"])
            say(f"  {n:>2}) SPRINGES OVER: {it['title'][:50]} - {why}" + (f" ({it['msg']})" if it["msg"] and it["reason"] != "done" else ""))


def get_old_client(env=None):
    """The OLD account's client from .env, or (None, message)."""
    env = os.environ if env is None else env
    cid, sec = env.get(ENV_ID, "").strip(), env.get(ENV_SECRET, "").strip()
    if not cid or not sec:
        return None, ("De GAMLE noegler mangler i .env. Skriv de to linjer i filen .env (aldrig i chatten):\n"
                      f"   {ENV_ID}=...\n   {ENV_SECRET}=...\n"
                      "Slet dem igen, naar du er faerdig.")
    if cid == env.get("ELDORADO_CLIENT_ID", "").strip():
        return None, ("De gamle noegler er de samme som de nye (ELDORADO_CLIENT_ID). Saa er det den samme konto - der er intet at kopiere.\n"
                      f"Ret {ENV_ID} / {ENV_SECRET} til den GAMLE kontos noegler.")
    from eldorado_client import EldoradoClient
    return EldoradoClient(cid, sec), ""


def login_ok(client, what, say):
    try:
        refresh = getattr(client, "_refresh_token", None)
        if refresh:
            refresh()
        return True
    except requests.HTTPError as e:
        r = e.response
        code = r.status_code if r is not None else "?"
        say(f"  [FEJL] Login paa {what} konto afvist (fejl {code}). Er noeglerne rigtige og ikke udloebet?")
    except requests.RequestException:
        say(f"  [FEJL] Ingen forbindelse til Eldorado ved login paa {what} konto.")
    except KeyError:
        say(f"  [FEJL] Noeglerne til {what} konto mangler i .env.")
    return False


def main(argv=None, old=None, new=None, keys=None, loader=None, ask=input, say=print):
    ap = argparse.ArgumentParser(description="Kopier offers fra den gamle Eldorado-konto til den nye (kun offeret, ikke kontiene).")
    ap.add_argument("--se", action="store_true")
    ap.add_argument("--alle", action="store_true")
    ap.add_argument("--nr")
    ap.add_argument("--ja", action="store_true")
    ap.add_argument("--igen", action="store_true")
    ap.add_argument("--skift", action="append", default=[])
    args = ap.parse_args(argv)
    try:
        rules = parse_rules(args.skift)
    except ValueError as e:
        say(f"STOPPET: {e}")
        return 1

    if old is None:
        old, msg = get_old_client()
        if old is None:
            say(msg)
            return 3
    if new is None:
        from eldorado_client import EldoradoClient
        try:
            new = EldoradoClient()
        except KeyError:
            say("De NYE noegler (ELDORADO_CLIENT_ID / ELDORADO_CLIENT_SECRET) mangler i .env.")
            return 1
    old = old if isinstance(old, ReadOnly) else ReadOnly(old)

    say("Tjekker begge konti ...")
    ok_old, ok_new = login_ok(old, "den GAMLE", say), login_ok(new, "den NYE", say)
    if not ok_old:
        return 3
    if not ok_new:
        return 1

    say("\nHenter den gamle kontos offers ...")
    try:
        offers = all_offers(old)
    except requests.RequestException as e:
        say(f"STOPPET: kunne ikke laese den gamle kontos offers ({C.err_text(e)}).")
        return 1
    if not offers:
        say("Den gamle konto har ingen offers (Active, Paused, Draft ...). Der er intet at kopiere.")
        return 1
    say("\nDen gamle kontos offers:\n")
    for n, (o, st) in enumerate(offers, 1):
        say(f"  {n:>2}) {title_of(o)[:66]:<66} {C.price_text(o):>10}  {st}")

    if args.alle:
        chosen = list(range(1, len(offers) + 1))
    elif args.nr:
        chosen = parse_numbers(args.nr, len(offers))
        if not chosen:
            say(f"STOPPET: --nr '{args.nr}' er ikke numre fra listen (1-{len(offers)}).")
            return 1
    else:
        chosen = None
        while chosen is None:
            s = ask("\nHvilke vil du kopiere? Skriv numre (fx 1,3-5) eller 'alle' (tom = afbryd): ").strip().lower()
            if not s:
                say("Afbrudt - intet er oprettet.")
                return 0
            chosen = list(range(1, len(offers) + 1)) if s in ("alle", "a", "all") else parse_numbers(s, len(offers))
            if chosen is None:
                say("Det forstod jeg ikke. Skriv fx  2  eller  1,3-5  eller  alle.")

    keys = keys if keys is not None else C.FileKeys()
    loader = loader or C.info_text
    done = {e.get("src") for e in C.read_log() if e.get("src")}
    plan = build_plan(old, [offers[i - 1] for i in chosen], rules, loader, done, keys.left(), again=args.igen)
    print_plan(plan, say)
    nk = sum(1 for i in plan["items"] if i["status"] == "nokeys")
    if nk:
        say(f"\n  OBS: der er kun {keys.left()} key(s) i keys.txt, saa {nk} offer(s) kan ikke oprettes nu. Laeg flere keys i keys.txt og koer igen.")
    if not plan["ok"]:
        say("\nIntet at oprette.")
        return 1
    if args.se:
        say("\n--se: der er ikke oprettet noget, og ingen key er brugt.")
        return 0
    if not args.ja and ask(f"\nSkriv ja for at oprette {plan['ok']} offer(s) paa den NYE konto: ").strip().lower() not in ("ja", "j", "yes", "y"):
        say("Afbrudt - intet er oprettet.")
        return 0

    shown = {}
    total = len(plan["items"])

    def emit(msg=None):
        for n, it in enumerate(plan["items"], 1):
            st = it["status"]
            if st in ("done", "check", "failed") and shown.get(it["id"]) != st:
                shown[it["id"]] = st
                label = {"done": "oprettet og tjekket", "check": "OPRETTET, MEN IKKE HELT ENS MED ORIGINALEN", "failed": "FEJLEDE"}[st]
                say(f"  [{n}/{total}] {it['new_title'][:56]}: {label}" + (f" ({it['msg']})" if it["msg"] else "")
                    + (f"  id {it['new_id']}" if it["new_id"] else ""))

    say("\nOpretter (en ad gangen, paa pause) ...")
    res = C.execute(new, plan, keys, emit=emit, loader=loader)
    made = sum(1 for i in plan["items"] if i["new_id"])
    bad = [i for i in plan["items"] if i["status"] in ("check", "failed")]
    say(f"\nFaerdig: {made} offer(s) oprettet paa pause paa den nye konto.")
    if res["state"] != "done":
        say(f"STOPPET: {res['error'] or res['state']}")
        say("Der er ikke oprettet flere. Det der allerede er oprettet staar paa pause. Koer programmet igen, naar fejlen er rettet:")
        say("de offers der allerede er kopieret bliver sprunget over.")
    if bad:
        say("Tjek disse paa siden Create (de staar paa pause), og slet dem hvis de er forkerte:")
        for i in bad:
            say(f"   - {i['new_title'][:60]}: {i['msg']}")
    if made:
        say("\nNaeste skridt: aabn siden Create i dashboardet, tjek offerne og saet dem live. Saet dem derefter i Auto restock,")
        say("saa fyldes de op med keys. Husk at slette de to GAMMEL_-linjer i .env.")
    return 0 if res["state"] == "done" and not bad else 1


if __name__ == "__main__":
    sys.exit(main())
