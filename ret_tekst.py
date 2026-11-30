"""Retter Additional info-teksterne paa VPS'en (additional_info.txt, info_1ar.txt, info_2ar.txt - kun dem der findes i mappen):

  1. Linjen med den gamle anmeldelses-lovning ("good review") bliver til:
         If you are satisfied, please mark your order as received and leave a review
  2. Det gamle link  https://elitekeys.site/s/nexoshop  bliver til  https://epixkeys.site/s/redeem

  py ret_tekst.py        -> retter filerne (gemmer foerst en kopi af hver i mappen tekst_backup)
  py ret_tekst.py --se   -> viser kun hvad der ville blive rettet (aendrer ingenting)

Kun den ENE linje der indeholder "good review" roeres, uanset hvor i teksten den staar. Linket skiftes overalt hvor det staar.
Findes de ikke, eller er de allerede rettet, sker der ingenting. Resten af teksten, linjeskift og tegnsaet bliver som de er.
Nye keys faar den nye tekst. Konti der ALLEREDE ligger oppe paa Eldorado rettes med  ret_offers.bat  (review-linjen)
og  ret_link.bat  (linket).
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
BACKUP_DIR = "tekst_backup"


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


def fix_link(text):
    """(new_text, status, count). status: changed | already | missing. Every copy of the old link is replaced."""
    new, n = OLD_LINK_RE.subn(NEW_LINK, text)
    if n:
        return new, "changed", n
    return text, ("already" if NEW_LINK in text else "missing"), 0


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
        new, lstatus, count = fix_link(new)
        print(f"{name}:")
        if status == "changed":
            print(f"   review-linjen '{first[:70]}' bliver til '{NEW}'")
        elif status == "already":
            print("   review-linjen er allerede rettet.")
        else:
            print("   ingen linje med 'good review' - review-linjen er ikke roert.")
        if lstatus == "changed":
            print(f"   linket skiftes til {NEW_LINK}" + (f"  ({count} steder)" if count > 1 else ""))
        elif lstatus == "already":
            print("   linket er allerede det nye.")
        else:
            print("   jeg fandt ikke det gamle link i filen - linket er ikke roert.")
        if "elitekeys" in new.lower():
            print("   OBS: ordet 'elitekeys' staar stadig et sted i filen (ikke det link jeg kender) - kig selv efter.")
        if "changed" in (status, lstatus) and not only_look:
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
        print("Konti der allerede ligger oppe rettes med ret_offers.bat (review-linjen) og ret_link.bat (linket).")
    else:
        print("\nIntet at rette.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
