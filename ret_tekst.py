"""Retter FOERSTE linje i Additional info-teksterne paa VPS'en (additional_info.txt, info_1ar.txt, info_2ar.txt - kun dem
der findes i mappen), saa den gamle lovning om en bedre garanti for en anmeldelse bliver til:

    If you are satisfied, please mark your order as received and leave a review

  py ret_tekst.py        -> retter filerne (gemmer foerst en kopi af hver i mappen tekst_backup)
  py ret_tekst.py --se   -> viser kun hvad der ville blive rettet (aendrer ingenting)

Kun foerste linje roeres, og kun hvis den indeholder "good review". Er den allerede rettet, eller er foerste linje noget andet,
sker der ingenting med den fil. Resten af teksten, linjeskift og tegnsaet bliver som de er.
Nye keys faar den nye tekst. Konti der allerede ligger oppe paa Eldorado beholder den gamle (det kan ikke aendres bagefter).
"""
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = ("additional_info.txt", "info_1ar.txt", "info_2ar.txt")
NEW = "If you are satisfied, please mark your order as received and leave a review"
OLD_WORD = "good review"
BACKUP_DIR = "tekst_backup"


def fix_text(text):
    """(new_text, status, old_first_line). status: changed | already | other | empty. Only the first non-empty line is looked at."""
    pos = 0
    while pos < len(text):
        end = text.find("\n", pos)
        end = len(text) if end < 0 else end
        line = text[pos:end]
        core = line.rstrip("\r")
        if core.strip():
            if core.strip() == NEW:
                return text, "already", core.strip()
            if OLD_WORD in core.lower():
                return text[:pos] + NEW + line[len(core):] + text[end:], "changed", core.strip()
            return text, "other", core.strip()
        pos = end + 1
    return text, "empty", ""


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
        if status == "already":
            print(f"{name}: allerede rettet.")
        elif status == "other":
            print(f"{name}: foerste linje er '{first[:70]}' - den indeholder ikke 'good review', saa jeg roerer den ikke.")
        elif status == "empty":
            print(f"{name}: filen er tom - roert ikke.")
        else:
            print(f"{name}: foerste linje '{first[:70]}' bliver til '{NEW}'" + ("   (kun se, ikke gemt)" if only_look else ""))
            if not only_look:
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
    else:
        print("\nIntet at rette.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
