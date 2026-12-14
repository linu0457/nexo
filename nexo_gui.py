"""Nexo GUI - et vindue i stedet for det sorte cmd-vindue.

  Dobbeltklik paa nexo_gui.bat        -> starter alt skjult og viser status, log og knapper
  opdater.bat                         -> henter nyeste version fra GitHub, installerer og starter alt (i det her vindue)

Vinduet starter  start_all.py  skjult (det er det samme som opdater.bat gjorde), laeser dens linjer og viser dem:
  - en graen/gul/roed prik for dashboardet og hvert program, med oppetid
  - loggen for det program du klikker paa (eller alt samlet)
  - Start / Stop / Genstart alt, Genstart det valgte program, Aabn hjemmesiden
  - Opdater: stopper alt, git pull, installerer det der mangler og starter igen (med fremdrift)
  - ikon ved uret: luk vinduet med krydset, saa koerer programmerne videre. Hoejreklik paa ikonet for menuen.

Selve programmerne er uaendrede. Fejl i selve vinduet staar i nexo_gui_fejl.txt.
Ikonet ved uret kraever  py -m pip install pystray pillow  (opdater-knappen goer det selv). Uden det minimeres vinduet i stedet.
"""
import collections
import hashlib
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
IS_WIN = os.name == "nt"
ERROR_FILE = HERE / "nexo_gui_fejl.txt"
LOCK_PORT = 47299                      # only one window at a time. NOT in 47231-47280: the programs use those (stats_board = 47233)
NO_WINDOW = 0x08000000 if IS_WIN else 0   # CREATE_NO_WINDOW: the programs run with a hidden console, no black windows
REQUIRED_PACKAGES = ["flask", "waitress", "pywebpush", "requests"]
OPTIONAL_PACKAGES = ["pystray", "pillow"]        # the icon by the clock; the rest works without them
KNOWN_SCRIPTS = ("start_all.py", "dashboard_3d.py", "dashboard.py")
RUNNER_CMD = None                       # tests put a fake command here


# =====================================================================================================================
# Logic (no window in here, so it can be tested without a screen)
# =====================================================================================================================

def read_env(path=None):
    """The few settings we need from .env (no packages needed)."""
    out = {}
    try:
        text = Path(path or HERE / ".env").read_text(encoding="utf-8-sig")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.split(" #")[0].strip().strip("'\"")
        out[k.strip()] = v
    return out


def site_urls(env, folder=HERE):
    """-> (local address, public address or None). The public one is the first domain in Caddy's Caddyfile, or SITE_URL in .env."""
    port = env.get("DASHBOARD_PORT") or "8000"
    local = f"http://localhost:{port}"
    if env.get("SITE_URL"):
        url = env["SITE_URL"].strip()
        return local, url if url.startswith("http") else "https://" + url
    dirs = [Path(env["CADDY_DIR"])] if env.get("CADDY_DIR") else []
    dirs += [Path(folder), Path(folder) / "caddy", Path(folder).parent / "caddy"]
    for d in dirs:
        try:
            text = (d / "Caddyfile").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            m = re.match(r"^\s*(?:https://)?([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)\s*(?:,|\{|$)", line)
            if m and not m.group(1).lower().startswith(("localhost", "127.")):
                return local, "https://" + m.group(1)
    return local, None


def fmt_age(seconds):
    s = int(max(0, seconds))
    if s < 60:
        return f"{s} sek"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} t {s % 3600 // 60} min"
    return f"{s // 86400} d {s % 86400 // 3600} t"


# The dashboard and its programs print from several threads at once, so a line can be glued behind half of another one
# ("Tip: ...[stats   ] -- started (pid 12)"). The machine-readable markers are therefore also found in the middle of a line.
MARK_RE = re.compile(r"\[(?P<name>[A-Za-z0-9_.-]+)\s*\] -- (?:started|stopped \(code|could not start)")
LINE_RE = re.compile(r"^\[(?P<name>[A-Za-z0-9_.-]+)\s*\]\s?(?P<text>.*)$")
STARTED_RE = re.compile(r"^-- started(?: \(pid (?P<pid>\d+)\))?")
STOPPED_RE = re.compile(r"^-- stopped \(code (?P<code>-?\d+)\)(?:, starting again in (?P<wait>\d+)s)?")
NOSTART_RE = re.compile(r"^-- could not start: (?P<why>.*)")
DASH_UP_RE = re.compile(r"^Dashboard on http://\S*?:(?P<port>\d+)")
OTHERS_RE = re.compile(r"^Starting the other programs: (?P<names>.+)$")
BAD_WORDS = ("traceback", "error", "fejl", "not delivered", "gave up", "failed", "crash", "could not", "dispute")


class Prog:
    def __init__(self, name):
        self.name = name
        self.state = "starting"        # starting running restarting crashed stopped
        self.started = None
        self.last_out = None
        self.restarts = 0
        self.pid = None
        self.code = None
        self.wait = None
        self.since = None              # when the state last changed


class Model:
    """What the log lines of start_all.py say about the dashboard and the programs."""

    def __init__(self, maxlines=3000):
        self.progs = collections.OrderedDict()
        self.logs = collections.defaultdict(lambda: collections.deque(maxlen=maxlines))
        self.all = collections.deque(maxlen=maxlines * 2)
        self.port = None
        self.running = False           # is start_all.py running at all
        self.n_lines = 0
        self.last_added = []           # (name, text) pairs the latest feed() put into the logs - what the window appends

    def prog(self, name, now=None):
        p = self.progs.get(name)
        if p is None:
            p = self.progs[name] = Prog(name)
            p.since = now
        return p

    def set_state(self, p, state, now):
        if p.state != state:
            p.state, p.since = state, now

    def add_log(self, name, text, now):
        self.logs[name].append((now, text))
        shown = f"[{name}] {text}" if name != "dashboard" else text
        self.all.append((now, shown))
        self.last_added.append((name, shown, text))

    def feed(self, line, now=None):
        """Takes one output line of start_all.py. Returns the name of the program it was about (or None)."""
        now = time.time() if now is None else now
        line = line.rstrip("\r\n")
        if not line.strip():
            return None
        self.last_added = []
        self.n_lines += 1
        glued = MARK_RE.search(line)
        if glued and glued.start() > 0:
            if line[:glued.start()].strip():
                self.feed(line[:glued.start()], now)
            line = line[glued.start():]
        m = LINE_RE.match(line)
        if m and m.group("name") != "dashboard" and (m.group("name") in self.progs or STARTED_RE.match(m.group("text"))):
            name, text = m.group("name"), m.group("text")      # an unknown [something] is only a program when it says "-- started"
            p = self.prog(name, now)
            p.last_out = now
            self.add_log(name, text, now)
            s = STARTED_RE.match(text)
            if s:
                p.started, p.pid, p.code, p.wait = now, int(s.group("pid")) if s.group("pid") else None, None, None
                self.set_state(p, "running", now)
                return name
            s = STOPPED_RE.match(text)
            if s:
                p.code, p.pid = int(s.group("code")), None
                p.wait = int(s.group("wait")) if s.group("wait") else None
                p.restarts += 1
                self.set_state(p, "restarting" if (p.wait is not None and p.wait <= 2) else "crashed", now)
                return name
            if NOSTART_RE.match(text):
                self.set_state(p, "crashed", now)
                return name
            return name
        d = self.prog("dashboard", now)
        d.last_out = now
        self.add_log("dashboard", line, now)
        s = DASH_UP_RE.match(line)
        if s:
            self.port = int(s.group("port"))
            d.started, d.code = now, None
            self.set_state(d, "running", now)
            return "dashboard"
        s = OTHERS_RE.match(line)
        if s:
            for n in [x.strip() for x in s.group("names").split(",") if x.strip()]:
                self.prog(n, now)
            return "dashboard"
        if "Restarting the dashboard" in line:
            self.set_state(d, "restarting", now)
            for p in self.progs.values():
                if p.name != "dashboard":
                    self.set_state(p, "starting", now)
        elif line.startswith("Restart requested"):
            self.set_state(d, "restarting", now)
        return "dashboard"

    def begin(self, now=None):
        """start_all.py was just started."""
        now = time.time() if now is None else now
        self.running = True
        d = self.prog("dashboard", now)
        d.code = None
        self.set_state(d, "starting", now)

    def ended(self, code, now=None):
        """start_all.py is gone (so are all its programs)."""
        now = time.time() if now is None else now
        self.running = False
        for p in self.progs.values():
            p.pid = None
            p.started = None
            self.set_state(p, "stopped", now)
        self.add_log("dashboard", f"-- stoppet (kode {code})", now)

    def status_text(self, p, now=None):
        now = time.time() if now is None else now
        if p.state == "running":
            return "Kører · " + fmt_age(now - (p.started or now))
        if p.state == "starting":
            return "Starter …"
        if p.state == "restarting":
            return "Genstarter …"
        if p.state == "crashed":
            left = ""
            if p.wait is not None and p.since:
                left = f" · prøver igen om {max(0, int(p.since + p.wait - now))} sek"
            return f"Nede (kode {p.code})" + left if p.code is not None else "Nede" + left
        return "Stoppet"

    def counts(self):
        run = sum(1 for p in self.progs.values() if p.state == "running")
        return run, len(self.progs)

    def overall(self):
        """-> 'stopped' | 'starting' | 'ok' | 'warn' (some programs are down)"""
        if not self.running:
            return "stopped"
        d = self.progs.get("dashboard")
        if d is None or d.state != "running":
            return "starting"
        others = [p for p in self.progs.values() if p.name != "dashboard"]
        if any(p.state in ("crashed", "restarting") for p in others):
            return "warn"
        if any(p.state == "starting" for p in others):
            return "starting"
        return "ok"


def line_kind(text):
    """How a log line is coloured: 'bad', 'warn' or ''."""
    low = text.lower()
    if any(w in low for w in BAD_WORDS):
        return "bad"
    if "warning" in low or "advarsel" in low or "retry" in low or "trying again" in low or "will try again" in low:
        return "warn"
    return ""


def kill_tree(pid, runner=subprocess.run):
    """Stops a process and everything it started."""
    if not pid:
        return
    if IS_WIN:
        try:
            runner(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20, creationflags=NO_WINDOW)
        except Exception:
            pass
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass


def kill_pid(pid, runner=subprocess.run):
    """Stops ONE program (the dashboard starts it again by itself a few seconds later)."""
    if not pid:
        return
    if IS_WIN:
        try:
            runner(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20, creationflags=NO_WINDOW)
        except Exception:
            pass
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


class Runner:
    """Owns start_all.py as a hidden child process and hands every output line to on_line."""

    def __init__(self, on_line, on_exit, cmd=None, cwd=None, env=None):
        self.on_line, self.on_exit = on_line, on_exit
        self.cmd = cmd or RUNNER_CMD or [python_exe(), "-u", str(HERE / "start_all.py")]
        self.cwd = str(cwd or HERE)
        self.env = env
        self.proc = None
        self._reader = None
        self.stopping = False

    @property
    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.alive:
            return False
        env = dict(os.environ if self.env is None else self.env, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        kw = {"creationflags": NO_WINDOW} if IS_WIN else {"start_new_session": True}
        self.stopping = False
        self.proc = subprocess.Popen(self.cmd, cwd=self.cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", **kw)
        proc = self.proc
        self._reader = threading.Thread(target=self._read, args=(proc,), daemon=True)
        self._reader.start()
        return True

    def _read(self, proc):
        try:
            for line in proc.stdout:
                self.on_line(line)
        except Exception:
            pass
        code = proc.wait()
        self.on_exit(code)

    def stop(self, wait=8):
        """Stops start_all.py and all programs. Returns once it is gone."""
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        self.stopping = True
        kill_tree(proc.pid)
        try:
            proc.wait(wait)
        except subprocess.TimeoutExpired:
            try:
                if IS_WIN:
                    kill_tree(proc.pid)
                else:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        if self._reader is not None:
            self._reader.join(3)


def python_exe():
    """python.exe, also when this window runs under pythonw.exe (that one has no console, and the programs need one - a hidden one)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.exists():
            return str(cand)
    return str(exe)


def pyw_exe():
    exe = Path(sys.executable)
    if IS_WIN and exe.name.lower() == "python.exe":
        cand = exe.with_name("pythonw.exe")
        if cand.exists():
            return str(cand)
    return str(exe)


def port_open(port, host="127.0.0.1", timeout=0.6):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def list_old_pids(folder=HERE, runner=subprocess.run, exclude=()):
    """Process ids of an older start_all.py / dashboard that was NOT started by this window (autostart, or an old cmd window)."""
    if not IS_WIN:
        return []
    names = "|".join(re.escape(n) for n in KNOWN_SCRIPTS)
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match '(" + names + ")' -and $_.ProcessId -ne $PID } "
          "| ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }")
    try:
        r = runner(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True, timeout=30,
                   creationflags=NO_WINDOW)
    except Exception:
        return []
    return parse_pids(r.stdout or "", exclude)


def parse_pids(text, exclude=()):
    """'123|py -u start_all.py' lines -> [123]. start_all.py first: killing its tree takes the dashboard and the programs with it."""
    rows = []
    for line in text.splitlines():
        pid, _, cmd = line.partition("|")
        if not pid.strip().isdigit() or int(pid) in exclude:
            continue
        if "nexo_gui" in cmd:
            continue
        rows.append((int(pid), cmd))
    first = [p for p, c in rows if "start_all.py" in c]
    return first or [p for p, _ in rows]


def stop_old_copies(folder=HERE, runner=subprocess.run, exclude=()):
    pids = list_old_pids(folder, runner, exclude)
    for pid in pids:
        kill_tree(pid, runner)
    return pids


class Updater:
    """The steps of opdater.bat, one by one. `run(cmd)` returns (exit code, output text); `ui` gets step/log/done calls."""
    STEPS = ["Stopper programmerne", "Henter nyeste version fra GitHub", "Installerer det der mangler", "Starter alt"]

    def __init__(self, run, step, log, stop_all, folder=HERE, py=None):
        self.run, self.step, self.log, self.stop_all = run, step, log, stop_all
        self.folder, self.py = Path(folder), py or python_exe()
        self.git_ok = True
        self.gui_changed = False

    def file_hash(self, name="nexo_gui.py"):
        try:
            return hashlib.sha1((self.folder / name).read_bytes()).hexdigest()
        except OSError:
            return ""

    def run_logged(self, cmd):
        self.log("> " + " ".join(cmd))
        rc, out = self.run(cmd)
        for line in (out or "").splitlines():
            if line.strip():
                self.log(line)
        return rc

    def go(self):
        """Steps 0-2. Returns True when the new version is in place (or pip had a problem - the programs may still start)."""
        before = self.file_hash()
        self.step(0)
        self.stop_all()
        self.step(1)
        self.run_logged(["git", "config", "core.autocrlf", "true"])
        self.run_logged(["git", "checkout", "--", "."])          # same as opdater.bat: local edits to tracked files are dropped
        rc = self.run_logged(["git", "pull", "--ff-only"])
        if rc != 0:
            self.git_ok = False
            return False
        self.step(2)
        rc = self.run_logged([self.py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *REQUIRED_PACKAGES])
        if rc != 0:
            self.log("Advarsel: pakkerne kunne ikke installeres (internet?). Jeg starter alligevel.")
        for pkg in OPTIONAL_PACKAGES:                             # the icon by the clock: never a reason to stop
            self.run_logged([self.py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", pkg])
        if not (self.folder / "valgt_version.txt").exists():
            try:
                (self.folder / "valgt_version.txt").write_text("dashboard_3d.py\n", encoding="utf-8")
            except OSError:
                pass
        self.gui_changed = bool(before) and self.file_hash() != before
        return True


def run_command(cmd, cwd=HERE):
    """Runs a command without a window and returns (exit code, all output)."""
    try:
        r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                           creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except FileNotFoundError:
        return 127, f"{cmd[0]} blev ikke fundet (er det installeret?)"
    except subprocess.TimeoutExpired:
        return 124, "Tog for lang tid - afbrudt."
    except OSError as e:
        return 126, str(e)


def acquire_lock(wait=15):
    """Only one window. Waits a little, so a window that is about to close (after an update) can let go first."""
    end = time.time() + wait
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", LOCK_PORT))
            return s
        except OSError:
            s.close()
            if time.time() >= end:
                return None
            time.sleep(0.5)


def log_error(text):
    try:
        with open(ERROR_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text.rstrip() + "\n")
    except OSError:
        pass


# =====================================================================================================================
# The window
# =====================================================================================================================

BG, PANEL, PANEL2, LINE, TEXT, MUTED = "#0d1117", "#151b23", "#1c232d", "#2a3340", "#e6edf3", "#8b98a9"
GREEN, AMBER, RED, BLUE, TEAL = "#3fb950", "#d29922", "#f85149", "#4c8dff", "#2dd4bf"
STATE_COLOR = {"running": GREEN, "starting": AMBER, "restarting": AMBER, "crashed": RED, "stopped": "#6b7686"}
OVERALL = {"ok": (GREEN, "Alt kører"), "warn": (AMBER, "Noget er nede"), "starting": (AMBER, "Starter …"),
           "stopped": (RED, "Stoppet"), "updating": (BLUE, "Opdaterer …")}


def build_app(start_mode="start", tray_enabled=True):
    """Imported here so the logic above works on a computer without tkinter (tests)."""
    import tkinter as tk
    from tkinter import font as tkfont, messagebox, ttk

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.env = read_env()
            self.shop = self.env.get("SHOP_NAME") or "Nexo"
            self.local_url, self.public_url = site_urls(self.env)
            self.title(f"{self.shop} · Nexo")
            self.geometry("1040x660")
            self.minsize(820, 520)
            self.configure(bg=BG)
            self.model = Model()
            self.q = queue.Queue()
            self.runner = Runner(lambda l: self.q.put(("line", l)), lambda c: self.q.put(("exit", c)))
            self.selected = "__all__"
            self.rows = {}
            self.updating = False
            self.quitting = False
            self.tray = None
            self.log_shown = None
            self.log_count = 0
            self.autostart_after = start_mode
            self._fonts()
            self._build()
            self._setup_tray(tray_enabled)
            self.protocol("WM_DELETE_WINDOW", self.on_close)
            self.report_callback_exception = self._tk_error
            self.refresh_all()
            self.after(120, self.poll)
            self.after(1000, self.tick)
            self.after(400, self.first_start)

        # ---------- look ----------
        def _fonts(self):
            fams = set(tkfont.families())
            base = next((f for f in ("Segoe UI", "SF Pro Text", "Inter", "Helvetica Neue", "DejaVu Sans") if f in fams), "TkDefaultFont")
            mono = next((f for f in ("Cascadia Mono", "Consolas", "Menlo", "DejaVu Sans Mono") if f in fams), "TkFixedFont")
            self.f_base = (base, 10)
            self.f_small = (base, 9)
            self.f_bold = (base, 10, "bold")
            self.f_title = (base, 16, "bold")
            self.f_pill = (base, 11, "bold")
            self.f_mono = (mono, 9)

        def _button(self, parent, text, cmd, color=PANEL2, fg=TEXT, width=None):
            b = tk.Button(parent, text=text, command=cmd, bg=color, fg=fg, activebackground=color, activeforeground=fg, bd=0,
                          relief="flat", font=self.f_bold, padx=14, pady=7, cursor="hand2", highlightthickness=0, width=width,
                          disabledforeground="#566070")
            b._base = color
            b._fg = fg
            b.bind("<Enter>", lambda e, b=b: b["state"] != "disabled" and b.configure(bg=_lift(b._base)))
            b.bind("<Leave>", lambda e, b=b: b.configure(bg=b._base))
            return b

        def _enable(self, b, on):
            b.configure(state="normal" if on else "disabled", bg=b._base if on else "#1a212b", fg=b._fg if on else "#566070")

        def _build(self):
            top = tk.Frame(self, bg=BG)
            top.pack(fill="x", padx=18, pady=(14, 8))
            left = tk.Frame(top, bg=BG)
            left.pack(side="left")
            tk.Label(left, text=self.shop, bg=BG, fg=TEXT, font=self.f_title).pack(anchor="w")
            self.sub = tk.Label(left, text="", bg=BG, fg=MUTED, font=self.f_small)
            self.sub.pack(anchor="w")
            self.pill = tk.Label(top, text="", bg=PANEL2, fg=TEXT, font=self.f_pill, padx=16, pady=7)
            self.pill.pack(side="right")

            body = tk.Frame(self, bg=BG)
            body.pack(fill="both", expand=True, padx=18)
            body.columnconfigure(1, weight=1)
            body.rowconfigure(0, weight=1)

            side = tk.Frame(body, bg=PANEL, width=300, highlightbackground=LINE, highlightthickness=1)
            side.grid(row=0, column=0, sticky="ns", padx=(0, 12))
            side.grid_propagate(False)
            tk.Label(side, text="PROGRAMMER", bg=PANEL, fg=MUTED, font=self.f_small).pack(anchor="w", padx=14, pady=(12, 4))
            holder = tk.Frame(side, bg=PANEL)
            holder.pack(fill="both", expand=True, padx=6, pady=(0, 8))
            self.list_canvas = tk.Canvas(holder, bg=PANEL, highlightthickness=0, bd=0)
            self.list_canvas.pack(side="left", fill="both", expand=True)
            self.list = tk.Frame(self.list_canvas, bg=PANEL)
            win = self.list_canvas.create_window((0, 0), window=self.list, anchor="nw")
            self.list_canvas.bind("<Configure>", lambda e: self.list_canvas.itemconfigure(win, width=e.width))
            self.list.bind("<Configure>", lambda e: self.list_canvas.configure(scrollregion=self.list_canvas.bbox("all")))
            self.list_canvas.bind("<Enter>", lambda e: self.list_canvas.bind_all("<MouseWheel>", self._wheel))
            self.list_canvas.bind("<Leave>", lambda e: self.list_canvas.unbind_all("<MouseWheel>"))
            self._make_row("__all__", "Alt samlet")

            main = tk.Frame(body, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
            main.grid(row=0, column=1, sticky="nsew")
            head = tk.Frame(main, bg=PANEL)
            head.pack(fill="x", padx=14, pady=(10, 6))
            self.log_title = tk.Label(head, text="Alt samlet", bg=PANEL, fg=TEXT, font=self.f_bold)
            self.log_title.pack(side="left")
            self.btn_prog = self._button(head, "Genstart dette program", self.restart_selected)
            self.btn_prog.pack(side="right")
            wrap = tk.Frame(main, bg=PANEL)
            wrap.pack(fill="both", expand=True, padx=(14, 4), pady=(0, 12))
            self.text = tk.Text(wrap, bg="#0a0e14", fg="#c9d4e0", insertbackground=TEXT, bd=0, wrap="word", font=self.f_mono,
                                padx=10, pady=8, state="disabled", highlightthickness=0)
            sb = tk.Scrollbar(wrap, command=self.text.yview, bg=PANEL, troughcolor=PANEL, bd=0, highlightthickness=0)
            self.text.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            self.text.pack(side="left", fill="both", expand=True)
            self.text.tag_configure("bad", foreground="#ff7b72")
            self.text.tag_configure("warn", foreground="#e3b341")
            self.text.tag_configure("time", foreground="#566070")

            bar = tk.Frame(self, bg=BG)
            bar.pack(fill="x", padx=18, pady=14)
            self.btn_start = self._button(bar, "Start", self.start_all, GREEN, "#05210d")
            self.btn_start.pack(side="left", padx=(0, 8))
            self.btn_stop = self._button(bar, "Stop", self.stop_all, "#3a1d1f", "#ff9a94")
            self.btn_stop.pack(side="left", padx=(0, 8))
            self.btn_restart = self._button(bar, "Genstart alt", self.restart_all)
            self.btn_restart.pack(side="left", padx=(0, 8))
            self.btn_open = self._button(bar, "Åbn hjemmesiden", self.open_site)
            self.btn_open.pack(side="left", padx=(0, 8))
            self.btn_update = self._button(bar, "Opdater", self.start_update, BLUE, "#ffffff")
            self.btn_update.pack(side="right")

            self._build_update_panel()
            self.select("__all__")

        def _wheel(self, e):
            if self.list.winfo_height() > self.list_canvas.winfo_height():
                self.list_canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

        def _make_row(self, key, label):
            row = tk.Frame(self.list, bg=PANEL, cursor="hand2")
            row.pack(fill="x", pady=1)
            dot = tk.Canvas(row, width=14, height=14, bg=PANEL, highlightthickness=0)
            dot.pack(side="left", padx=(10, 8), pady=10)
            oval = dot.create_oval(2, 2, 12, 12, fill="#6b7686", outline="")
            box = tk.Frame(row, bg=PANEL)
            box.pack(side="left", fill="x", expand=True)
            name = tk.Label(box, text=label, bg=PANEL, fg=TEXT, font=self.f_bold, anchor="w")
            name.pack(fill="x")
            st = tk.Label(box, text="", bg=PANEL, fg=MUTED, font=self.f_small, anchor="w")
            st.pack(fill="x")
            parts = (row, dot, box, name, st)
            for w in parts:
                w.bind("<Button-1>", lambda e, k=key: self.select(k))
            self.rows[key] = {"row": row, "dot": dot, "oval": oval, "name": name, "st": st, "parts": parts, "box": box}
            if key == "__all__":
                dot.itemconfigure(oval, fill=TEAL)
            return self.rows[key]

        def _paint_row(self, key):
            r = self.rows[key]
            bg = PANEL2 if key == self.selected else PANEL
            for w in r["parts"]:
                w.configure(bg=bg)

        def _build_update_panel(self):
            self.up = tk.Frame(self, bg=BG)
            card = tk.Frame(self.up, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
            card.place(relx=0.5, rely=0.5, anchor="center", relwidth=0.78, relheight=0.82)
            tk.Label(card, text="Opdaterer", bg=PANEL, fg=TEXT, font=self.f_title).pack(anchor="w", padx=22, pady=(18, 2))
            self.up_sub = tk.Label(card, text="", bg=PANEL, fg=MUTED, font=self.f_base)
            self.up_sub.pack(anchor="w", padx=22)
            self.up_steps = []
            sf = tk.Frame(card, bg=PANEL)
            sf.pack(fill="x", padx=22, pady=(12, 6))
            for label in Updater.STEPS:
                l = tk.Label(sf, text="○  " + label, bg=PANEL, fg=MUTED, font=self.f_base, anchor="w")
                l.pack(fill="x", pady=1)
                self.up_steps.append(l)
            style = ttk.Style(self)
            try:
                style.theme_use("clam")
            except tk.TclError:
                pass
            style.configure("Nexo.Horizontal.TProgressbar", troughcolor=PANEL2, background=BLUE, bordercolor=PANEL, lightcolor=BLUE,
                            darkcolor=BLUE)
            self.up_bar = ttk.Progressbar(card, style="Nexo.Horizontal.TProgressbar", maximum=len(Updater.STEPS), value=0)
            self.up_bar.pack(fill="x", padx=22, pady=(4, 10))
            self.up_log = tk.Text(card, bg="#0a0e14", fg="#aab6c5", bd=0, font=self.f_mono, height=8, state="disabled", wrap="word",
                                  padx=10, pady=8, highlightthickness=0)
            self.up_log.tag_configure("bad", foreground="#ff7b72")
            self.up_log.pack(fill="both", expand=True, padx=22)
            self.up_btns = tk.Frame(card, bg=PANEL)
            self.up_btns.pack(fill="x", padx=22, pady=14)

        # ---------- tray ----------
        def _setup_tray(self, enabled):
            if not enabled:
                return
            try:
                import pystray
                from PIL import Image, ImageDraw
            except Exception:
                return

            def image(color):
                im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
                d = ImageDraw.Draw(im)
                d.rounded_rectangle((2, 2, 62, 62), radius=14, fill="#10151c")
                d.ellipse((16, 16, 48, 48), fill=color)
                return im
            self._tray_image = image
            menu = pystray.Menu(
                pystray.MenuItem("Åbn vindue", lambda i, it: self.q.put(("cmd", "show")), default=True),
                pystray.MenuItem("Åbn hjemmesiden", lambda i, it: self.q.put(("cmd", "site"))),
                pystray.MenuItem("Genstart alt", lambda i, it: self.q.put(("cmd", "restart"))),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Afslut (stopper alt)", lambda i, it: self.q.put(("cmd", "quit"))))
            try:
                self.tray = pystray.Icon("nexo", image(AMBER), "Nexo", menu)
                self.tray.run_detached()
            except Exception as e:
                log_error("tray: " + repr(e))
                self.tray = None

        def _tray_update(self, color, title):
            if self.tray is None:
                return
            key = (color, title)
            if getattr(self, "_tray_key", None) == key:
                return
            self._tray_key = key
            try:
                self.tray.icon = self._tray_image(color)
                self.tray.title = title[:120]
            except Exception:
                pass

        # ---------- actions ----------
        def first_start(self):
            if self.autostart_after == "update":
                self.start_update()
            elif self.autostart_after == "start":
                self.start_all()

        def start_all(self):
            if self.updating or self.runner.alive:
                return
            if port_open(self.env.get("DASHBOARD_PORT") or 8000):
                self._ask_old_copy()
                return
            self.model.begin()
            try:
                self.runner.start()
            except OSError as e:
                self.model.ended(f"kunne ikke starte: {e}")
                messagebox.showerror("Kunne ikke starte", str(e), parent=self)

        def _ask_old_copy(self):
            ok = messagebox.askyesno(
                "Det kører allerede",
                "Dashboardet kører allerede (et gammelt cmd-vindue eller autostart i baggrunden).\n\n"
                "Skal jeg stoppe den gamle kørsel og starte alt her i stedet?", parent=self)
            if not ok:
                return
            self.set_pill("stopped", "Stopper den gamle kørsel …")
            threading.Thread(target=self._stop_old_then_start, daemon=True).start()

        def _stop_old_then_start(self):
            pids = stop_old_copies(exclude={os.getpid()})
            for _ in range(20):
                if not port_open(self.env.get("DASHBOARD_PORT") or 8000):
                    break
                time.sleep(0.5)
            self.q.put(("cmd", "start_after_old" if not port_open(self.env.get("DASHBOARD_PORT") or 8000) else "old_failed"))

        def stop_all(self):
            if self.updating or not self.runner.alive:
                return
            self.set_pill("stopped", "Stopper …")
            threading.Thread(target=self.runner.stop, daemon=True).start()

        def restart_all(self):
            if self.updating:
                return

            def work():
                self.runner.stop()
                self.q.put(("cmd", "start"))
            if self.runner.alive:
                self.set_pill("starting", "Genstarter …")
                threading.Thread(target=work, daemon=True).start()
            else:
                self.start_all()

        def restart_selected(self):
            p = self.model.progs.get(self.selected)
            if not p or not p.pid:
                messagebox.showinfo("Genstart", "Det program kører ikke lige nu (eller har ikke meldt sit nummer endnu).", parent=self)
                return
            kill_pid(p.pid)         # the dashboard starts it again by itself after a few seconds

        def open_site(self):
            url = self.public_url or self.local_url
            webbrowser.open(url)

        # ---------- update ----------
        def start_update(self):
            if self.updating:
                return
            self.updating = True
            self.set_pill("updating")
            self.up.place(relx=0, rely=0, relwidth=1, relheight=1)
            self.up.lift()
            for l, label in zip(self.up_steps, Updater.STEPS):
                l.configure(text="○  " + label, fg=MUTED)
            self.up_bar.configure(value=0)
            self.up_sub.configure(text="Vent lidt. Programmerne stoppes og startes igen af sig selv.")
            self.up_log.configure(state="normal")
            self.up_log.delete("1.0", "end")
            self.up_log.configure(state="disabled")
            for w in self.up_btns.winfo_children():
                w.destroy()
            threading.Thread(target=self._update_thread, daemon=True).start()

        def _update_thread(self):
            up = Updater(run_command, lambda i: self.q.put(("ustep", i)), lambda t: self.q.put(("ulog", t)), self._stop_for_update)
            try:
                ok = up.go()
            except Exception as e:
                log_error("update: " + traceback.format_exc())
                self.q.put(("ulog", f"Fejl: {e}"))
                ok = False
                up.git_ok = False
            self.q.put(("udone", ok, up.git_ok, up.gui_changed))

        def _stop_for_update(self):
            self.runner.stop()
            for pid in stop_old_copies(exclude={os.getpid()}):
                self.q.put(("ulog", f"Stoppede en gammel kørsel (nr. {pid})"))

        def _update_finished(self, ok, git_ok, gui_changed):
            if not ok:
                self._mark_step(1, "bad")
                self.up_sub.configure(text="Kunne ikke hente den nye version (internet? lokale rettelser?). Programmerne er stoppet - start den gamle version, eller prøv igen.")
                self._up_buttons([("Start den gamle version", self._finish_update_start, GREEN, "#05210d"),
                                  ("Prøv igen", self._retry_update, BLUE, "#ffffff"),
                                  ("Luk", self._finish_update_close, PANEL2, TEXT)])
                return
            self._mark_step(2, "done")
            if gui_changed:
                self.up_sub.configure(text="Vinduet er blevet opdateret - det starter forfra …")
                self.after(900, self._relaunch_self)
                return
            self._mark_step(3, "now")
            self._finish_update_start(delay=True)

        def _finish_update_start(self, delay=False):
            self.up_sub.configure(text="Starter alt …")
            self.updating = False
            self.start_all()
            self.after(1400 if delay else 0, self._hide_update)
            self._mark_step(3, "done")

        def _retry_update(self):
            self.updating = False
            self.start_update()

        def _finish_update_close(self):
            self.updating = False
            self._hide_update()
            self.refresh_all()

        def _hide_update(self):
            self.up.place_forget()
            self.refresh_all()

        def _relaunch_self(self):
            try:
                kw = {"creationflags": 0x00000008 | 0x00000200} if IS_WIN else {"start_new_session": True}   # DETACHED | NEW_GROUP
                subprocess.Popen([pyw_exe(), str(HERE / "nexo_gui.py"), "--start"], cwd=str(HERE), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
            except OSError as e:
                log_error("relaunch: " + repr(e))
                self.up_sub.configure(text="Kunne ikke starte vinduet igen. Åbn nexo_gui.bat.")
                self.updating = False
                return
            self.quit_now(stop_children=False)

        def _up_buttons(self, items):
            for w in self.up_btns.winfo_children():
                w.destroy()
            for text, cmd, color, fg in items:
                self._button(self.up_btns, text, cmd, color, fg).pack(side="left", padx=(0, 8))

        def _mark_step(self, i, how):
            for j, l in enumerate(self.up_steps):
                label = Updater.STEPS[j]
                if j < i or (j == i and how == "done"):
                    l.configure(text="✔  " + label, fg=GREEN)
                elif j == i and how == "bad":
                    l.configure(text="✖  " + label, fg=RED)
                elif j == i:
                    l.configure(text="●  " + label, fg=TEXT)
                else:
                    l.configure(text="○  " + label, fg=MUTED)
            self.up_bar.configure(value=i + (1 if how == "done" else 0))

        # ---------- events ----------
        def poll(self):
            n = 0
            try:
                while n < 400:
                    try:
                        ev = self.q.get_nowait()
                    except queue.Empty:
                        break
                    n += 1
                    try:
                        self.handle(ev)
                    except Exception:
                        log_error("event " + str(ev[0]) + ": " + traceback.format_exc())
                if n:
                    self.refresh_all()
            except Exception:
                log_error("poll: " + traceback.format_exc())
            finally:
                if not self.quitting:
                    self.after(120, self.poll)

        def handle(self, ev):
            kind = ev[0]
            if kind == "line":
                self.model.feed(ev[1])
                for name, shown, text in self.model.last_added:
                    if self.selected == "__all__":
                        self._append_log(shown)
                    elif self.selected == name:
                        self._append_log(text)
            elif kind == "exit":
                self.model.ended(ev[1])
            elif kind == "ustep":
                self._mark_step(ev[1], "now")
            elif kind == "ulog":
                bad = ev[1].lower().startswith(("fatal", "error", "fejl", "advarsel"))
                self.up_log.configure(state="normal")
                self.up_log.insert("end", ev[1] + "\n", "bad" if bad else "")
                self.up_log.see("end")
                self.up_log.configure(state="disabled")
            elif kind == "udone":
                self._update_finished(ev[1], ev[2], ev[3])
            elif kind == "cmd":
                self.command(ev[1])

        def command(self, what):
            if what == "show":
                self.show_window()
            elif what == "site":
                self.open_site()
            elif what == "restart":
                self.restart_all()
            elif what == "start":
                self.start_all()
            elif what == "start_after_old":
                self.start_all()
            elif what == "old_failed":
                messagebox.showerror("Kunne ikke stoppe den gamle kørsel",
                                     "Den gamle kørsel svarer stadig. Luk det gamle vindue, eller genstart serveren, og prøv igen.", parent=self)
            elif what == "quit":
                self.on_quit_request()

        def show_window(self):
            self.deiconify()
            self.lift()
            self.focus_force()

        def on_close(self):
            """The cross: hide to the icon by the clock (the programs keep running). Without the icon: minimise."""
            if self.tray is not None:
                self.withdraw()
            else:
                self.iconify()

        def on_quit_request(self):
            self.show_window()
            if messagebox.askyesno("Afslut", "Stop alle programmer og luk Nexo?", parent=self):
                self.quit_now()

        def quit_now(self, stop_children=True):
            self.quitting = True
            if self.tray is not None:
                try:
                    self.tray.stop()
                except Exception:
                    pass
            if stop_children:
                try:
                    self.runner.stop()
                except Exception:
                    pass
            self.destroy()

        def _tk_error(self, exc, val, tb):
            text = "".join(traceback.format_exception(exc, val, tb))
            log_error(text)

        # ---------- drawing ----------
        def select(self, key):
            self.selected = key
            for k in self.rows:
                self._paint_row(k)
            self.log_title.configure(text="Alt samlet" if key == "__all__" else key)
            self._enable(self.btn_prog, key != "__all__")
            self._reload_log()

        def _reload_log(self):
            self.text.configure(state="normal")
            self.text.delete("1.0", "end")
            if self.selected == "__all__":
                items = [(t, x) for t, x in self.model.all]
            else:
                items = list(self.model.logs.get(self.selected, ()))
            for ts, line in items[-1500:]:
                self._insert(ts, line)
            self.text.see("end")
            self.text.configure(state="disabled")

        def _append_log(self, line):
            at_end = self.text.yview()[1] >= 0.999
            self.text.configure(state="normal")
            self._insert(time.time(), line)
            if int(self.text.index("end-1c").split(".")[0]) > 3500:
                self.text.delete("1.0", "400.0")
            if at_end:
                self.text.see("end")
            self.text.configure(state="disabled")

        def _insert(self, ts, line):
            self.text.insert("end", time.strftime("%H:%M:%S ", time.localtime(ts)), "time")
            kind = line_kind(line)
            self.text.insert("end", line + "\n", kind) if kind else self.text.insert("end", line + "\n")

        def set_pill(self, key, text=None):
            color, label = OVERALL[key]
            self.pill.configure(text="●  " + (text or label), fg=color, bg="#1a222d")

        def refresh_all(self):
            m = self.model
            for name in m.progs:
                if name not in self.rows:
                    self._make_row(name, name)
                    self._paint_row(name)
            now = time.time()
            for name, r in self.rows.items():
                if name == "__all__":
                    run, tot = m.counts()
                    r["st"].configure(text=f"{run} af {tot} kører" if tot else "Ingen endnu")
                    self._paint_row(name)
                    continue
                p = m.progs.get(name)
                if p is None:
                    r["dot"].itemconfigure(r["oval"], fill=STATE_COLOR["stopped"])
                    r["st"].configure(text="Stoppet")
                    continue
                color = STATE_COLOR.get(p.state, "#6b7686")
                r["dot"].itemconfigure(r["oval"], fill=color)
                r["st"].configure(text=m.status_text(p, now))
                r["name"].configure(text=name)
            overall = "updating" if self.updating else m.overall()
            self.set_pill(overall)
            run, tot = m.counts()
            if self.public_url:
                self.sub.configure(text=f"{self.public_url.replace('https://', '')}  ·  {run} af {tot} kører")
            else:
                self.sub.configure(text=f"{self.local_url}  ·  {run} af {tot} kører")
            alive = self.runner.alive
            self._enable(self.btn_start, not alive and not self.updating)
            self._enable(self.btn_stop, alive and not self.updating)
            self._enable(self.btn_restart, not self.updating)
            self._enable(self.btn_update, not self.updating)
            self.title(f"{self.shop} · Nexo · {run}/{tot}" if tot else f"{self.shop} · Nexo")
            color, label = OVERALL[overall]
            self._tray_update(color, f"{self.shop}: {label} ({run}/{tot})" if tot else f"{self.shop}: {label}")

        def tick(self):
            if self.quitting:
                return
            try:
                self.refresh_all()
            except Exception:
                log_error("tick: " + traceback.format_exc())
            finally:
                self.after(1000, self.tick)

    def _lift(c):
        c = c.lstrip("#")
        r, g, b = (int(c[i:i + 2], 16) for i in (0, 2, 4))
        f = lambda v: min(255, int(v + (255 - v) * 0.12))
        return "#%02x%02x%02x" % (f(r), f(g), f(b))
    return App


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    mode = "update" if "--opdater" in argv else "none" if "--ingen-start" in argv else "start"
    if IS_WIN:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)      # sharp text on a high-resolution screen
        except Exception:
            pass
    lock = acquire_lock(wait=15)
    if lock is None:
        try:
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk()
            r.withdraw()
            messagebox.showinfo("Nexo", "Nexo kører allerede - kig efter ikonet ved uret (eller i opgavelinjen).")
        except Exception:
            pass
        return 1
    try:
        App = build_app(mode)
    except ImportError:
        log_error("tkinter mangler: " + traceback.format_exc())
        return 2
    sys.excepthook = lambda *a: log_error("".join(traceback.format_exception(*a)))
    try:
        app = App()
        app.mainloop()
    except Exception:
        log_error(traceback.format_exc())
        raise
    finally:
        lock.close()
    return 0


if __name__ == "__main__":
    code = main()
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(code or 0)            # a helper thread of the tray icon must never keep the process alive after the window is closed
