"""Retter de konti der ALLEREDE ligger oppe paa dine offers: keyen kommer i Login (foerste felt) i stedet for kun at staa i
Additional info, og Additional info faar den nuvaerende tekst (fra info_1ar.txt / additional_info.txt / info_2ar.txt, samme valg
som Auto restock og Fyld op bruger). Det er de samme konti og de samme keys - kun Login og Additional info aendres.

  py ret_offers.py                -> viser hvad der ville blive rettet, og spoerger inden der aendres noget (skriv RET)
  py ret_offers.py --se           -> viser kun hvad der ville blive rettet (aendrer ingenting)
  py ret_offers.py --test         -> retter kun den FOERSTE konto der skal rettes (til at proeve foerst)
  py ret_offers.py --gendan       -> saetter kontoerne tilbage fra den nyeste sikkerhedskopi (eller  --gendan FIL)
  py ret_offers.py --link         -> skifter KUN to ting i Additional info paa ALLE kontoer paa ALLE dine offers (1 aar, 2 aar, alle):
                                       det gamle link (elitekeys.site/s/nexoshop -> epixkeys.site/s/redeem) og
                                       trin 3 ("using your email" -> "using a username (not an email)").
                                     Intet andet roeres: Login, keyen, adgangskode og resten af teksten bliver som de er.
                                     Kan koeres igen og igen - konti der allerede er rettet springes over.
                                     (kan kombineres med --se, --test, --id)
  Valg:  --id OFFER-ID  (kun det ene offer)    --ja  (spoerg ikke)

Foer noget aendres, gemmes de gamle oplysninger i mappen ret_offers_backup (indeholder keys - ligger kun paa VPS'en, aldrig paa GitHub).
Kontoer der ikke ligner dem programmet selv har lagt op (ingen key at finde, eller et rigtigt login) bliver ikke roert.
Koerer du den igen, springes de konti over der allerede er rettet.
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

import requests

import offer as O
import opret_offer as C
import restock_config as R
from eldorado_client import EldoradoClient
from ligg_op_nye import all_offers, title_of
from ret_tekst import FIXES, fix_all

HERE = Path(__file__).resolve().parent
BACKUP_DIR = HERE / "ret_offers_backup"
FILLERS = {"", O.FILL, "."}            # what the other fields (and the old Login) hold
PAUSE = 0.25                           # seconds between two changes (easy on Eldorado)
RETRY_WAIT = 60                        # seconds to wait when Eldorado says "too many" / is busy
sleep = time.sleep


def asc(text, n=70):
    return (text or "").replace("\n", " ")[:n].encode("ascii", "replace").decode("ascii")


def slots_path(offer_id, slot_id=None):
    p = f"/api/flexibleOffersUser/me/offers/{offer_id}/secretDetails"
    return p + (f"/{slot_id}" if slot_id else "")


def get_slots(client, offer_id):
    data = client.request("GET", slots_path(offer_id))
    return data if isinstance(data, list) else []


def extract_key(info):
    """The key from an OLD Additional info text: the first non-empty line under the 'Your Key' heading. None when unsure."""
    lines = (info or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for i, line in enumerate(lines):
        if "your key" in line.lower() and len(line.strip()) <= 40:
            for nxt in lines[i + 1:i + 6]:
                t = nxt.strip()
                if t:
                    return t if (len(t.split()) == 1 and 4 <= len(t) <= 120) else None
            return None
    return None


def plan_slot(slot, new_info):
    """-> (status, new_structured_details, key, why).  status: change | same | skip."""
    sd = slot.get("structuredDetails")
    if not isinstance(sd, dict) or not slot.get("id"):
        return "skip", None, None, "gammelt format uden felter"
    ad, em, mf = (sd.get(k) if isinstance(sd.get(k), dict) else {} for k in ("accountDetails", "emailDetails", "mfaDetails"))
    login = (ad.get("accountLogin") or "").strip()
    pw = (ad.get("accountPassword") or "").strip()
    old_info = sd.get("additionalInfo") or ""
    if login in FILLERS:
        key = extract_key(old_info)
        if not key:
            return "skip", None, None, "kunne ikke finde keyen i teksten"
    else:
        if pw not in FILLERS:
            return "skip", None, None, "ligner ikke en konto programmet har lagt op (rigtigt login/adgangskode)"
        key = login
    new = {"accountDetails": {"accountLogin": key, "accountPassword": pw or O.FILL},
           "emailDetails": {k: (em.get(k) or O.FILL) for k in ("emailProviderUrl", "emailLogin", "emailPassword")},
           "mfaDetails": {k: (mf.get(k) or O.FILL) for k in ("mfaLogin", "mfaPassword")},
           "additionalInfo": new_info}
    if login == key and O.tidy_info(old_info) == new_info:
        return "same", new, key, ""
    return "change", new, key, ""


def collect(client, only_id=None, say=print):
    """Reads every offer and its accounts. Returns (offers, jobs): offers = report lines, jobs = accounts to change. Changes nothing."""
    saved = {e["id"]: e for e in (R.load() or [])}
    offers, jobs = [], []
    for o, state in all_offers(client):
        oid, title = o.get("id"), title_of(o)
        if only_id and oid != only_id:
            continue
        rep = {"id": oid, "title": title, "state": state, "slots": 0, "change": 0, "same": 0, "skip": {}, "problem": ""}
        offers.append(rep)
        mode = (saved.get(oid) or {}).get("info") or "auto"
        kind, fname, problem = R.info_for(mode, title)
        if problem:
            rep["problem"] = {"nokind": "kan ikke se om det er 1 aar eller 2 aar ud fra titlen",
                              "nofile": f"teksten {fname} mangler eller er tom",
                              "toolong": f"teksten {fname} er for lang"}.get(problem, problem)
            continue
        text, fname = C.info_text(kind)
        new_info = O.final_info(text)
        rep["info_file"] = fname
        try:
            slots = get_slots(client, oid)
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else "?"
            rep["problem"] = ("API-noeglerne maa ikke se kontoernes oplysninger (403)" if code == 403
                              else f"kunne ikke laese kontoerne (fejl {code})")
            continue
        rep["slots"] = len(slots)
        for s in slots:
            status, new, key, why = plan_slot(s, new_info)
            if status == "change":
                rep["change"] += 1
                jobs.append({"offer": oid, "title": title, "slot": s["id"], "key": key, "old": s.get("structuredDetails"),
                             "new": new, "info_file": fname})
            elif status == "same":
                rep["same"] += 1
            else:
                rep["skip"][why] = rep["skip"].get(why, 0) + 1
    return offers, jobs


def changed_lines(old, new, most=3):
    """[(line before, line after)] for the lines that differ (the fixes only change words inside a line)."""
    a = (old or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    b = (new or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return [(x.strip(), y.strip()) for x, y in zip(a, b) if x != y][:most]


def plan_link(slot):
    """-> (status, new_structured_details, key, why).  Only the old link and the old step 3 in Additional info are replaced; every
    other field is sent back exactly as it was read (an empty field gets 'Scroll Down', because Eldorado wants all fields filled)."""
    sd = slot.get("structuredDetails")
    if not isinstance(sd, dict) or not slot.get("id"):
        return "skip", None, None, "gammelt format uden felter"
    old_info = sd.get("additionalInfo") or ""
    new_info, report = fix_all(old_info)
    states = [v[0] for v in report.values()]
    if "changed" not in states:
        if "already" in states:
            return "same", None, None, ""
        return "skip", None, None, "hverken det gamle link eller trin 3 i teksten"
    ad, em, mf = (sd.get(k) if isinstance(sd.get(k), dict) else {} for k in ("accountDetails", "emailDetails", "mfaDetails"))
    login = ad.get("accountLogin") or O.FILL
    new = {"accountDetails": {"accountLogin": login, "accountPassword": ad.get("accountPassword") or O.FILL},
           "emailDetails": {k: (em.get(k) or O.FILL) for k in ("emailProviderUrl", "emailLogin", "emailPassword")},
           "mfaDetails": {k: (mf.get(k) or O.FILL) for k in ("mfaLogin", "mfaPassword")},
           "additionalInfo": new_info}
    return "change", new, login, ""


def collect_link(client, only_id=None, say=print):
    """Reads every offer (all kinds, all states) and its accounts. Returns (offers, jobs) like collect(). Changes nothing."""
    offers, jobs = [], []
    for o, state in all_offers(client):
        oid, title = o.get("id"), title_of(o)
        if only_id and oid != only_id:
            continue
        rep = {"id": oid, "title": title, "state": state, "slots": 0, "change": 0, "same": 0, "skip": {}, "problem": "", "info_file": ""}
        offers.append(rep)
        try:
            slots = get_slots(client, oid)
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else "?"
            rep["problem"] = ("API-noeglerne maa ikke se kontoernes oplysninger (403)" if code == 403
                              else f"kunne ikke laese kontoerne (fejl {code})")
            continue
        rep["slots"] = len(slots)
        for s in slots:
            status, new, key, why = plan_link(s)
            if status == "change":
                rep["change"] += 1
                jobs.append({"offer": oid, "title": title, "slot": s["id"], "key": key, "old": s.get("structuredDetails"),
                             "new": new, "info_file": "", "link": True})
            elif status == "same":
                rep["same"] += 1
            else:
                rep["skip"][why] = rep["skip"].get(why, 0) + 1
    return offers, jobs


def print_plan(offers, jobs, say=print):
    link = bool(jobs) and all(j.get("link") for j in jobs)
    say("")
    empty = 0
    for r in offers:
        head = f"[{r['state']}] {asc(r['title'], 60)}"
        if not r["problem"] and not r["slots"]:
            empty += 1
            continue
        if r["problem"]:
            say(f"  {head}\n      springes over: {r['problem']}")
            continue
        extra = "".join(f", springes over {n}: {w}" for w, n in r["skip"].items())
        tail = f"   (tekst: {r['info_file']})" if r.get("info_file") else ""
        say(f"  {head}\n      {r['slots']} konti: {r['change']} skal rettes, {r['same']} er allerede rettet{extra}{tail}")
    if empty:
        say(f"  ({empty} offer(s) uden konti, de er sprunget over)")
    say(f"\nI ALT: {len(jobs)} konti skal rettes.")
    if jobs and link:
        j = jobs[0]
        say("\nEt eksempel (foerste konto) - kun disse linjer i teksten aendres:")
        for before, after in changed_lines(j["old"].get("additionalInfo"), j["new"]["additionalInfo"]):
            say(f"   Foer : {asc(before, 100)!r}")
            say(f"   Efter: {asc(after, 100)!r}")
        say("   Login, key og adgangskode bliver som de er.")
    elif jobs:
        j = jobs[0]
        say("\nEt eksempel (foerste konto):")
        say(f"   Login  foer: {asc((j['old'].get('accountDetails') or {}).get('accountLogin'))!r}   efter: {j['key']!r}")
        say(f"   Tekst  foer: {asc((j['old'].get('additionalInfo') or ''))!r}")
        say(f"   Tekst efter: {asc(j['new']['additionalInfo'])!r}")


def save_backup(jobs):
    BACKUP_DIR.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    n = 1
    path = BACKUP_DIR / f"ret_offers-{stamp}-{n:02d}.json"      # the counter keeps two backups in one second in the right order
    while path.exists():
        n += 1
        path = BACKUP_DIR / f"ret_offers-{stamp}-{n:02d}.json"
    data = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": "link" if jobs and all(j.get("link") for j in jobs) else "ret", "slots": [
        {"offer": j["offer"], "title": j["title"], "slot": j["slot"], "details": j["old"]} for j in jobs]}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return path


def put_slot(client, offer_id, slot_id, details, say=print):
    """PUT one account. Returns ('ok', response) | ('gone', None) | ('fail', text) | ('stop', text)."""
    for attempt in range(4):
        try:
            return "ok", client.request("PUT", slots_path(offer_id, slot_id), json={"structuredDetails": details})
        except requests.HTTPError as e:
            r = e.response
            code = r.status_code if r is not None else None
            body = (r.text[:300] if r is not None else str(e))
            if code == 404:
                return "gone", None
            if code == 403:
                return "stop", "403: dine API-noegler maa ikke aendre kontoernes oplysninger (SecretDetails)"
            if code in (429, 500, 502, 503, 504) and attempt < 3:
                say(f"   Eldorado svarede {code}, venter {RETRY_WAIT * (attempt + 1)} sekunder og proever igen ...")
                sleep(RETRY_WAIT * (attempt + 1))
                continue
            return "fail", f"{code}: {body}"
        except requests.RequestException as e:
            if attempt < 3:
                say(f"   Forbindelsesfejl ({type(e).__name__}), venter {RETRY_WAIT} sekunder og proever igen ...")
                sleep(RETRY_WAIT)
                continue
            return "fail", f"forbindelsen fejlede: {type(e).__name__}"
    return "fail", "gav op efter 4 forsoeg"


def apply(client, jobs, say=print):
    """Changes the accounts one by one. Returns counts and the list of problems."""
    res = {"ok": 0, "gone": 0, "fail": 0, "stopped": "", "bad": []}
    bad_in_a_row = 0
    for n, j in enumerate(jobs, 1):
        status, out = put_slot(client, j["offer"], j["slot"], j["new"], say)
        if status == "ok":
            r = out if isinstance(out, dict) else {}
            got = ((r.get("accountDetails") or {}).get("accountLogin")) if r else None
            if r and got is not None and got != j["key"]:
                res["stopped"] = (f"Eldorado svarede med et andet Login end forventet for konto {j['slot']} - jeg stopper. "
                                  f"Koer  py ret_offers.py --gendan  for at saette alt tilbage.")
                return res
            res["ok"] += 1
            bad_in_a_row = 0
        elif status == "gone":
            res["gone"] += 1
        elif status == "stop":
            res["stopped"] = out
            return res
        else:
            res["fail"] += 1
            res["bad"].append(f"{asc(j['title'], 40)} / {j['slot']}: {out}")
            bad_in_a_row += 1
            say(f"   FEJL paa konto {j['slot']}: {out}")
            if bad_in_a_row >= 3:
                res["stopped"] = "3 fejl i traek - jeg stopper, saa der ikke sker mere. Det der er rettet, er rettet; resten er uroert."
                return res
        if n % 25 == 0 or n == len(jobs):
            say(f"   {n} af {len(jobs)} behandlet ...")
        sleep(PAUSE)
    return res


def verify(client, jobs, say=print):
    """Reads the accounts back and counts how many now have the key in Login and the new text (link mode: the new link)."""
    want = {}
    for j in jobs:
        want.setdefault(j["offer"], {})[j["slot"]] = j
    good = total = 0
    for oid, m in want.items():
        try:
            now = {s.get("id"): s for s in get_slots(client, oid)}
        except requests.RequestException:
            continue
        for sid, j in m.items():
            s = now.get(sid)
            if s is None:
                continue
            total += 1
            sd = s.get("structuredDetails") or {}
            login = (sd.get("accountDetails") or {}).get("accountLogin")
            info = sd.get("additionalInfo") or ""
            if j.get("link"):
                if login == j["key"] and not any(old_re.search(info) for _n, old_re, _t, _l in FIXES) \
                        and O.tidy_info(info) == O.tidy_info(j["new"]["additionalInfo"]):
                    good += 1
            elif login == j["key"] and O.tidy_info(info) == j["new"]["additionalInfo"]:
                good += 1
    return good, total


def newest_backup():
    files = sorted(BACKUP_DIR.glob("ret_offers-*.json")) if BACKUP_DIR.is_dir() else []
    return files[-1] if files else None


def complete(details):
    """The old details with every field present (a missing/empty one gets 'Scroll Down'), as the PUT wants them."""
    d = details if isinstance(details, dict) else {}
    out = {}
    for grp, names in (("accountDetails", ("accountLogin", "accountPassword")),
                       ("emailDetails", ("emailProviderUrl", "emailLogin", "emailPassword")),
                       ("mfaDetails", ("mfaLogin", "mfaPassword"))):
        g = d.get(grp) if isinstance(d.get(grp), dict) else {}
        out[grp] = {n: (g.get(n) or O.FILL) for n in names}
    out["additionalInfo"] = d.get("additionalInfo") or ""
    return out


def restore(client, path, ask=True, say=print):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        items = data["slots"]
    except (OSError, ValueError, KeyError, TypeError):
        say(f"Kan ikke laese sikkerhedskopien {path}.")
        return 1
    kind = "kun link og trin 3" if data.get("mode") == "link" else "key i Login + tekst"
    say(f"Sikkerhedskopi: {path}  ({data.get('time', '?')}, {len(items)} konti, {kind})")
    if ask:
        try:
            ans = input("Skriv GENDAN og tryk Enter for at saette dem tilbage: ").strip()
        except EOFError:
            ans = ""
        if ans != "GENDAN":
            say("Afbrudt - intet er aendret.")
            return 1
    ok = gone = fail = 0
    for n, it in enumerate(items, 1):
        status, out = put_slot(client, it["offer"], it["slot"], complete(it["details"]), say)
        if status == "ok":
            ok += 1
        elif status == "gone":
            gone += 1
        elif status == "stop":
            say(out)
            return 1
        else:
            fail += 1
            say(f"   FEJL paa konto {it['slot']}: {out}")
        if n % 25 == 0:
            say(f"   {n} af {len(items)} ...")
        sleep(PAUSE)
    say(f"\nGendannet: {ok} konti" + (f", {gone} findes ikke laengere (solgt)" if gone else "") + (f", {fail} fejlede" if fail else "") + ".")
    return 0 if not fail else 1


def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description="Ret de konti der allerede ligger oppe (key i Login + ny Additional info).")
    ap.add_argument("--se", action="store_true", help="vis kun hvad der ville blive rettet")
    ap.add_argument("--test", action="store_true", help="ret kun den foerste konto")
    ap.add_argument("--link", action="store_true", help="skift kun det gamle link og trin 3 til den nye tekst paa alle konti")
    ap.add_argument("--gendan", nargs="?", const="", default=None, metavar="FIL", help="saet tilbage fra en sikkerhedskopi")
    ap.add_argument("--id", default="", help="kun dette offer")
    ap.add_argument("--ja", action="store_true", help="spoerg ikke")
    a = ap.parse_args(argv)
    client = client or EldoradoClient()

    if a.gendan is not None:
        path = a.gendan or newest_backup()
        if not path:
            print("Der er ingen sikkerhedskopier i mappen ret_offers_backup.")
            return 1
        return restore(client, path, ask=not a.ja)

    print("Laeser dine offers og deres konti fra Eldorado (der aendres intet endnu) ...")
    try:
        offers, jobs = (collect_link if a.link else collect)(client, a.id.strip() or None)
    except requests.RequestException as e:
        print(f"Kunne ikke laese fra Eldorado: {type(e).__name__}. Intet er aendret.")
        return 1
    print_plan(offers, jobs)
    if a.se:
        print("\nKUN SE - der er ikke aendret noget.")
        return 0
    if not jobs:
        print("\nIntet at rette.")
        return 0
    if a.test:
        jobs = jobs[:1]
        print("\nTEST: jeg retter kun den foerste konto.")
    if not a.ja:
        try:
            ans = input(f"\nSkriv RET og tryk Enter for at rette {len(jobs)} konto(er) (alt andet afbryder): ").strip()
        except EOFError:
            ans = ""
        if ans != "RET":
            print("Afbrudt - intet er aendret.")
            return 1
    bpath = save_backup(jobs)
    print(f"\nSikkerhedskopi gemt: {bpath}")
    res = apply(client, jobs)
    good, total = verify(client, [j for j in jobs])
    print(f"\nRettet: {res['ok']} konti" + (f", {res['gone']} fandtes ikke laengere (solgt undervejs)" if res["gone"] else "")
          + (f", {res['fail']} fejlede" if res["fail"] else "") + ".")
    print(f"Kontrolleret ved at laese dem tilbage fra Eldorado: {good} af {total} har nu " +
          ("den nye tekst (og samme Login som foer)." if a.link else "keyen i Login og den nye tekst."))
    for line in res["bad"][:10]:
        print("   FEJL: " + line)
    if res["stopped"]:
        print("\nSTOPPET: " + res["stopped"])
        return 1
    print(f"\nVil du fortryde, saa koer  py ret_offers.py --gendan   (bruger {bpath.name}).")
    return 0 if not res["fail"] else 1


if __name__ == "__main__":
    sys.exit(main())
