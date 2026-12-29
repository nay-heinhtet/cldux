#!/usr/bin/env python3
"""Reliability check: runs the real app on a private test session and says
pass or fail. Takes a few minutes and needs no help.

    scripts/check.py [--no-previous] [--only NAME[,NAME]]

CHECK_BIN_DIR       build under test (default: <target>/release)
CHECK_PREVIOUS_DIR  the previous package's files (default: /usr/lib/cldux, else\n                    /usr/lib/cmux-linux, the package from before the rename)
CHECK_SERVER_BIN    cmux-tui to use (default: the previous package's)

Nothing of yours is touched: home, state, config, runtime folder, D-Bus
session and display are all private and removed afterwards.
"""
import argparse, hashlib, http.server, json, os, re, shutil, signal, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / "tests/fixtures/check"
SESSION = "check"
ID = "io.github.nay_heinhtet.Cldux"
APP_ID = f"{ID}.s_{SESSION}"
# The previous package may still have the old names.
OLD_APP_ID = f"com.cmuxterm.CmuxLinux.s_{SESSION}"
# Never run from the menu sweep: they end the app or reach outside the sandbox.
SKIP_ACTIONS = re.compile(r"quit|close|sleep|lock|update|logout|restart", re.I)
MARK = "check-history-7351"
DOCK = "cldux:dock"
OLD_DOCK = "cmux-linux:dock"


class Fail(Exception):
    pass


class Skip(Exception):
    pass


def expect(cond, what):
    if not cond:
        raise Fail(what)


def wait_for(what, probe, timeout=30.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = probe()
            if last:
                return last
        except (OSError, ValueError, KeyError) as e:
            last = e
        time.sleep(0.5)
    raise Fail(f"{what} (waited {timeout:.0f} s; last seen: {last!r})")


# ---- the sandbox ----

def ancestors():
    """This script and whatever started it, which cleanup must leave alone."""
    out, pid = set(), os.getpid()
    while pid > 1:
        out.add(pid)
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except OSError:
            break
    return out


def sandbox_processes(root, keep=()):
    """Processes started inside the sandbox, found by their environment."""
    want = f"XDG_RUNTIME_DIR={root}/run".encode()
    out, ours = {}, ancestors()
    for d in Path("/proc").iterdir():
        if not d.name.isdigit() or int(d.name) in ours:
            continue
        try:
            if want not in (d / "environ").read_bytes().split(b"\0"):
                continue
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
            comm = (d / "comm").read_text().strip()
        except OSError:
            continue
        if comm not in keep and cmd:
            out[int(d.name)] = cmd
    return out


HOST = ("kwin_wayland", "dbus-daemon", "dbus-run-sessio", "gdbus")


def old_named(bin_dir):
    """Whether this is a package from before the rename."""
    return not (bin_dir / "cldux-app").exists() and (bin_dir / "cmux-linux").exists()


def kill(pids):
    for p in pids:
        try:
            os.kill(p, signal.SIGKILL)
        except ProcessLookupError:
            pass


class Box:
    def __init__(self, root, bin_dir, previous_dir, server_bin):
        self.root = root
        self.display = None
        self.bin_dir, self.previous_dir, self.server_bin = bin_dir, previous_dir, server_bin
        self.app = None
        self.app_id = APP_ID
        self.log = self.root / "app.log"

    def env(self):
        return dict(os.environ)

    def start_display(self):
        self.display = subprocess.Popen(["kwin_wayland", "--virtual", "--socket", "wayland-check", "--width", "1600", "--height", "1000",
                          "--no-lockscreen"], env={k: v for k, v in self.env().items() if k != "WAYLAND_DISPLAY"},
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        wait_for("the hidden display did not start", lambda: (self.root / "run/wayland-check").exists(), 15)

    # -- the app --

    def start(self, bin_dir=None, server=None):
        self.spawn(bin_dir, server)
        self.wait_ready()

    def spawn(self, bin_dir=None, server=None):
        bin_dir = bin_dir or self.bin_dir
        env = self.env()
        env["CLDUX_SERVER_BIN"] = env["CMUX_LINUX_SERVER_BIN"] = str(server or self.server_bin)
        env["CHECK_REAL_SERVER"] = str(self.server_bin)
        old = old_named(bin_dir)
        self.app_id = OLD_APP_ID if old else APP_ID
        with open(self.log, "ab") as log:
            self.app = subprocess.Popen([str(bin_dir / ("cmux-linux" if old else "cldux-app")), "--session", SESSION],
                                        env=env, stdout=log, stderr=log, start_new_session=True)

    def cli(self, *args, bin_dir=None):
        bin_dir = bin_dir or self.bin_dir
        env = self.env()
        env["CLDUX_SERVER_BIN"] = env["CMUX_LINUX_SERVER_BIN"] = str(self.server_bin)
        r = subprocess.run([str(bin_dir / ("cmux" if old_named(bin_dir) else "cldux")), "--session", SESSION, *args],
                           env=env, capture_output=True, text=True, timeout=60)
        expect(r.returncode == 0, f"command {args} failed: {r.stderr}")
        return r.stdout

    def wait_ready(self):
        """Until the app answers on the bus and has had time to act on what it found."""
        wait_for("the app did not start", lambda: not self.alive() or self.action("test-action", "ready"), 60)
        time.sleep(6)

    def alive(self):
        return self.app is not None and self.app.poll() is None

    def kill_app(self):
        if self.app:
            self.app.kill()
            self.app.wait()

    def action(self, name, arg=None):
        param = "[]" if arg is None else "[<'%s'>]" % arg.replace("\\", "\\\\").replace("'", "\\'")
        return subprocess.run(["gdbus", "call", "--session", "--timeout", "10", "--dest", self.app_id,
                               "--object-path", "/" + self.app_id.replace(".", "/"),
                               "--method", "org.freedesktop.Application.ActivateAction", name, param, "{}"],
                              env=self.env(), capture_output=True).returncode == 0

    def test_action(self, cmd):
        return self.action("test-action", cmd)

    def reboot(self):
        """Ends everything of the session, as a power cut would."""
        self.kill_app()
        for _ in range(3):
            kill(sandbox_processes(self.root, keep=HOST))
            time.sleep(0.7)

    # -- the server --

    def call(self, cmd, **params):
        path = self.root / "run" / f"cmux-tui-{os.getuid()}" / f"{SESSION}.sock"
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(str(path))
            f = s.makefile("rw")
            f.write(json.dumps({"id": 1, "cmd": cmd, **params}) + "\n")
            f.flush()
            while True:
                r = json.loads(f.readline())
                if r.get("id") == 1:
                    expect(r.get("ok"), f"server command {cmd} failed: {r}")
                    return r.get("data") or {}

    def server_pid(self):
        out = subprocess.run([str(self.server_bin), "server", "status", "--session", SESSION], env=self.env(),
                             capture_output=True, text=True).stdout
        m = re.search(r"^pid\s+(\d+)", out, re.M)
        return int(m.group(1)) if m else None

    def workspaces(self):
        return [w for w in self.call("list-workspaces")["workspaces"] if w.get("name") not in (DOCK, OLD_DOCK)]

    def docks(self):
        """The live Dock shells."""
        return [t for w in self.call("list-workspaces")["workspaces"] if w.get("name") in (DOCK, OLD_DOCK)
                for s in w["screens"] for p in s["panes"] for t in p["tabs"] if not t.get("dead")]

    def running(self, command):
        return sorted(p for p, c in sandbox_processes(self.root).items() if c == command)

    def tabs(self):
        return [t for w in self.workspaces() for s in w["screens"] for p in s["panes"] for t in p["tabs"]]

    def screen(self, surface):
        return self.call("read-screen", surface=surface).get("text", "")

    def layout(self):
        """What a person would see: splits, and each tab's kind and folder."""
        def shape(node, panes):
            if "pane" in node:
                return panes[node["pane"]]
            return [node.get("dir"), shape(node["a"], panes), shape(node["b"], panes)]

        def folder(t):
            if t.get("kind") == "browser":
                return ["browser", t.get("url")]
            info = self.call("process-info", surface=t["surface"])
            return ["terminal", info.get("foreground_cwd") or info.get("cwd")]

        out = []
        for w in self.workspaces():
            for s in w["screens"]:
                panes = {p["id"]: [folder(t) for t in p["tabs"]] for p in s["panes"]}
                out.append(shape(s["layout"], panes))
        return out

    def programs(self):
        return sorted(p for p, c in sandbox_processes(self.root).items() if c.startswith("sleep 7351"))

    def surface_showing(self, text):
        for t in self.tabs():
            if t.get("kind") != "browser" and text in self.screen(t["surface"]):
                return t["surface"]
        return None

    def cleanup(self):
        self.kill_app()
        for _ in range(3):
            kill(sandbox_processes(self.root))
            time.sleep(0.5)
        if self.display:  # its environment can't be read, so end it by handle
            self.display.kill()
            self.display.wait()
        shutil.rmtree(self.root, ignore_errors=True)


def sandbox_env(root):
    """A home, state, config, runtime folder and PATH of the check's own."""
    home = root / "home"
    for d in ("home/proj-a", "home/proj-b", "run", "bin"):
        (root / d).mkdir(parents=True)
    os.chmod(root / "run", 0o700)
    for f in ("claude", "codex", "xdg-open"):
        os.symlink(FIXTURES / f, root / "bin" / f)
    e = {k: v for k, v in os.environ.items() if not re.match(r"CLAUDE|ANTHROPIC|CMUX|CLDUX|XDG_|WAYLAND|DISPLAY|DBUS_", k)}
    e.update(HOME=str(home), XDG_RUNTIME_DIR=str(root / "run"), XDG_STATE_HOME=str(home / "state"),
             XDG_CONFIG_HOME=str(home / "config"), XDG_DATA_HOME=str(home / "data"), XDG_CACHE_HOME=str(home / "cache"),
             SHELL="/bin/bash", BROWSER="true", PATH=f"{root / 'bin'}:{e['PATH']}", WAYLAND_DISPLAY="wayland-check",
             CLDUX_NO_ONBOARDING="1", CMUX_LINUX_NO_ONBOARDING="1", CHECK_ROOT=str(root))
    return e


# ---- the checks, in the order they build on each other ----

def setup(box, bin_dir=None):
    """Two panes in two folders: a program and history in one, a chat in the other."""
    home = box.root / "home"
    box.start(bin_dir)
    first = wait_for("the app opened no terminal", lambda: [t for t in box.tabs()], 60)[0]["surface"]
    box.call("send", surface=first, text=f"cd {home}/proj-a && echo {MARK} && sleep 7351\n")
    pane = box.workspaces()[0]["screens"][0]["panes"][0]["id"]
    second = box.call("split", pane=pane, dir="right")["surface"]
    box.call("send", surface=second, text=f"cd {home}/proj-b && claude\n")
    wait_for("the fake chat did not start", lambda: "lighthouse" in box.screen(second), 30)
    box.sid = re.search(r"New session (\S+)", box.screen(second)).group(1)
    wait_for("the program did not start", lambda: len(box.programs()) == 1)
    time.sleep(25)  # one periodic save of layouts and history
    box.wanted = box.layout()
    expect(len(box.wanted) == 1 and box.wanted[0][0] == "right", f"setup layout is wrong: {box.wanted}")


def same_layout(box, when, timeout=40):
    def probe():
        got = box.layout()
        return got == box.wanted or (_ for _ in ()).throw(ValueError(f"layout is {got}, wanted {box.wanted}"))
    wait_for(f"the layout did not come back {when}", probe, timeout)


def kill_app(box):
    before = box.programs()
    box.kill_app()
    box.start()
    same_layout(box, "after the app was killed")
    expect(box.programs() == before, f"running programs changed: {before} -> {box.programs()}")


def kill_server(box):
    before = box.programs()
    kill([box.server_pid()])
    try:
        wait_for("server back", box.server_pid, 15)
    except Fail:
        box.kill_app()
        box.start()
    same_layout(box, "after the server was killed")
    expect(box.programs() == before, f"running programs changed: {before} -> {box.programs()}")


def rebooted(box):
    """The chat's offer and the history after a rebuild; returns the offer's surface."""
    same_layout(box, "after a reboot", 60)
    wait_for("the history did not come back", lambda: box.surface_showing(MARK), 20)
    return wait_for("no offer to resume the chat", lambda: box.surface_showing("Press Enter to resume"), 20)


def fake_reboot(box):
    box.reboot()
    box.start()
    offer = rebooted(box)
    expect("Resumed session" not in box.screen(offer), "the chat resumed by itself")
    time.sleep(25)
    box.reboot()  # an offer nobody answered must survive another reboot
    box.start()
    offer = rebooted(box)
    box.call("send", surface=offer, text="\r")
    try:
        wait_for("Enter did not resume the chat", lambda: f"Resumed session {box.sid}" in box.screen(offer), 20)
    except Fail as e:
        raise Fail(f"{e}\n{box.screen(offer)}")
    time.sleep(25)


def codex_resume(box):
    box.call("new-workspace")
    time.sleep(3)
    surface = box.tabs()[-1]["surface"]
    box.call("send", surface=surface, text=f"cd {box.root}/home/proj-a && codex\n")
    wait_for("the fake Codex chat did not start", lambda: "lighthouse" in box.screen(surface), 30)
    sid = re.search(r"New session (\S+)", box.screen(surface)).group(1)
    time.sleep(25)  # one periodic save
    box.reboot()
    box.start()
    offer = wait_for("no offer to resume the Codex chat", lambda: box.surface_showing("resume this Codex chat"), 60)
    box.call("send", surface=offer, text="\r")
    wait_for("Enter did not resume the Codex chat", lambda: f"Resumed session {sid}" in box.screen(offer), 20)


def late_server(box):
    box.reboot()
    box.start(server=FIXTURES / "slow-server")
    same_layout(box, "when the server started 25 s late", 90)
    time.sleep(25)


def wiped_state(box):
    box.kill_app()
    box.start()  # a fresh run backs up at its first save
    same_layout(box, "before wiping")
    time.sleep(25)
    box.kill_app()
    state = box.root / "home/state/cldux"
    expect(list((state / "backups" / SESSION).glob("2*")), "no backup was written")
    windows = json.loads((state / "windows.json").read_text())["sessions"][SESSION]
    for subject in ["synced"] + [w["id"] for w in windows]:
        box.call("put-frontend-projection", frontend="cldux", scope="personal" if subject != "synced" else "shared",
                 subject_key=subject, schema_version=1, projection={}, origin="check", mutation_id=f"wipe-{subject}-{time.time()}")
    box.reboot()
    box.start()
    same_layout(box, "from the backup after the saved state was wiped", 60)
    time.sleep(25)


def previous_package(box):
    if old_named(box.previous_dir):
        raise Skip("the previous package has the old names and its own data; data_carry_over covers going back")
    expect((box.previous_dir / "cldux-app").exists(),
           f"no previous package in {box.previous_dir}; pass --no-previous once if there is none")
    box.reboot()
    box.start(bin_dir=box.previous_dir)
    same_layout(box, "in the previous package", 60)
    box.kill_app()
    box.start()


def open_dock(box, window=0, count=1):
    box.test_action(f"@{window} action switchRightSidebarToDock")
    return wait_for("no Dock shell appeared", lambda: len(box.docks()) == count and box.docks(), 20)


def dock_survives(box):
    surface = open_dock(box)[0]["surface"]
    time.sleep(2)
    box.call("send", surface=surface, text="sleep 7352\n")
    before = wait_for("the Dock program did not start", lambda: box.running("sleep 7352"))
    box.kill_app()
    box.start()
    open_dock(box)
    expect(box.running("sleep 7352") == before, "the Dock program did not survive killing the app")
    expect(box.docks()[0]["surface"] == surface, "the app opened another Dock shell instead of its own")
    box.reboot()
    box.start()
    open_dock(box)
    expect(not box.running("sleep 7352"), "the Dock program is still there after a reboot")
    same_layout(box, "with a Dock shell, after a reboot", 60)


def window_close_asks(box):
    box.test_action("action newWindow")
    time.sleep(4)
    first = {t["surface"] for t in open_dock(box)}
    second = [t for t in open_dock(box, window=1, count=2) if t["surface"] not in first][0]["surface"]
    time.sleep(2)
    box.call("send", surface=second, text="sleep 7353\n")
    wait_for("the second Dock program did not start", lambda: box.running("sleep 7353"))
    box.test_action("@1 action closeWindow")
    time.sleep(3)
    expect(box.running("sleep 7353") and len(box.docks()) == 2, "closing a window ended its Dock program without asking")
    box.test_action("dialog cancel")
    time.sleep(1)
    expect(box.running("sleep 7353"), "Cancel still ended the Dock program")
    box.test_action("@1 action closeWindow")
    time.sleep(2)
    box.test_action("dialog close")
    wait_for("Close did not end the Dock shell", lambda: not box.running("sleep 7353") and len(box.docks()) == 1, 20)


def quit_asks(box):
    same_layout(box, "before the quit check", 60)
    # A chat of its own: earlier checks may have left only old output behind.
    pane = box.workspaces()[0]["screens"][0]["panes"][0]["id"]
    chat = box.call("new-tab", pane=pane)["surface"]
    time.sleep(2)
    box.call("send", surface=chat, text="claude\n")
    wait_for("the fake chat did not start", lambda: "lighthouse" in box.screen(chat), 30)
    box.call("send", surface=chat, text="busy\n")
    time.sleep(8)  # let the app see the agent working
    expect(box.action("quit"), "the app did not take the Quit action")
    time.sleep(4)
    expect(box.alive(), "Quit ended the app without asking while an agent was busy")
    box.test_action("dialog cancel")


def processes_after_quit(box):
    box.action("quit")
    time.sleep(2)
    box.test_action("dialog quit")
    wait_for("the app did not quit", lambda: not box.alive(), 20)
    time.sleep(5)
    left = sandbox_processes(box.root, keep=HOST)
    expect(not left, "still running after Quit:\n" + "\n".join(f"    {p} {c[:120]}" for p, c in left.items()))


def menu_actions(box):
    names = sorted(set(re.findall(r'action: "(\w+)"', (REPO / "crates/core/src/shortcuts_table.rs").read_text())))
    expect(names, "found no menu actions to try")
    if not box.alive():
        box.start()
        wait_for("the app did not start", box.tabs, 60)
    crashed = []
    for name in [n for n in names if not SKIP_ACTIONS.search(n)]:
        box.test_action(f"action {name}")
        time.sleep(0.3)
        box.test_action("dialog cancel")
        if not box.alive():
            crashed.append(name)
            box.start()
            wait_for("the app did not restart", box.tabs, 60)
    expect(not crashed, f"the app crashed on: {', '.join(crashed)}")


# ---- the rename: data carried over from the old names ----

class Site(http.server.BaseHTTPRequestHandler):
    """/set stores a login cookie; /home records the cookie each visit sends."""
    seen = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/set":
            self.send_response(302)
            self.send_header("Set-Cookie", "session=carried; Max-Age=86400; Path=/")
            self.send_header("Location", "/home")
            self.end_headers()
            return
        if self.path == "/home":
            self.seen.append(self.headers.get("Cookie", ""))
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<title>check</title>home")


def snapshot(*folders):
    """Every file under the folders, by content."""
    out = {}
    for folder in folders:
        for f in sorted(folder.rglob("*")):
            if f.is_file() and not f.is_symlink():
                out[str(f)] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def record(box, frontend, subject, scope="shared"):
    return box.call("get-frontend-projection", frontend=frontend, scope=scope, subject_key=subject).get("projection")


def refused(box, why, untouched=False):
    """The new app must say why, and copy nothing it marks as done."""
    marker = box.root / "home/state/cldux/carried-session-check"
    box.log.write_bytes(b"")
    box.spawn()
    try:
        wait_for(f"the app did not say that {why!r}", lambda: why in box.log.read_text(errors="replace"), 40)
        time.sleep(3)
        expect(not marker.exists(), "the carry-over was marked done")
        expect(not untouched or not (box.root / "home/state/cldux").exists(), "data was copied all the same")
    finally:
        box.kill_app()


def data_carry_over(box):
    old = box.previous_dir
    if (old / "cldux-app").exists():
        raise Skip("the previous package already has the new names")
    expect(old_named(old), f"no previous package in {old}")
    home = box.root / "home"
    settings = home / "config/cmux/config.toml"
    settings.parent.mkdir(parents=True)
    settings.write_text("[notifications]\nsound = false\n")
    (home / "config/cmux/cmux.json").write_text("{}\n")
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{web.server_port}"

    # The old package makes a Layout, a login, a named layout, a canvas and a Dock shell.
    setup(box, old)
    pane = box.workspaces()[0]["screens"][0]["panes"][0]["id"]
    box.call("new-browser-tab", url=f"{url}/set", pane=pane)
    wait_for("the old app's browser did not log in", lambda: any("carried" in c for c in Site.seen), 60)
    box.test_action("layout-save checkname")
    box.cli("canvas", "mode", "canvas", bin_dir=old)
    box.cli("chief", "memory", "add", "likes tea", bin_dir=old)
    state = home / "state/cmux-linux"
    (state / "trusted-commands.json").write_text('["check-trusted"]')
    surface = open_dock(box)[0]["surface"]
    time.sleep(2)
    box.call("send", surface=surface, text="sleep 7352\n")
    dock_program = wait_for("the Dock program did not start", lambda: box.running("sleep 7352"))
    time.sleep(40)  # a periodic save, and the browser writing its cookies out
    box.wanted = box.layout()

    old_app = box.app
    box.app = None
    try:
        refused(box, "is still running", untouched=True)
    finally:
        box.app = old_app
        box.app_id = OLD_APP_ID

    # The package is swapped while the server and its programs live on.
    box.kill_app()
    time.sleep(3)
    programs = box.programs()
    saved = {s: record(box, "cmux-linux", s) for s in ("canvas", "layout-templates")}
    expect(all(saved.values()), f"the old package stored nothing to carry: {saved}")
    old_folders = (home / "config/cmux", state, home / "data/cmux-linux")
    before = snapshot(*old_folders)

    blocked = next((state / "scrollback").rglob("*.ansi"))
    blocked.chmod(0)
    try:
        refused(box, "could not be copied")
    finally:
        blocked.chmod(0o600)

    Site.seen.clear()
    box.start()
    same_layout(box, "in Cldux")
    expect(box.programs() == programs, f"running programs changed: {programs} -> {box.programs()}")
    wait_for("the login did not carry over", lambda: any("carried" in c for c in Site.seen), 60)
    expect(box.docks()[0]["surface"] == surface and box.running("sleep 7352") == dock_program,
           "the Dock shell did not carry over")
    names = [w.get("name") for w in box.call("list-workspaces")["workspaces"]]
    expect(DOCK in names and OLD_DOCK not in names, f"the Dock workspace was not renamed: {names}")
    for subject, value in saved.items():
        expect(record(box, "cldux", subject) == value, f"the {subject} record did not carry over")
        expect(record(box, "cmux-linux", subject) == value, f"the old {subject} record was changed")
    new_settings = home / "config/cldux/config.toml"
    expect(new_settings.read_text() == settings.read_text(), "the settings did not carry over")
    expect("check-trusted" in (home / "state/cldux/trusted-commands.json").read_text(), "trusted commands were lost")
    expect("likes tea" in box.cli("chief", "memory", "list"), "Chief's memory was lost")
    expect(snapshot(*old_folders) == before, "files of the old package were changed")

    box.reboot()
    box.start()
    rebooted(box)  # the layout, the history and the offer to resume the chat

    # A second start does not copy again.
    box.kill_app()
    settings.write_text("[notifications]\nsound = true\n")
    box.start()
    expect("false" in new_settings.read_text(), "a second start copied the old data again")

    box.reboot()
    box.start(old)
    same_layout(box, "back in the old package", 60)
    web.shutdown()


# ---- the rename: what the package installs ----

def names(bin_dir, server, work):
    """Packages the build and looks at what would be installed."""
    pkg = Path(tempfile.mkdtemp(prefix="check-pkg-", dir=work))
    # package() works in makepkg's $srcdir: stand one up from the tree and the build.
    src = Path(tempfile.mkdtemp(prefix="check-src-", dir=work))
    try:
        (src / "cldux/target").mkdir(parents=True)
        for f in ("packaging", "crates", "resources", "LICENSE", "NOTICE"):
            (src / "cldux" / f).symlink_to(REPO / f)
        (src / "cldux/target/release").symlink_to(bin_dir)
        (src / "cmux/cmux-tui/target/release").mkdir(parents=True)
        (src / "cmux/cmux-tui/target/release/cmux-tui").symlink_to(server)
        # Licence texts that only the real sources have.
        zig = "cmux/ghostty/zig-pkg/"
        hwy = zig + "N-V-__8AAGmZhABbsPJLfbqrh6JTHsXhY6qCaLAQyx25e0XE/"
        for f in ("cmux/cmux-tui/ATTRIBUTIONS.md", "cmux/ghostty/LICENSE", "LICENSES.rust.txt",
                  hwy + "LICENSE", hwy + "LICENSE-BSD3", zig + "uucode-x/LICENSE.md", zig + "itijah-x/LICENSE"):
            (src / f).parent.mkdir(parents=True, exist_ok=True)
            (src / f).touch()
        env = dict(os.environ, pkgdir=str(pkg), srcdir=str(src), BUILT=str(bin_dir))
        # The build copied the whole CEF distribution beside the binaries.
        script = """source "$1"
            mkdir -p "$srcdir/cef-cache/$_cefver"
            ln -s "$BUILT" "$srcdir/cef-cache/$_cefver/cef_linux_x86_64"
            package
            echo conflicts="${conflicts[*]}" """
        r = subprocess.run(["bash", "-ec", script, "bash", str(REPO / "packaging/arch/PKGBUILD")],
                           env=env, capture_output=True, text=True)
        expect(r.returncode == 0, f"packaging failed: {r.stderr}")
        setuid = [str(f.relative_to(pkg)) for f in pkg.rglob("*") if not f.is_symlink() and f.stat().st_mode & 0o6000]
        expect(not setuid and not (pkg / "usr/lib/cldux/chrome-sandbox").exists(), f"setuid files or a sandbox helper: {setuid}")
        expect((pkg / "usr/share/cldux/themes/Dracula").is_file(), "the terminal themes are not installed")
        commands = sorted(f.name for f in (pkg / "usr/bin").iterdir())
        expect(commands == ["cldux"], f"the package installs these commands: {commands}")
        entries = sorted(f.name for f in (pkg / "usr/share/applications").iterdir())
        expect(entries == [f"{ID}.desktop"], f"the package installs these launcher entries: {entries}")
        text = (pkg / "usr/share/applications" / entries[0]).read_text()
        expect("x-scheme-handler" not in text, "the launcher entry registers a link handler")
        expect("cmux-linux" in r.stdout.split("conflicts=")[-1].split(), "the package does not conflict with cmux-linux")
        v = subprocess.run([str(pkg / "usr/bin/cldux"), "version"], capture_output=True, text=True)
        expect(v.stdout.startswith("cldux "), f"the installed command does not run: {v.stdout}{v.stderr}")
    finally:
        shutil.rmtree(pkg, ignore_errors=True)
        shutil.rmtree(src, ignore_errors=True)


CARRY = [data_carry_over]
BLOCKING = [kill_app, kill_server, fake_reboot, late_server, wiped_state, previous_package, dock_survives,
            window_close_asks, quit_asks, codex_resume]
WARNING = [processes_after_quit, menu_actions]


def target_dir():
    out = subprocess.run(["cargo", "metadata", "--no-deps", "--format-version", "1"], cwd=REPO,
                         capture_output=True, text=True, check=True).stdout
    return Path(json.loads(out)["target_directory"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-previous", action="store_true", help="skip the previous-package checks (first release only)")
    ap.add_argument("--only", help="run only these checks (comma separated); not a full pass")
    args = ap.parse_args()
    only = set(args.only.split(",")) if args.only else None
    known = {"unit_tests", "names", *(f.__name__ for f in CARRY + BLOCKING + WARNING)}
    if only and only - known:
        ap.error(f"unknown check: {', '.join(only - known)}; known: {', '.join(sorted(known))}")
    if os.environ.get("CHECK_ROOT"):
        return sandboxed(args, only)

    target = target_dir()
    # The build paths are worked out with the real home, before it is hidden.
    bin_dir = Path(os.environ.get("CHECK_BIN_DIR") or target / "release").resolve()
    previous = os.environ.get("CHECK_PREVIOUS_DIR") or next(
        (d for d in ("/usr/lib/cldux", "/usr/lib/cmux-linux") if Path(d).is_dir()), "/usr/lib/cldux")
    server = Path(os.environ.get("CHECK_SERVER_BIN") or Path(previous) / "cmux-tui")
    for f in (bin_dir / "cldux-app", bin_dir / "cldux", server):
        if not f.exists():
            print(f"FAIL  missing {f}; build first (cargo build --release)")
            return 1

    failed = []
    if not only or "unit_tests" in only:
        r = subprocess.run(["cargo", "test", "--quiet"], cwd=REPO)
        print(("PASS" if r.returncode == 0 else "FAIL") + "  unit_tests", flush=True)
        failed += [] if r.returncode == 0 else ["unit_tests"]
    if not only or "names" in only:
        try:
            names(bin_dir, server, bin_dir.parent)
            print("PASS  names", flush=True)
        except Fail as e:
            failed.append("names")
            print(f"FAIL  names: {e}", flush=True)

    warnings = []
    for suite, checks in (("carry", CARRY), ("main", BLOCKING + WARNING)):
        if only and not only & {f.__name__ for f in checks}:
            continue
        if suite == "carry" and args.no_previous:
            continue
        # Each suite has a home of its own, on a D-Bus session of its own.
        root = Path(tempfile.mkdtemp(prefix="cldux-check-"))
        env = sandbox_env(root)
        env.update(CHECK_SUITE=suite, CHECK_BIN_DIR=str(bin_dir), CHECK_PREVIOUS_DIR=previous,
                   CHECK_SERVER_BIN=str(server))
        child = subprocess.Popen(["dbus-run-session", f"--config-file={FIXTURES / 'dbus.conf'}", "--",
                                  sys.executable, __file__, *sys.argv[1:]], env=env)
        try:
            child.wait()
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait()
        try:
            result = json.loads((bin_dir.parent / f"check-{suite}.json").read_text())
            (bin_dir.parent / f"check-{suite}.json").unlink()
        except (OSError, ValueError):
            result = {"failed": [f"{suite} suite did not finish"], "warnings": []}
        failed += result["failed"]
        warnings += result["warnings"]
        shutil.rmtree(root, ignore_errors=True)

    print(f"\nwarnings: {', '.join(warnings) or 'none'}")
    if failed:
        print(f"RESULT: FAIL ({', '.join(failed)})")
        return 1
    print("RESULT: PASS" + (" (partial run)" if only or args.no_previous else ""))
    return 0


def sandboxed(args, only):
    suite = os.environ["CHECK_SUITE"]
    root = Path(os.environ["CHECK_ROOT"])
    bin_dir = Path(os.environ["CHECK_BIN_DIR"])
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    failed, warnings = [], []
    box = Box(root, bin_dir, Path(os.environ["CHECK_PREVIOUS_DIR"]), Path(os.environ["CHECK_SERVER_BIN"]))
    try:
        box.start_display()
        if suite == "main":
            setup(box)
        for check in CARRY if suite == "carry" else BLOCKING + WARNING:
            name = check.__name__
            if (only and name not in only) or (args.no_previous and check is previous_package):
                continue
            began = time.time()
            try:
                if suite == "main" and not box.alive() and check not in WARNING:
                    box.start()
                check(box)
                print(f"PASS  {name}  ({time.time() - began:.0f} s)", flush=True)
            except Skip as e:
                print(f"SKIP  {name}: {e}", flush=True)
            except Fail as e:
                (warnings if check in WARNING else failed).append(name)
                print(f"{'WARN' if check in WARNING else 'FAIL'}  {name}: {e}", flush=True)
    except Fail as e:
        failed.append("setup")
        print(f"FAIL  setup: {e}")
    finally:
        if failed:
            print("--- last lines of the app log ---")
            print("\n".join(box.log.read_text(errors="replace").splitlines()[-25:]) if box.log.exists() else "(none)")
        box.cleanup()
    (bin_dir.parent / f"check-{suite}.json").write_text(json.dumps({"failed": failed, "warnings": warnings}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
