"""Retter Additional info-teksterne paa VPS'en (additional_info.txt, info_1ar.txt, info_2ar.txt - kun dem der findes i mappen):

  1. Linjen med den gamle anmeldelses-lovning ("good review") bliver til:
         If you are satisfied, please mark your order as received and leave a review
  2. Det gamle link  https://elitekeys.site/s/nexoshop  bliver til  https://epixkeys.site/s/redeem
  3. Trin 3 i tutorialen: "Create an Account using your email and ..." bliver til
         "Create an Account using a username (not an email) and a password of your choice"

  py ret_tekst.py        -> retter filerne (gemmer foerst en kopi af hver i mappen tekst_backup)
  py ret_tekst.py --se   -> viser kun hvad der ville blive rettet (aendrer ingenting)

Kun den ENE linje der indeholder "good review" roeres, uanset hvor i teksten den staar. Link og trin 3 skiftes overalt hvor de staar.
Findes de ikke, eller er de allerede rettet, sker der ingenting. Resten af teksten, linjeskift og tegnsaet bliver som de er.
Nye keys faar den nye tekst. Konti der ALLEREDE ligger oppe paa Eldorado rettes med  ret_offers.bat  (review-linjen)
og  ret_link.bat  (link og trin 3).
"""
import re
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = ("additional_info.txt", "info_1ar.txt", "info_2ar.txt")
NEW = "If you are satisfied, please mark your order as received and leave a review"
OLD_WORD = "good review"
OLD_LINK_RE = re.compile(r"(?:https?://)?(?:www\.)?elitekeys\.site/s/nexoshop/?(?![A-Za-z0-9_-])", re.I)
NEW_LINK = "https://epixkeys.site/s/redeem"
STEP_OLD_RE = re.compile(r"create an account using your e-?mail(?: address)? and a password of your choice", re.I)
NEW_STEP = "Create an Account using a username (not an email) and a password of your choice"
BACKUP_DIR = "tekst_backup"

# the small word-for-word fixes that are safe to do anywhere in a text: (name, old pattern, new text, label)
FIXES = (
    ("link", OLD_LINK_RE, NEW_LINK, "linket"),
    ("step", STEP_OLD_RE, NEW_STEP, "trin 3 (username i stedet for email)"),
)


def fix_text(text):
    """(new_text, status, old_line). status: changed | already | missing. Only the FIRST line with 'good review' is changed."""
    lines = text.split("\n")
    if any(l.rstrip("\r").strip() == NEW for l in lines):
        return text, "already", NEW
    for i, line in enumerate(lines):
        core = line.rstrip("\r")
        if OLD_WORD in core.lower() and len(core) <= 300:
            lines[i] = NEW + line[len(core):]
            return "\n".join(lines), "changed", core.strip()
    return text, "missing", ""


def fix_all(text):
    """(new_text, report). report = {name: (status, count)} for 'link' and 'step'. status: changed | already | missing.
    Every copy of an old wording is replaced; the rest of the text is left exactly as it is."""
    report = {}
    for name, old_re, new, _label in FIXES:
        text, n = old_re.subn(lambda _m, new=new: new, text)
        report[name] = ("changed", n) if n else (("already" if new in text else "missing"), 0)
    return text, report


def fix_link(text):
    """(new_text, status, count) for the link only."""
    new, n = OLD_LINK_RE.subn(NEW_LINK, text)
    if n:
        return new, "changed", n
    return text, ("already" if NEW_LINK in text else "missing"), 0


def leftovers(text):
    """Warnings for old wordings that are still there in a form the fixes do not recognise."""
    out = []
    if "elitekeys" in text.lower():
        out.append("ordet 'elitekeys' staar stadig et sted i filen (ikke det link jeg kender) - kig selv efter")
    for line in text.replace("\r", "").split("\n"):
        low = line.lower()
        if "create an account" in low and "email" in low and "not an email" not in low:
            out.append(f"en linje om at oprette en konto naevner stadig email: '{line.strip()[:70]}' - kig selv efter")
            break
    return out


def main(argv):
    only_look = "--se" in argv
    stamp = time.strftime("%Y%m%d-%H%M%S")
    found = [n for n in FILES if (HERE / n).is_file()]
    if not found:
        print("Fandt ingen af filerne: " + ", ".join(FILES))
        print("Koer den fra den mappe, hvor Nexo-filerne ligger.")
        return 1
    changed = 0
    for name in found:
        path = HERE / name
        raw = path.read_bytes()
        bom = raw.startswith(b"\xef\xbb\xbf")
        try:
            text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
        except UnicodeDecodeError:
            print(f"{name}: kan ikke laeses som UTF-8 - roert ikke.")
            continue
        new, status, first = fix_text(text)
        new, report = fix_all(new)
        print(f"{name}:")
        if status == "changed":
            print(f"   review-linjen '{first[:70]}' bliver til '{NEW}'")
        elif status == "already":
            print("   review-linjen er allerede rettet.")
        else:
            print("   ingen linje med 'good review' - review-linjen er ikke roert.")
        for fname, _old_re, newtext, label in FIXES:
            st, n = report[fname]
            if st == "changed":
                print(f"   {label} skiftes til '{newtext}'" + (f"  ({n} steder)" if n > 1 else ""))
            elif st == "already":
                print(f"   {label}: allerede rettet.")
            else:
                print(f"   {label}: jeg fandt ikke den gamle tekst i filen - ikke roert.")
        for warn in leftovers(new):
            print("   OBS: " + warn)
        if "changed" in [status] + [v[0] for v in report.values()] and not only_look:
            bdir = HERE / BACKUP_DIR
            bdir.mkdir(exist_ok=True)
            shutil.copy2(path, bdir / f"{path.stem}-{stamp}{path.suffix}")
            out = new.encode("utf-8")
            path.write_bytes((b"\xef\xbb\xbf" + out) if bom else out)
            changed += 1
    if only_look:
        print("\nKUN SE - der er ikke aendret noget.")
    elif changed:
        print(f"\nRettet i {changed} fil(er). En kopi af hver ligger i mappen {BACKUP_DIR}.")
        print("Auto restock bruger den nye tekst fra naeste runde. Koerer du offer.py selv i et vindue, saa luk og start det igen.")
        print("Konti der allerede ligger oppe rettes med ret_offers.bat (review-linjen) og ret_link.bat (link og trin 3).")
    else:
        print("\nIntet at rette.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
