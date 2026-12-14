"""Henter Eldorados egen liste over alle API-kald (swagger) og sammenligner med de kald programmerne bruger.
Den LAESER kun - den aendrer ingenting paa Eldorado. Der staar ingen noegler i resultatet.

  py tjek_endpoints.py     -> skriver resultatet her + i filen eldorado_endepunkter.txt (kan sendes til mig)

Den viser:
  1. kald programmerne bruger, som Eldorado har markeret som FORAELDEDE (deprecated)
  2. kald programmerne bruger, som IKKE findes i listen laengere (fjernet/omdoebt)
  3. alle kald om ordrer, notifikationer og begraensninger paa kontoen (nye og gamle) med deres parametre
  4. kald der findes hos Eldorado men som programmerne ikke bruger (nye?)
"""
import json
import re
import sys
from pathlib import Path

import requests

from eldorado_client import EldoradoClient

HERE = Path(__file__).resolve().parent
REPORT = HERE / "eldorado_endepunkter.txt"
RAW = HERE / "eldorado_swagger.json"
BASE = "https://www.eldorado.gg"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
      "Accept": "application/json,text/html,*/*", "Accept-Language": "en-US,en;q=0.9", "Referer": BASE + "/swagger/seller/index.html"}
CANDIDATES = ["/swagger/seller/v1/swagger.json", "/swagger/v1/swagger.json", "/swagger/seller/swagger.json",
              "/swagger/swagger.json", "/swagger/seller/v1.0/swagger.json", "/swagger/Seller/v1/swagger.json"]
INTEREST = ("order", "notification", "restriction", "online", "offline", "status", "me/seller", "account")
ELDORADO_PREFIXES = ("/api/v1/", "/api/flexible", "/api/predefined", "/api/authentication")
get = requests.get


def find_spec(headers_fn, say):
    """-> (spec dict or None). Tries the swagger page, then the usual file names, with and without the login token."""
    paths = list(CANDIDATES)
    try:
        r = get(BASE + "/swagger/seller/index.html", headers=UA, timeout=20)
        say(f"swagger-siden -> {r.status_code}")
        for m in re.findall(r"""["'](/?[\w./-]*swagger[\w./-]*\.json)["']""", r.text or ""):
            m = m if m.startswith("/") else "/swagger/seller/" + m
            if m not in paths:
                paths.insert(0, m)
    except requests.RequestException as e:
        say(f"swagger-siden -> {type(e).__name__}")
    for path in paths:
        for hdr in ({**UA, **(headers_fn() or {})}, UA):
            try:
                r = get(BASE + path, headers=hdr, timeout=20)
                if r.status_code == 200 and (r.text or "").lstrip().startswith("{"):
                    spec = r.json()
                    if isinstance(spec, dict) and spec.get("paths"):
                        say(f"fandt listen: {path}")
                        return spec
                say(f"{path} -> {r.status_code}")
            except (requests.RequestException, ValueError) as e:
                say(f"{path} -> {type(e).__name__}")
    return None


def norm(path):
    """/api/flexibleOffers/{id}/private and /api/flexibleOffers/{offer_id}/private are the same call."""
    return re.sub(r"\{[^}]*\}", "{}", path.split("?")[0]).rstrip("/")


def used_endpoints(folder=HERE):
    """Every '/api/...' address written in the program files -> {normalised path: [file names]}."""
    out = {}
    for f in sorted(Path(folder).glob("*.py")):
        if f.name in ("tjek_endpoints.py", "diagnose_offer.py"):
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        own_routes = f.name.startswith("dashboard")      # the dashboard's own pages (/api/keys, /api/orders ...) are not Eldorado's
        for m in re.findall(r"""["'](/api/[A-Za-z0-9_./{}-]*)""", text):
            if own_routes and not m.startswith(ELDORADO_PREFIXES):
                continue
            p = norm(m)
            if len(p) > 5 and f.name not in out.setdefault(p, []):
                out[p].append(f.name)
    return out


def ops_of(spec):
    """[(method, normalised path, raw path, operation dict)]"""
    rows = []
    for raw, methods in (spec.get("paths") or {}).items():
        if not isinstance(methods, dict):
            continue
        for m, op in methods.items():
            if m.lower() in ("get", "post", "put", "patch", "delete") and isinstance(op, dict):
                rows.append((m.upper(), norm(raw), raw, op))
    return rows


def params_text(spec, op):
    out = []
    for p in op.get("parameters") or []:
        if "$ref" in p:
            node = spec
            for part in p["$ref"].lstrip("#/").split("/"):
                node = (node or {}).get(part) if isinstance(node, dict) else None
            p = node or {}
        sch = p.get("schema") or {}
        enum = sch.get("enum") or (sch.get("items") or {}).get("enum")
        out.append(f"{p.get('name', '?')}" + (f"={'|'.join(map(str, enum))}" if enum else "") + ("*" if p.get("required") else ""))
    return ", ".join(out)


def analyse(spec, used):
    """-> dict with the four lists."""
    rows = ops_of(spec)
    spec_paths = {n for _, n, _, _ in rows}
    deprecated = sorted({(m, raw) for m, n, raw, op in rows if op.get("deprecated") and n in used})
    gone = sorted(p for p in used if p not in spec_paths)
    interesting = [r for r in rows if any(k in r[2].lower() for k in INTEREST)]
    unused = sorted({(m, raw) for m, n, raw, op in rows if n not in used and not op.get("deprecated")})
    return {"deprecated": deprecated, "gone": gone, "interesting": interesting, "unused": unused, "total": len(rows)}


def main(argv=None, client=None, say=print):
    lines = []
    def out(x=""):
        lines.append(str(x)); say(x)
    out("Henter Eldorados liste over API-kald (laeser kun, aendrer ingenting) ...")
    try:
        client = client or EldoradoClient()
        hdr = client._headers
    except KeyError:
        client, hdr = None, (lambda: {})
    try:
        spec = find_spec(hdr, out)
    except Exception as e:      # a login problem must not stop the public attempt
        out(f"(login fejlede: {type(e).__name__}) proever uden")
        spec = find_spec(lambda: {}, out)
    if not spec:
        out("")
        out("RESULTAT: Jeg kunne ikke hente Eldorados liste (siden er maaske beskyttet mod programmer).")
        out("Aabn https://www.eldorado.gg/swagger/seller/index.html i din browser, tryk paa linket til swagger.json oeverst og gem filen som")
        out("eldorado_swagger.json i denne mappe - saa laeser jeg den derfra. (Du kan ogsaa sende mig det der staar om Orders og Notifications.)")
        return 1
    try:
        RAW.write_text(json.dumps(spec), encoding="utf-8")
    except OSError:
        pass
    used = used_endpoints()
    res = analyse(spec, used)
    out(f"Eldorado har {res['total']} kald. Programmerne bruger {len(used)} forskellige.")
    out("")
    out("1) Kald vi bruger, som Eldorado har markeret FORAELDET:")
    for m, raw in res["deprecated"] or []:
        out(f"   {m} {raw}   (bruges i {', '.join(used[norm(raw)])})")
    if not res["deprecated"]:
        out("   ingen")
    out("")
    out("2) Kald vi bruger, som IKKE findes i listen (fjernet eller omdoebt):")
    for p in res["gone"]:
        out(f"   {p}   (bruges i {', '.join(used[p])})")
    if not res["gone"]:
        out("   ingen")
    out("")
    out("3) Kald om ordrer, notifikationer, konto og begraensninger (* = skal vaere med):")
    for m, n, raw, op in sorted(res["interesting"], key=lambda r: (r[2], r[0])):
        tag = ("  [FORAELDET]" if op.get("deprecated") else "") + ("" if n in used else "  [bruges ikke]")
        out(f"   {m} {raw}{tag}")
        pt = params_text(spec, op)
        if op.get("summary"):
            out(f"        {str(op['summary'])[:110]}")
        if pt:
            out(f"        parametre: {pt}")
    if not res["interesting"]:
        out("   ingen")
    out("")
    out(f"4) Andre kald Eldorado har, som vi ikke bruger ({len(res['unused'])}):")
    for m, raw in res["unused"][:60]:
        out(f"   {m} {raw}")
    if len(res["unused"]) > 60:
        out(f"   ... og {len(res['unused']) - 60} mere (se eldorado_swagger.json)")
    out("")
    out("=" * 60)
    out("RESULTAT: " + (f"{len(res['deprecated'])} foraeldede og {len(res['gone'])} fjernede kald bruges stadig - send mig de her linjer."
                        if res["deprecated"] or res["gone"] else "Ingen af vores kald er foraeldede eller fjernet. Send mig alligevel punkt 3 og 4."))
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        say(f"\n(Resultatet er ogsaa gemt i {REPORT.name})")
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
