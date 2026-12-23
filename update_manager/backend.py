"""Checking for, installing and rolling back system updates.

A check never touches the real configuration: the flake is copied to a staging
directory in ~/.cache, its inputs are updated there, and the new system is
built as the user (through the nix daemon). Installing then only needs root to
switch to that already-built system, and the new flake.lock is copied back and
committed. What you saw in the list is exactly what gets installed.
"""

import datetime
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time

from gi.repository import GLib, GObject

CACHE = os.path.join(GLib.get_user_cache_dir(), "update-manager")
STAGE = os.path.join(CACHE, "stage")
RESULT = os.path.join(CACHE, "system")  # GC root of the staged system
STATE = os.path.join(CACHE, "state.json")
PROFILE_DIR = "/nix/var/nix/profiles"
HELPER = os.environ.get("UPDATE_MANAGER_HELPER", "update-manager-helper")
PKEXEC = "/run/wrappers/bin/pkexec" if os.path.exists("/run/wrappers/bin/pkexec") else "pkexec"

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
STORE_NAME = re.compile(r"/nix/store/[a-z0-9]{32}-([^'\s]+)")
DIFF_LINE = re.compile(r"^(?P<name>[^:]+): (?P<rest>.*?)(?:,? ?(?P<size>[+-]\d+(?:\.\d+)? [KMGT]iB))?$")


RETRY = 10 * 60  # first wait after a failed fetch; doubles each time, up to the check interval


class JobError(Exception):
    def __init__(self, message, title="Something Went Wrong", temporary=False):
        super().__init__(message)
        self.title = title
        self.temporary = temporary  # likely to go away by itself, e.g. offline


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------- helpers

def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def tracked_files(flake):
    """The files a flake build sees: tracked files for a git repo, else all."""
    if os.path.isdir(os.path.join(flake, ".git")):
        out = subprocess.run(["git", "-C", flake, "ls-files", "-z"], capture_output=True, check=True).stdout
        files = {f for f in out.decode().split("\0") if f}
        # flake.lock is used even when it is untracked (or ignored)
        if os.path.exists(os.path.join(flake, "flake.lock")):
            files.add("flake.lock")
        return sorted(files)
    files = []
    for root, dirs, names in os.walk(flake):
        dirs[:] = [d for d in dirs if d != ".git" and not d.startswith("result")]
        files += [os.path.relpath(os.path.join(root, n), flake) for n in names if not n.startswith("result")]
    return sorted(files)


def _is_tracked(repo, name):
    if not os.path.isdir(os.path.join(repo, ".git")):
        return False
    return subprocess.run(["git", "-C", repo, "ls-files", "--error-unmatch", "--", name],
                          capture_output=True).returncode == 0


def fingerprint(flake, files):
    """Hash of the configuration, flake.lock excluded."""
    h = hashlib.sha256()
    for name in files:
        if name == "flake.lock":
            continue
        path = os.path.join(flake, name)
        h.update(name.encode() + b"\0")
        try:
            if os.path.islink(path):
                h.update(os.readlink(path).encode())
            else:
                with open(path, "rb") as f:
                    h.update(f.read())
        except OSError:
            h.update(b"\0missing")
        h.update(b"\0")
    return h.hexdigest()


def root_inputs(lock):
    nodes = lock.get("nodes", {})
    root = nodes.get(lock.get("root", "root"), {})
    return {name: nodes.get(ref, {}) for name, ref in root.get("inputs", {}).items() if isinstance(ref, str)}


def read_inputs(flake):
    """Names of the flake's own inputs (ones that are not just follows)."""
    text = _read(os.path.join(flake, "flake.lock"))
    try:
        return sorted(root_inputs(json.loads(text))) if text else []
    except ValueError:
        return []


def _compare_url(node, old_rev, new_rev):
    locked = node.get("locked", {})
    if locked.get("type") == "github" and old_rev and new_rev:
        return f"https://github.com/{locked['owner']}/{locked['repo']}/compare/{old_rev[:12]}...{new_rev[:12]}"
    if locked.get("type") == "gitlab" and old_rev and new_rev:
        return f"https://gitlab.com/{locked['owner']}/{locked['repo']}/-/compare/{old_rev}...{new_rev}"
    return None


def input_changes(old, new):
    before, after = root_inputs(old), root_inputs(new)
    changes = []
    for name, node in sorted(after.items()):
        a = before.get(name, {}).get("locked", {})
        b = node.get("locked", {})
        if a.get("narHash") == b.get("narHash"):
            continue
        original = node.get("original", {})
        changes.append({
            "name": name,
            "ref": original.get("ref") or original.get("rev", "")[:7] or "",
            "old_rev": a.get("rev", ""),
            "new_rev": b.get("rev", ""),
            "old_date": a.get("lastModified"),
            "new_date": b.get("lastModified"),
            "url": _compare_url(node, a.get("rev"), b.get("rev")),
        })
    return changes


def parse_diff(text):
    """Parse `nix store diff-closures` into updated / added / removed / rebuilt."""
    out = {"updated": [], "added": [], "removed": [], "rebuilt": 0}
    for raw in text.splitlines():
        m = DIFF_LINE.match(ANSI.sub("", raw).strip())
        if not m:
            continue
        rest = m["rest"].strip().rstrip(",")
        if "→" not in rest:
            out["rebuilt"] += 1
            continue
        old, new = (v.strip().replace("ε", "") for v in rest.split("→", 1))
        entry = {"name": m["name"].strip(), "old": old, "new": new, "size": m["size"] or ""}
        if old == "∅":
            out["added"].append(entry)
        elif new == "∅":
            out["removed"].append(entry)
        else:
            out["updated"].append(entry)
    for key in ("updated", "added", "removed"):
        out[key].sort(key=lambda e: e["name"].lower())
    return out


def kernel_of(system):
    """'6.18.68' from <system>/kernel → /nix/store/…-linux-6.18.68/bzImage"""
    try:
        name = os.path.basename(os.path.dirname(os.path.realpath(os.path.join(system, "kernel"))))
    except OSError:
        return ""
    m = re.search(r"-linux-(.+)$", name)
    return m.group(1) if m else ""


def boot_files(system):
    return [os.path.realpath(os.path.join(system, n)) for n in ("kernel", "initrd", "kernel-modules")]


def restart_pending():
    """The running system has a different kernel/initrd than the booted one."""
    try:
        return boot_files("/run/current-system") != boot_files("/run/booted-system")
    except OSError:
        return False


def generations():
    try:
        current = os.readlink(os.path.join(PROFILE_DIR, "system"))
        names = os.listdir(PROFILE_DIR)
    except OSError:
        return []
    running = os.path.realpath("/run/current-system")
    booted = os.path.realpath("/run/booted-system")
    gens = []
    for entry in names:
        m = re.fullmatch(r"system-(\d+)-link", entry)
        if not m:
            continue
        link = os.path.join(PROFILE_DIR, entry)
        target = os.path.realpath(link)
        try:
            date = os.lstat(link).st_mtime
        except OSError:
            continue
        gens.append({
            "number": int(m.group(1)),
            "date": date,
            "version": (_read(os.path.join(target, "nixos-version")) or "").strip(),
            "kernel": kernel_of(target),
            "default": entry == current,
            "running": target == running,
            "booted": target == booted,
        })
    gens.sort(key=lambda g: g["number"], reverse=True)
    return gens


def format_time(ts):
    if not ts:
        return "never"
    dt = datetime.datetime.fromtimestamp(ts)
    today = datetime.date.today()
    if dt.date() == today:
        return f"today at {dt:%H:%M}"
    if dt.date() == today - datetime.timedelta(days=1):
        return f"yesterday at {dt:%H:%M}"
    if dt.year == today.year:
        return f"{dt:%b} {dt.day}"
    return f"{dt:%b} {dt.day}, {dt.year}"


def pretty_line(line):
    """Turn a line of nix output into something readable for the progress label."""
    if line.startswith("copying path"):
        m = STORE_NAME.search(line)
        return f"Downloading {m.group(1)}" if m else "Downloading"
    if line.startswith("building '"):
        m = STORE_NAME.search(line)
        return f"Building {m.group(1).removesuffix('.drv')}" if m else "Building"
    return STORE_NAME.sub(lambda m: m.group(1), line)


# ---------------------------------------------------------------- the updater

class Updater(GObject.Object):
    """One job at a time (check, install or rollback), run in a thread."""

    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "progress": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # job name, succeeded, message
        "finished": (GObject.SignalFlags.RUN_FIRST, None, (str, bool, str)),
    }

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.job = None          # "check" | "install" | "rollback" | None
        self.phase = ""
        self.detail = ""
        self.error = None        # JobError of the last failed job
        self.log = []
        self._proc = None
        self._cancelled = False
        self._seen = None        # configuration at the last look, see _settled
        self.state = self._load_state()

    # ---- state

    def _load_state(self):
        try:
            state = json.loads(_read(STATE) or "{}")
        except ValueError:
            state = {}
        update = state.get("update")
        if update and not self._still_valid(update):
            state.pop("update")
            state["stale"] = True
        return state

    def _save_state(self):
        os.makedirs(CACHE, exist_ok=True)
        with open(STATE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(self.state, f)
        os.replace(STATE + ".tmp", STATE)

    def _still_valid(self, update):
        """The staged update still applies to the configuration as it is now."""
        flake = update["flake"]
        if _read(os.path.join(flake, "flake.lock")) != update["old_lock"]:
            return False
        if not os.path.exists(update["system"]):
            return False
        try:
            return fingerprint(flake, tracked_files(flake)) == update["fingerprint"]
        except (OSError, subprocess.CalledProcessError):
            return False

    @property
    def busy(self):
        return self.job is not None

    @property
    def update(self):
        """The available update, or None."""
        return self.state.get("update")

    @property
    def last_checked(self):
        return self.state.get("checked", 0)

    @property
    def stale(self):
        """An update was dropped because the configuration changed after the check."""
        return bool(self.state.get("stale"))

    def _drop_stale(self):
        self.state.pop("update", None)
        self.state["stale"] = True
        self._save_state()

    def verify(self):
        """Drops the available update if the configuration changed since the check."""
        if self.busy or not self.update or self._still_valid(self.update):
            return
        self._drop_stale()
        self.emit("changed")

    # ---- when to check by itself

    def _interval(self):
        return self.settings.get("interval_hours") * 3600

    def _settled(self):
        """The configuration is the same as at the last look: nobody is editing it right now."""
        flake = self.settings.flake
        try:
            now = (fingerprint(flake, tracked_files(flake)), _read(os.path.join(flake, "flake.lock")))
        except (OSError, subprocess.CalledProcessError):
            return False
        settled, self._seen = now == self._seen, now
        return settled

    def check_due(self):
        """Whether an automatic check should run now."""
        now = time.time()
        # (a wait longer than the interval means the clock was changed: ignore it)
        if 0 < self.state.get("retry_at", 0) - now <= self._interval():
            return False
        if self.stale and self._settled():
            return True
        return now - self.last_checked >= self._interval()

    def _check_failed(self, error):
        """Plans the next automatic check; without this it would run again at every tick.

        Only a temporary problem is retried sooner than usual. A system that does
        not build would just be built again, and a cancelled check was not wanted.
        """
        wait = self._interval()
        if error and error.temporary:
            failures = self.state.get("failures", 0) + 1
            self.state["failures"] = failures
            wait = min(wait, RETRY * 2 ** min(failures - 1, 10))
        self.state["retry_at"] = time.time() + wait
        self._save_state()

    # ---- running jobs

    def _start(self, job, phase, fn):
        if self.busy:
            return False
        self.job, self.phase, self.detail = job, phase, ""
        self.error, self.log, self._cancelled = None, [], False
        self.emit("changed")

        def work():
            try:
                message = fn() or ""
                outcome = (True, message, None)
            except Cancelled:
                outcome = (False, "", None)
            except JobError as e:
                outcome = (False, str(e), e)
            except Exception as e:  # noqa: BLE001 - shown to the user
                outcome = (False, str(e), JobError(str(e)))
            GLib.idle_add(self._finish, job, *outcome)

        threading.Thread(target=work, daemon=True).start()
        return True

    def _finish(self, job, ok, message, error):
        self.job = None
        self.error = error
        if job == "check" and not ok:
            self._check_failed(error)
        self.emit("changed")
        self.emit("finished", job, ok, message)
        return False

    def cancel(self):
        """Stop a check. Installs are not cancellable once the switch starts."""
        if self.job != "check":
            return
        self._cancelled = True
        if self._proc and self._proc.poll() is None:
            try:
                os.killpg(self._proc.pid, signal.SIGTERM)
            except OSError:
                pass

    def dismiss_error(self):
        self.error = None
        self.emit("changed")

    def _phase(self, phase, detail=""):
        if self._cancelled:
            raise Cancelled()

        def apply():
            self.phase, self.detail = phase, detail
            self.emit("progress")
        GLib.idle_add(apply)

    def _run(self, cmd, cwd=None, ok_codes=(0,)):
        if self._cancelled:
            raise Cancelled()
        self.log.append("$ " + " ".join(cmd))
        env = dict(os.environ, NO_COLOR="1")
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", start_new_session=True)
        self._proc = proc
        out = []
        reader = threading.Thread(target=lambda: out.append(proc.stdout.read()))
        reader.start()
        last = ""
        for raw in proc.stderr:
            line = ANSI.sub("", raw).rstrip()
            if not line:
                continue
            self.log.append(line)
            if not line.startswith(" "):
                last = line
                detail = pretty_line(line)
                GLib.idle_add(self._set_detail, detail)
        reader.join()
        proc.wait()
        self._proc = None
        if self._cancelled:
            raise Cancelled()
        if proc.returncode not in ok_codes:
            return_code = proc.returncode
            raise _CommandFailed(cmd, return_code, last)
        return out[0] if out else ""

    def _set_detail(self, detail):
        self.detail = detail
        self.emit("progress")
        return False

    # ---- check

    def check(self):
        return self._start("check", "Preparing", self._do_check)

    def _do_check(self):
        flake = self.settings.flake
        if not os.path.isfile(os.path.join(flake, "flake.nix")):
            raise JobError(f"There is no flake.nix in {flake}. Set the flake directory in Preferences.",
                           "Configuration Not Found")
        files = tracked_files(flake)
        fp = fingerprint(flake, files)
        old_text = _read(os.path.join(flake, "flake.lock")) or ""

        shutil.rmtree(STAGE, ignore_errors=True)
        for name in files:
            src, dst = os.path.join(flake, name), os.path.join(STAGE, name)
            if not os.path.lexists(src):
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst, follow_symlinks=False)

        old = json.loads(old_text) if old_text else {"nodes": {}}
        excluded = set(self.settings.get("excluded_inputs"))
        wanted = [n for n in root_inputs(old) if n not in excluded]
        if old_text and not wanted:
            raise JobError("Every source is turned off in Preferences, so there is nothing to update.",
                           "Nothing to Check")

        self._phase("Looking for updates", "Fetching the latest versions of your sources")
        try:
            self._run(["nix", "flake", "update", *wanted, "--flake", STAGE])
        except _CommandFailed as e:
            raise JobError(f"Could not fetch the latest sources. Are you online?\n\n{e.last}",
                           "Could Not Check for Updates", temporary=True) from e
        new_text = _read(os.path.join(STAGE, "flake.lock")) or ""
        changes = input_changes(old, json.loads(new_text))

        now = time.time()
        if not changes:
            self._drop_staged()
            self.state = {"checked": now}
            self._save_state()
            return "Your system is up to date"

        host = self._host()
        attr = host if re.fullmatch(r"[\w-]+", host) else json.dumps(host)
        self._phase("Downloading updates", "Building the updated system")
        try:
            self._run(["nix", "build", "--out-link", RESULT,
                       f"{STAGE}#nixosConfigurations.{attr}.config.system.build.toplevel"])
        except _CommandFailed as e:
            raise JobError(f"The updated system failed to build. Your system has not been changed.\n\n{e.last}",
                           "Updates Could Not Be Prepared") from e

        system = os.path.realpath(RESULT)
        current = os.path.realpath("/run/current-system")
        self._phase("Comparing", "Working out what changes")
        packages = parse_diff(self._run(["nix", "store", "diff-closures", current, system]))

        self.state = {
            "checked": now,
            "update": {
                "flake": flake,
                "host": host,
                "fingerprint": fp,
                "old_lock": old_text,
                "lock": new_text,
                "system": system,
                "inputs": changes,
                "packages": packages,
                "reboot": boot_files(system) != boot_files("/run/booted-system"),
                "same_system": system == current,
            },
        }
        self._save_state()
        return "Updates are available"

    def _host(self):
        host = self.settings.get("host")
        if host:
            return host
        names = json.loads(self._run(["nix", "eval", "--json", f"{STAGE}#nixosConfigurations",
                                      "--apply", "builtins.attrNames"]))
        if socket.gethostname() in names:
            return socket.gethostname()
        if len(names) == 1:
            return names[0]
        raise JobError("The flake has several configurations. Choose yours under Host in Preferences.",
                       "Which Configuration?")

    def _drop_staged(self):
        try:
            os.remove(RESULT)
        except FileNotFoundError:
            pass

    # ---- install

    def install(self):
        return self._start("install", "Installing updates", self._do_install)

    def _do_install(self):
        update = self.update
        if not update:
            raise JobError("There is no update to install.")
        if not self._still_valid(update):
            self._drop_stale()
            raise JobError("Your configuration changed since the last check. Check again to include those changes.",
                           "Check Again")

        warn = False
        if not update["same_system"]:
            self._phase("Installing updates", "Waiting for authentication")
            try:
                # 4: activated, but some services failed to (re)start
                self._run([PKEXEC, HELPER, "switch", update["system"]], ok_codes=(0, 4))
            except _CommandFailed as e:
                if e.code in (126, 127):
                    raise Cancelled() from e
                raise JobError(f"The new system could not be activated.\n\n{e.last}",
                               "Installation Failed") from e
            warn = any("failed" in line.lower() for line in self.log[-30:])

        self._phase("Saving", "Updating flake.lock")
        lock = os.path.join(update["flake"], "flake.lock")
        with open(lock + ".tmp", "w", encoding="utf-8") as f:
            f.write(update["lock"])
        os.replace(lock + ".tmp", lock)

        note = ""
        if self.settings.get("commit") and _is_tracked(update["flake"], "flake.lock"):
            names = ", ".join(c["name"] for c in update["inputs"])
            body = "\n".join(
                f"{c['name']}: {c['old_rev'][:7] or '?'} → {c['new_rev'][:7] or '?'}" for c in update["inputs"])
            try:
                self._run(["git", "-C", update["flake"], "commit", "--quiet",
                           "-m", f"flake: updated {names}", "-m", body, "--", "flake.lock"])
            except _CommandFailed as e:
                note = f" (flake.lock was not committed: {e.last})"

        self._drop_staged()
        self.state = {"checked": self.last_checked, "installed": time.time()}
        self._save_state()
        if warn:
            return "Updates installed, but some services failed to restart" + note
        return "Updates installed" + note

    # ---- rollback

    def rollback(self, number):
        return self._start("rollback", f"Restoring version {number}",
                           lambda: self._do_rollback(number))

    def _do_rollback(self, number):
        self._phase(f"Restoring version {number}", "Waiting for authentication")
        try:
            self._run([PKEXEC, HELPER, "rollback", str(number)], ok_codes=(0, 4))
        except _CommandFailed as e:
            if e.code in (126, 127):
                raise Cancelled() from e
            raise JobError(f"Version {number} could not be activated.\n\n{e.last}", "Restore Failed") from e
        # the staged update was built against the old running system; diff again next check
        if self.update:
            self.state.pop("update")
            self._save_state()
        return f"Version {number} restored"


class _CommandFailed(JobError):
    def __init__(self, cmd, code, last):
        super().__init__(last or f"{' '.join(cmd[:3])} failed with exit code {code}")
        self.code = code
        self.last = last or f"exit code {code}"
