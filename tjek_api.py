"""Tjekker alle de kald til Eldorado som dashboardet og programmerne bruger, og skriver HVILKET kald der fejler, med fejlkoden og
hvad den betyder. Den LAESER kun - den aendrer ingenting paa Eldorado. Der staar ingen noegler i resultatet.

  py tjek_api.py            -> tjekker alt og skriver resultatet her + i filen tjek_api_rapport.txt (kan sendes til mig)

Det den tjekker:
  1. Login med dine API-noegler (.env)
  2. Orders (Paid, Delivered, Received, Completed, Canceled)  - dashboardets "orders" og "reviews"
  3. Reviews: om Eldorado sender det nye felt reviewRating (og om det gamle feedbackRating mangler)
  4. Lager (accounts og items)                                  - dashboardets "stock"
  5. Hvert offer der staar i Auto restock                       - findes det stadig paa Eldorado?
"""
import json
import sys
import time
from pathlib import Path

import requests

import review_alerts as RA
from apierror import api_error_text
from eldorado_client import EldoradoClient

HERE = Path(__file__).resolve().parent
REPORT = HERE / "tjek_api_rapport.txt"
ORDER_STATES = ("Paid", "Delivered", "Received", "Completed", "Canceled")
EXTRA_STATES = ("Disputed", "PendingReview")     # the alert programs do not look at these - shown so a "missing" order can be found
PAUSE = 0.4
sleep = time.sleep


def explain(code, path="", body=""):
    """What an answer from Eldorado means, in plain Danish (ASCII)."""
    if code is None:
        return "Ingen forbindelse til Eldorado (internet, eller Eldorado er nede). Proev igen om lidt."
    if code == 401:
        return "Eldorado godtager ikke API-noeglerne (forkerte eller udloebet). Lav nye paa Eldorado og skriv dem i .env."
    if code == 403:
        return "Noeglerne maa ikke det her (mangler en tilladelse paa API-noeglen paa Eldorado)."
    if code == 404:
        if "<offer-id>" in path:
            return "Eldorado kender ikke det offer/den ressource (slettet, solgt eller flyttet)."
        return "Eldorado kender ikke den adresse - Eldorado har sandsynligvis flyttet eller fjernet den. Send mig den linje, saa retter jeg adressen."
    if code == 429:
        return "For mange kald paa kort tid - vent et par minutter og proev igen."
    if isinstance(code, int) and code >= 500:
        return "Eldorado er nede eller optaget lige nu - det er ikke din fejl. Proev igen om lidt."
    return f"Uventet svar ({code})."


def probe(client, method, path, params=None):
    """-> (code, data, body_text). code is 200 when it worked, the HTTP code on an error, None when there was no answer."""
    try:
        return 200, client.request(method, path, params=params), ""
    except requests.HTTPError as e:
        r = e.response
        code = r.status_code if r is not None else None
        body = ((r.text or "")[:160].replace("\n", " ") if r is not None else "")
        return code, None, body
    except requests.RequestException as e:
        return None, None, type(e).__name__


class Report:
    def __init__(self, say=print):
        self.lines, self.bad, self.say = [], [], say

    def out(self, text=""):
        self.lines.append(text)
        self.say(text)

    def ok(self, name, detail=""):
        self.out(f"  [OK]   {name}" + (f": {detail}" if detail else ""))

    def fail(self, name, code, path, body):
        self.out(f"  [FEJL] {name}: " + (f"fejl {code}" if code else "ingen forbindelse") + f"  ({path})")
        if body:
            self.out(f"         Eldorado skrev: {body}")
        self.out(f"         Betyder: {explain(code, path, body)}")
        self.bad.append((name, code, path))


def check_login(client, rep):
    try:
        client._refresh_token()
        rep.ok("Login med API-noegler")
        return True
    except requests.HTTPError as e:
        r = e.response
        rep.fail("Login med API-noegler", r.status_code if r is not None else None, "POST /api/authentication/seller/token",
                 (r.text or "")[:160].replace("\n", " ") if r is not None else "")
    except KeyError:
        rep.out("  [FEJL] Login med API-noegler: ELDORADO_CLIENT_ID / ELDORADO_CLIENT_SECRET mangler i .env")
        rep.bad.append(("Login", None, ".env"))
    except requests.RequestException as e:
        rep.fail("Login med API-noegler", None, "POST /api/authentication/seller/token", type(e).__name__)
    return False


def check_orders(client, rep):
    """Reads the newest 50 orders per state. Returns the orders that carry a review (for the review check)."""
    reviewed, recent = {}, []
    for state in ORDER_STATES + EXTRA_STATES:
        path = "/api/v1/orders/me/seller/orders"
        code, data, body = probe(client, "GET", path, {"displayFilter": "DisplaySellingOrders", "orderState": state,
                                                       "isAscendingDateOrder": "false", "pageSize": 50})
        name = f"Orders ({state})"
        if code != 200:
            if state in EXTRA_STATES:           # extra look only: a refusal here is not an error in the shop
                rep.out(f"  [--]   {name}: kunne ikke laeses ({code if code else 'ingen forbindelse'}) - det er ikke et problem for butikken")
            else:
                rep.fail(name, code, f"GET {path}?orderState={state}", body)
        else:
            res = (data or {}).get("results") or []
            withrev = [o for o in res if o.get("id") and o.get("review")]
            rep.ok(name, f"{len(res)} ordrer, {len(withrev)} med review")
            for o in withrev:
                reviewed[o["id"]] = o
            recent += [(state, o) for o in res if o.get("id")]
        sleep(PAUSE)
    try:
        show_recent(rep, recent)
    except Exception as e:                      # never let the extra listing break the check
        rep.out(f"  [--]   Nyeste ordrer kunne ikke vises ({type(e).__name__})")
    return list(reviewed.values())


def _known_ids(name):
    try:
        d = json.loads((HERE / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return set(d) if isinstance(d, dict) else None


def show_recent(rep, recent, n=8):
    """The newest orders over ALL states, and whether the alert bot (ledger.json) and the dashboard (orders_db.json) know them."""
    import order_alerts as OA
    if not recent:
        return
    rows = sorted(recent, key=lambda so: OA.order_time(so[1]), reverse=True)[:n]
    bot, dash = _known_ids("ledger.json"), _known_ids("orders_db.json")
    yn = lambda ids, oid: "?" if ids is None else ("ja" if oid in ids else "NEJ")
    rep.out("")
    rep.out(f"  Nyeste {len(rows)} ordrer (alle states) - og om varsler-programmet og dashboardet kender dem:")
    unseen = []
    for state, o in rows:
        t = OA.order_time(o)
        t = t.astimezone(OA.TZ) if OA.TZ else t.astimezone()
        price = o.get("totalPrice") or {}
        b, d = yn(bot, o["id"]), yn(dash, o["id"])
        rep.out(f"     {t:%d/%m %H:%M}  {state:<13} {str(o['id'])[:8]}  {price.get('amount', '?')} {price.get('currency', '')}".rstrip()
                + f"   varsler: {b}   dashboard: {d}")
        if state in EXTRA_STATES:
            unseen.append(state)
        elif "NEJ" in (b, d) and state != "Canceled":
            unseen.append(state)
    if any(s in EXTRA_STATES for s in unseen):
        rep.out(f"  -> En ordre staar i {'/'.join(sorted({s for s in unseen if s in EXTRA_STATES}))}. Det state tjekker varsler-programmet ikke - "
                "derfor kommer der ingen besked foer den skifter til Paid/Delivered.")
    elif unseen:
        rep.out("  -> En nyere ordre er IKKE kendt af varsler-programmet/dashboardet. Er de to programmer startet og ikke frosset (klik i vinduet staar de stille til du trykker Enter)?")


def check_reviews(rep, reviewed):
    if not reviewed:
        rep.out("  [--]   Reviews: ingen af de nyeste ordrer har et review, saa jeg kan ikke se felterne.")
        return
    new = sum(1 for o in reviewed if o["review"].get("reviewRating") is not None)
    old = sum(1 for o in reviewed if o["review"].get("feedbackRating") is not None)
    known = sum(1 for o in reviewed if RA.rating_of(o["review"]))
    keys = sorted({k for o in reviewed for k in o["review"]})
    rep.out(f"  [OK]   Reviews: {len(reviewed)} fundet. Med det nye felt reviewRating: {new}. Med det gamle feedbackRating: {old}. "
            f"Godt/daarligt kan laeses paa: {known}.")
    rep.out(f"         Felter i et review: {', '.join(keys)}")
    if old < new:
        rep.out("         Eldorado sender kun det NYE felt (reviewRating); det gamle (feedbackRating) mangler. Det var derfor webhooken "
                "ikke kunne se godt/daarligt. Programmet laeser nu det nye felt.")
    if known < len(reviewed):
        rep.out(f"  [FEJL] {len(reviewed) - known} review(s) har en vaerdi jeg ikke kender - send mig denne linje.")
        odd = [(o["review"].get("reviewRating"), o["review"].get("feedbackRating")) for o in reviewed if not RA.rating_of(o["review"])][:3]
        rep.out(f"         Vaerdier (reviewRating, feedbackRating): {odd}")
        rep.bad.append(("Reviews", None, "review-felter"))


def check_stock(client, rep):
    first_offer = None
    for name, path, extra in (("Lager: accounts", "/api/flexibleOffers/me/search", {"category": "Account"}),
                              ("Lager: items", "/api/v1/item-management/me/offers", {})):
        params = {"offerState": "Active", "pageIndex": 1, "pageSize": 50, **extra}
        code, data, body = probe(client, "GET", path, params)
        if code != 200:
            rep.fail(name, code, f"GET {path}", body)
        else:
            res = (data or {}).get("results") or []
            rep.ok(name, f"{len(res)} aktive offers paa side 1, {(data or {}).get('totalPages') or 1} side(r)")
            if first_offer is None and res and "flexible" in path:
                first_offer = res[0].get("id")
        sleep(PAUSE)
    return first_offer


def check_secret(client, rep, offer_id):
    if not offer_id:
        return
    path = f"/api/flexibleOffersUser/me/offers/{offer_id}/secretDetails"
    code, data, body = probe(client, "GET", path)
    if code != 200:
        rep.fail("Konti paa et offer (secretDetails)", code, "GET /api/flexibleOffersUser/me/offers/<offer-id>/secretDetails", body)
    else:
        rep.ok("Konti paa et offer (secretDetails)", f"{len(data) if isinstance(data, list) else '?'} konti laeses")


def check_restock(client, rep):
    try:
        import restock_config as R
        entries = R.load()
    except Exception:
        entries = None
    if not entries:
        rep.out("  [--]   Auto restock: ingen gemt liste (de to gamle programmer bruges).")
        return
    for e in entries:
        oid = e.get("id", "")
        title = (e.get("title") or "")[:50].encode("ascii", "replace").decode("ascii")
        code, data, body = probe(client, "GET", f"/api/flexibleOffers/{oid}/private")
        name = f"Auto restock-offer {oid[:8]} {title!r}"
        if code == 404:
            rep.out(f"  [FEJL] {name}: offeret findes IKKE laengere paa Eldorado (404).")
            rep.out("         Betyder: det er slettet eller solgt. Fjern det paa siden Auto restock, ellers staar dets program og faar 404 for evigt.")
            rep.bad.append((name, 404, f"GET /api/flexibleOffers/{oid[:8]}.../private"))
        elif code != 200:
            rep.fail(name, code, "GET /api/flexibleOffers/<offer-id>/private", body)
        else:
            rep.ok(name, "findes")
        sleep(PAUSE)


def main(argv=None, client=None, say=print):
    rep = Report(say)
    rep.out("Tjekker Eldorado (laeser kun, aendrer ingenting) ...")
    rep.out(time.strftime("Tidspunkt: %Y-%m-%d %H:%M:%S"))
    rep.out("")
    try:
        client = client or EldoradoClient()
    except KeyError:
        rep.out("  [FEJL] ELDORADO_CLIENT_ID / ELDORADO_CLIENT_SECRET mangler i .env")
        return 1
    if check_login(client, rep):
        rep.out("")
        reviewed = check_orders(client, rep)
        rep.out("")
        check_reviews(rep, reviewed)
        rep.out("")
        first = check_stock(client, rep)
        rep.out("")
        check_secret(client, rep, first)
        rep.out("")
        check_restock(client, rep)
    rep.out("")
    rep.out("=" * 60)
    if not rep.bad:
        rep.out("RESULTAT: Alle kald svarer fint paa Eldorados side. Er dashboardet stadig roedt, saa genstart det (opdater.bat) - den gamle fejl")
        rep.out("staar maaske kun tilbage fra foer.")
    else:
        rep.out(f"RESULTAT: {len(rep.bad)} kald fejler:")
        for name, code, path in rep.bad:
            rep.out(f"   - {name}: {code if code else 'ingen forbindelse'}  ({path})")
        rep.out("Send mig disse linjer (eller filen tjek_api_rapport.txt), saa retter jeg det.")
    try:
        REPORT.write_text("\n".join(rep.lines) + "\n", encoding="utf-8")
        rep.say(f"\n(Resultatet er ogsaa gemt i {REPORT.name})")
    except OSError:
        pass
    return 1 if rep.bad else 0


if __name__ == "__main__":
    sys.exit(main())
