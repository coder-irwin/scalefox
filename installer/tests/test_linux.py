"""Linux deployment (28 Dec 2026, H17): uv download pins, systemd --user unit + XDG autostart fallback, app-menu link,
Chrome/Chromium detection, /proc process checks, systemd-inhibit keep-awake and the desktop-session import.

Every test here except LinuxInstallFlowTests runs on ANY OS (system="Linux" is passed in or patched), so a macOS or
Windows run checks the Linux code too. systemctl NEVER runs: SCALEFOX_SYSTEM_DRY_RUN=1 (only the command lines are
logged) and a guard fails the test if subprocess sees a systemctl call. LinuxInstallFlowTests run the real installer
end to end on a Linux host (CI ubuntu legs), sandboxed like test_install_flow (fake home, fake uv, port 5199+)."""
from __future__ import annotations

import configparser
import json
import os
import shlex
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import support as S
import install as I
import launcher as L


def make_args(**kw):
    ns = I.build_parser().parse_args([])
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


def parse_unit(text: str) -> dict:
    """systemd unit -> {section: {key: [values]}} (keys may repeat, e.g. Environment=)."""
    out, section = {}, None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = out.setdefault(line[1:-1], {})
            continue
        key, _, value = line.partition("=")
        section.setdefault(key, []).append(value)
    return out


def unquote_systemd(cmdline: str) -> list:
    """Split an ExecStart= line the way systemd does for the quoting install.py emits (double quotes, \\ escapes,
    %% and $$ doubled)."""
    return [a.replace("%%", "%").replace("$$", "$") for a in shlex.split(cmdline, posix=True)]


def desktop_exec_args(exec_line: str) -> list:
    """Undo install.desktop_exec_quote per the Desktop Entry spec: string-value escaping first (\\\\ -> \\), then
    arguments split on spaces, where inside double quotes a backslash escapes " ` $ \\; then %% -> %."""
    text = exec_line.replace("\\\\", "\\")
    args, cur, quoted, i, started = [], "", False, 0, False
    while i < len(text):
        c = text[i]
        if quoted and c == "\\" and i + 1 < len(text) and text[i + 1] in '"`$\\':
            cur, i = cur + text[i + 1], i + 2
            continue
        if c == '"':
            quoted, started = not quoted, True
        elif c == " " and not quoted:
            if started or cur:
                args.append(cur)
            cur, started = "", False
        else:
            cur += c
        i += 1
    if started or cur:
        args.append(cur)
    return [a.replace("%%", "%") for a in args]


def desktop_entry(text: str) -> dict:
    cp = configparser.RawConfigParser(interpolation=None)
    cp.optionxform = str
    cp.read_string(text)
    return dict(cp["Desktop Entry"])


def no_systemctl(real_run):
    def guard(cmd, *a, **kw):
        if cmd and "systemctl" in str(cmd[0]):
            raise AssertionError("systemctl must not run in tests")
        return real_run(cmd, *a, **kw)
    return guard


SPACEY_HOME = "/home/asha rao/Scalefox 100%"
SPACEY_DATA = "/home/asha rao/Scalefox$Data"


# ------------------------------------------------------------------------------------------------- pure helpers

class LinuxHelperTests(unittest.TestCase):
    def test_uv_assets_are_pinned_for_both_linux_arches(self):
        asset, sha, binary = I.uv_asset("Linux", "x86_64")
        self.assertEqual((asset, binary), ("uv-x86_64-unknown-linux-gnu.tar.gz", "uv"))
        self.assertEqual(sha, "6426a73c3837e6e2483ee344cbc00f36394d179afcba6183cb77437e67db4af0")
        asset, sha, binary = I.uv_asset("Linux", I.normalize_arch("aarch64"))
        self.assertEqual((asset, binary), ("uv-aarch64-unknown-linux-gnu.tar.gz", "uv"))
        self.assertEqual(sha, "befa1a59c91e96eb601b0fd9a97c03dd666f17baba644b2b4db9c59a767e387e")
        for (system, _arch), (_asset, digest) in I.UV_ASSETS.items():
            self.assertRegex(digest, r"^[0-9a-f]{64}$", system)
        self.assertEqual(I.UV_VERSION, "0.11.26", "Linux pins were taken from uv 0.11.26's .sha256 assets")
        with self.assertRaises(I.InstallError) as cm:
            I.uv_asset("Linux", "armv7l")
        self.assertIn("Linux", cm.exception.hint)

    def test_systemd_unit_contents(self):
        text = I.systemd_unit("/h/Scalefox/launcher-venv/bin/python", "/h/Scalefox/launcher.py", "/h/Scalefox",
                              "/h/ScalefoxData")
        unit = parse_unit(text)
        svc = unit["Service"]
        self.assertEqual(svc["Restart"], ["on-failure"])
        self.assertEqual(svc["KillMode"], ["process"], "only the launcher is signalled: Chrome + updater survive")
        self.assertEqual(svc["Type"], ["simple"])
        self.assertEqual(svc["WorkingDirectory"], ["/h/Scalefox"])
        self.assertEqual(unit["Install"]["WantedBy"], ["default.target"])
        self.assertEqual(unquote_systemd(svc["ExecStart"][0]),
                         ["/h/Scalefox/launcher-venv/bin/python", "/h/Scalefox/launcher.py", "--wait-lock",
                          "--home", "/h/Scalefox", "--data-dir", "/h/ScalefoxData"])
        envs = [shlex.split(e)[0] for e in svc["Environment"]]
        self.assertIn("SCALEFOX_HOME=/h/Scalefox", envs)
        self.assertIn("SCALEFOX_DATA_DIR=/h/ScalefoxData", envs)
        self.assertIn("SCALEFOX_SERVICE=systemd", envs)
        self.assertNotIn("com.scalefox.app", text)

    def test_systemd_unit_quotes_spaces_percent_and_dollar(self):
        text = I.systemd_unit(SPACEY_HOME + "/launcher-venv/bin/python", SPACEY_HOME + "/launcher.py",
                              SPACEY_HOME, SPACEY_DATA)
        svc = parse_unit(text)["Service"]
        self.assertIn('"/home/asha rao/Scalefox 100%%/launcher.py"', svc["ExecStart"][0])
        self.assertIn('"/home/asha rao/Scalefox$$Data"', svc["ExecStart"][0])
        self.assertEqual(unquote_systemd(svc["ExecStart"][0])[-1], SPACEY_DATA)
        self.assertEqual(svc["WorkingDirectory"], ["/home/asha rao/Scalefox 100%%"])
        self.assertIn('"SCALEFOX_HOME=/home/asha rao/Scalefox 100%%"', svc["Environment"])
        self.assertIn('"SCALEFOX_DATA_DIR=/home/asha rao/Scalefox$Data"', svc["Environment"])  # no $ expansion there
        with self.assertRaises(I.InstallError):
            I.systemd_unit("/p", "/l", "/home/a\nb", "/d")

    def test_systemctl_command_lines(self):
        c = I.systemctl_commands()
        self.assertEqual(c["enable_now"], ["systemctl", "--user", "enable", "--now", "scalefox.service"])
        self.assertEqual(c["stop"], ["systemctl", "--user", "stop", "scalefox.service"])
        self.assertEqual(c["disable"], ["systemctl", "--user", "disable", "scalefox.service"])
        self.assertEqual(c["daemon_reload"], ["systemctl", "--user", "daemon-reload"])
        self.assertEqual(c["probe"], ["systemctl", "--user", "show-environment"])
        self.assertTrue(all(cmd[:2] == ["systemctl", "--user"] for cmd in c.values()), "never the system manager")

    def test_xdg_autostart_entry(self):
        text = I.xdg_autostart_entry(SPACEY_HOME + "/launcher-venv/bin/python", SPACEY_HOME + "/launcher.py",
                                     SPACEY_HOME, SPACEY_DATA)
        entry = desktop_entry(text)
        self.assertEqual(entry["Type"], "Application")
        self.assertEqual(entry["X-GNOME-Autostart-enabled"], "true")
        self.assertEqual(entry["NoDisplay"], "true")
        exec_line = entry["Exec"]
        self.assertEqual(desktop_exec_args(exec_line)[-1], SPACEY_DATA)
        self.assertNotIn("--wait-lock", exec_line)
        self.assertIn('"/home/asha rao/Scalefox 100%%/launcher.py"', exec_line)
        self.assertIn('"/home/asha rao/Scalefox\\\\$Data"', exec_line)  # \$ inside quotes, \ doubled (string value)

    def test_desktop_exec_quoting(self):
        self.assertEqual(I.desktop_exec_quote("/a b/c"), '"/a b/c"')
        self.assertEqual(I.desktop_exec_quote('/a"b'), '"/a\\\\"b"')
        self.assertEqual(I.desktop_exec_quote("/100%"), '"/100%%"')
        self.assertEqual(I.desktop_exec_quote("/a\\b"), '"/a\\\\\\\\b"')

    def test_app_menu_link(self):
        path, body = I.shortcut_spec("Linux", "/home/a/.local/share/applications", "http://127.0.0.1:5077/")
        self.assertEqual(path, "/home/a/.local/share/applications/scalefox.desktop")
        entry = desktop_entry(body.decode("utf-8"))
        self.assertEqual(entry["Exec"], "xdg-open http://127.0.0.1:5077/")
        self.assertEqual(entry["Name"], "Scalefox")
        self.assertEqual(entry["Terminal"], "false")
        mpath, _ = I.shortcut_spec("Darwin", "/Users/a/Desktop", "http://127.0.0.1:5077/")
        self.assertTrue(mpath.endswith("Scalefox.webloc"), "macOS unchanged")

    def test_xdg_dirs(self):
        self.assertEqual(I.xdg_dir("config", {"HOME": "/home/a"}), Path("/home/a/.config"))
        self.assertEqual(I.xdg_dir("data", {"HOME": "/home/a"}), Path("/home/a/.local/share"))
        self.assertEqual(I.xdg_dir("config", {"HOME": "/home/a", "XDG_CONFIG_HOME": "/cfg"}), Path("/cfg"))
        self.assertEqual(I.xdg_dir("data", {"HOME": "/home/a", "XDG_DATA_HOME": "rel/x"}),
                         Path("/home/a/.local/share"), "a relative XDG value is ignored (spec)")

    def test_default_roots_are_the_macos_style_folders(self):
        home, data = L.default_roots("Linux", {"HOME": "/home/asha"})
        self.assertEqual((str(home), str(data)), ("/home/asha/Scalefox", "/home/asha/ScalefoxData"))


class ChromeDetectionTests(unittest.TestCase):
    def setUp(self):
        self.root = S.make_tmp("chrome-")
        self.addCleanup(S.cleanup_tmp, self.root)

    def fake_exe(self, name):
        p = self.root / "bin" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\nexit 0\n")
        p.chmod(0o755)
        return p

    @unittest.skipIf(S.IS_WIN, "shutil.which needs a POSIX executable bit")
    def test_names_on_path_are_found_first(self):
        for name in ("chromium-browser", "chromium", "google-chrome-stable", "google-chrome"):
            with self.subTest(name=name):
                exe = self.fake_exe(name)
                cands = I.chrome_candidates("Linux", {"PATH": str(exe.parent), "HOME": "/nohome"})
                self.assertEqual(cands[0], str(exe))
                with mock.patch.object(I.os.path, "isfile", side_effect=lambda c: c == str(exe)):
                    self.assertEqual(I.find_chrome("Linux", {"PATH": str(exe.parent)}), str(exe))
                exe.unlink()

    def test_fixed_locations_and_missing(self):
        cands = I.chrome_candidates("Linux", {"PATH": str(self.root / "empty")})
        for c in ("/usr/bin/google-chrome", "/opt/google/chrome/chrome", "/usr/bin/chromium", "/snap/bin/chromium"):
            self.assertIn(c, cands)
        self.assertEqual(len(cands), len(set(cands)))
        with mock.patch.object(I.os.path, "isfile", return_value=False):
            self.assertIsNone(I.find_chrome("Linux", {"PATH": str(self.root / "empty")}))


# ------------------------------------------------------------------------------------- installer (in-process)

class LinuxInstallerTests(unittest.TestCase):
    """Installer(system="Linux") with the sandbox env; dry-run system commands only."""

    def setUp(self):
        self.root = S.make_tmp("linux-")
        self.port = S.free_port()
        self.env = S.make_env(self.root, self.port)
        self._patch = mock.patch.dict(os.environ, self.env, clear=True)
        self._patch.start()
        self.home = Path(self.env["SCALEFOX_HOME"])
        self.data = Path(self.env["SCALEFOX_DATA_DIR"])
        self.unit = Path(self.env["SCALEFOX_SYSTEMD_USER_DIR"]) / "scalefox.service"
        self.xdg = Path(self.env["SCALEFOX_XDG_AUTOSTART_DIR"]) / "scalefox.desktop"
        self.log_file = self.root / "unit.log"
        self.guard = mock.patch("subprocess.run", side_effect=no_systemctl(subprocess.run))
        self.guard.start()

    def tearDown(self):
        self.guard.stop()
        self._patch.stop()
        for h in list(I.log.handlers):
            h.close()
        I.log.handlers[:] = []
        S.cleanup_tmp(self.root)

    def inst(self, **kw):
        inst = I.Installer(make_args(**kw), system="Linux")
        inst.setup_logging(self.log_file)
        return inst

    def logged(self):
        return self.log_file.read_text(encoding="utf-8")

    def test_systemd_unit_is_written_and_enabled_in_dry_run(self):
        self.xdg.parent.mkdir(parents=True)
        self.xdg.write_text("[Desktop Entry]\n")  # left by an earlier fallback install: must go
        inst = self.inst()
        with mock.patch("subprocess.Popen") as popen:
            inst.install_autostart()
            popen.assert_not_called()
        self.assertTrue(self.unit.is_file())
        svc = parse_unit(self.unit.read_text())["Service"]
        self.assertEqual(unquote_systemd(svc["ExecStart"][0]),
                         [str(self.home / "launcher-venv" / "bin" / "python"), str(self.home / "launcher.py"),
                          "--wait-lock", "--home", str(self.home), "--data-dir", str(self.data)])
        log = self.logged()
        order = [log.index(f"DRY RUN (not executed): systemctl --user {verb}")
                 for verb in ("daemon-reload", "reset-failed scalefox.service", "enable --now scalefox.service")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(inst.state["autostart"], "systemd")
        self.assertFalse(inst.autostart_started, "dry run must not claim the service started")
        self.assertFalse(self.xdg.exists())

    def test_stop_and_uninstall_remove_the_unit_but_never_data(self):
        inst = self.inst()
        inst.install_autostart()
        self.data.mkdir(parents=True)
        (self.data / "accounts.json").write_text("{}")
        inst.stop_everything(remove_autostart=False)  # repair: stopped, kept
        self.assertIn("DRY RUN (not executed): systemctl --user stop scalefox.service", self.logged())
        self.assertTrue(self.unit.is_file())
        self.assertNotIn("systemctl --user disable", self.logged())
        inst.stop_everything(remove_autostart=True)  # uninstall / --no-autostart repair
        log = self.logged()
        self.assertIn("DRY RUN (not executed): systemctl --user disable scalefox.service", log)
        self.assertLess(log.rindex("systemctl --user disable"), log.rindex("systemctl --user daemon-reload"))
        self.assertFalse(self.unit.exists())
        self.assertTrue((self.data / "accounts.json").is_file())

    def test_xdg_fallback_without_systemd(self):
        os.environ["SCALEFOX_SYSTEMD_USER"] = "0"
        inst = self.inst()
        inst.install_autostart()
        self.assertFalse(self.unit.exists())
        entry = desktop_entry(self.xdg.read_text())
        self.assertEqual(desktop_exec_args(entry["Exec"]),
                         [str(self.home / "launcher-venv" / "bin" / "python"), str(self.home / "launcher.py"),
                          "--home", str(self.home), "--data-dir", str(self.data)])
        self.assertEqual(inst.state["autostart"], "xdg")
        self.assertFalse(inst.autostart_started, "the installer starts the launcher itself after an XDG install")
        self.assertNotIn("systemctl", self.logged())
        inst.stop_everything(remove_autostart=True)
        self.assertFalse(self.xdg.exists())

    def test_enable_failure_falls_back_to_xdg(self):
        inst = self.inst()
        real = inst.run_system

        def run_system(cmd, check=False):
            if cmd[:3] == ["systemctl", "--user", "enable"]:
                return subprocess.CompletedProcess(cmd, 1, "", "Failed to connect to bus")
            return real(cmd, check)

        with mock.patch.object(inst, "run_system", side_effect=run_system):
            inst.install_autostart()
        self.assertFalse(self.unit.exists(), "a unit systemd refused is not left behind")
        self.assertTrue(self.xdg.is_file())
        self.assertEqual(inst.state["autostart"], "xdg")
        self.assertTrue(any("using a login autostart entry instead" in w for w in inst.warnings))

    def test_missing_systemctl_never_crashes_stop(self):
        inst = self.inst()
        inst.install_autostart()
        with mock.patch.object(inst, "run_system", side_effect=I.InstallError("Program not found: systemctl")):
            inst.stop_everything(remove_autostart=True)
        self.assertFalse(self.unit.exists())

    def test_systemd_detection(self):
        inst = self.inst()
        self.assertTrue(inst.systemd_user_available(), "dry run assumes systemd")
        os.environ["SCALEFOX_SYSTEMD_USER"] = "0"
        self.assertFalse(inst.systemd_user_available())
        os.environ["SCALEFOX_SYSTEMD_USER"] = "1"
        self.assertTrue(inst.systemd_user_available())
        del os.environ["SCALEFOX_SYSTEMD_USER"]
        inst.dry_system = False
        with mock.patch.object(I.shutil, "which", return_value=None):
            self.assertFalse(inst.systemd_user_available())
        with mock.patch.object(I.shutil, "which", return_value="/usr/bin/systemctl"), \
                mock.patch.object(inst, "run", return_value=subprocess.CompletedProcess([], 1, "", "no bus")) as run:
            self.assertFalse(inst.systemd_user_available())
        self.assertEqual(run.call_args[0][0], ["systemctl", "--user", "show-environment"])  # read-only probe
        with mock.patch.object(I.shutil, "which", return_value="/usr/bin/systemctl"), \
                mock.patch.object(inst, "run", return_value=subprocess.CompletedProcess([], 0, "HOME=/h", "")):
            self.assertTrue(inst.systemd_user_available())

    def test_app_menu_link_and_chrome_message(self):
        inst = self.inst()
        inst.create_shortcut()
        link = Path(self.env["SCALEFOX_APPLICATIONS_DIR"]) / "scalefox.desktop"
        self.assertEqual(Path(inst.state["shortcut"]), link)  # same file; separators differ when run on Windows
        self.assertEqual(desktop_entry(link.read_text())["Exec"], f"xdg-open http://127.0.0.1:{self.port}/")
        with mock.patch.object(I, "find_chrome", return_value=None):
            inst.check_chrome()
        self.assertTrue(any("Chromium" in w and I.CHROME_DOWNLOAD_URL in w for w in inst.warnings), inst.warnings)

    def test_applications_dir_defaults_to_xdg_data_home(self):
        del os.environ["SCALEFOX_APPLICATIONS_DIR"]
        inst = self.inst()
        self.assertEqual(inst.desktop_dir(), Path(self.env["HOME"]) / ".local" / "share" / "applications")
        os.environ["XDG_DATA_HOME"] = str(self.root / "xdgdata")
        self.assertEqual(inst.desktop_dir(), self.root / "xdgdata" / "applications")

    def test_unit_path_defaults(self):
        for key in ("SCALEFOX_SYSTEMD_USER_DIR", "SCALEFOX_XDG_AUTOSTART_DIR"):
            del os.environ[key]
        inst = self.inst()
        home = Path(self.env["HOME"])
        self.assertEqual(inst.systemd_unit_path(), home / ".config" / "systemd" / "user" / "scalefox.service")
        self.assertEqual(inst.xdg_autostart_path(), home / ".config" / "autostart" / "scalefox.desktop")


# ----------------------------------------------------------------------------------------------- launcher

class ProcTests(unittest.TestCase):
    def setUp(self):
        self.root = S.make_tmp("proc-")
        self.addCleanup(S.cleanup_tmp, self.root)
        p = mock.patch.object(L, "system_name", return_value="Linux")
        p.start()
        self.addCleanup(p.stop)

    def fake_proc(self, pid, cmdline: bytes, stat_line: str):
        d = self.root / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(cmdline)
        (d / "stat").write_text(stat_line)

    def test_cmdline_and_state_from_proc(self):
        self.fake_proc(41, b"/h/Scalefox/venv-v1/bin/python\0/h/Scalefox/releases/v1/app.py\0",
                       "41 (python) S 1 41 41 0 -1 4194560")
        self.fake_proc(42, b"", "42 (weird) name)) Z 1 42 42")
        root = str(self.root)
        self.assertEqual(L.proc_cmdline(41, root), "/h/Scalefox/venv-v1/bin/python /h/Scalefox/releases/v1/app.py")
        self.assertEqual(L.proc_state(41, root), "S")
        self.assertEqual(L.proc_cmdline(42, root), "")
        self.assertEqual(L.proc_state(42, root), "Z", "state is read after the LAST ')'")
        self.assertEqual(L.proc_cmdline(43, root), "", "gone")
        self.assertIsNone(L.proc_state(43, root))
        with mock.patch.object(L, "system_name", return_value="Darwin"):
            self.assertIsNone(L.proc_cmdline(41, root))
            self.assertIsNone(L.proc_state(41, root))

    def test_process_cmdline_uses_proc_not_ps_on_linux(self):
        self.fake_proc(51, b"/usr/bin/python3\0/h/launcher.py\0--wait-lock\0", "51 (python3) S 1")
        with mock.patch.object(L, "PROC_ROOT", str(self.root)), mock.patch.object(L.subprocess, "run") as run:
            self.assertEqual(L.process_cmdline(51), "/usr/bin/python3 /h/launcher.py --wait-lock")
            run.assert_not_called()
            self.assertTrue(L.is_launcher_cmdline(L.process_cmdline(51), system="Linux"))

    @unittest.skipUnless(S.IS_LINUX, "real /proc")
    def test_real_proc_matches_this_process(self):
        self.assertIn("python", L.process_cmdline(os.getpid()).lower())
        self.assertEqual(L.process_cmdline(os.getpid()), L.proc_cmdline(os.getpid()))
        self.assertIn(L.proc_state(os.getpid()), ("R", "S"))
        self.assertTrue(L.pid_alive(os.getpid()))
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        self.assertFalse(L.pid_alive(child.pid))


class LinuxKeepAwakeTests(unittest.TestCase):
    def setUp(self):
        self.root = S.make_tmp("power-")
        self.addCleanup(S.cleanup_tmp, self.root)

    def supply(self, name, **fields):
        d = self.root / name
        d.mkdir()
        for k, v in fields.items():
            (d / k).write_text(v + "\n")

    def test_ac_detection(self):
        root = str(self.root)
        self.assertTrue(L.on_ac_power_linux(root), "no supplies at all (desktop / VM) = mains")
        self.supply("BAT0", type="Battery", scope="System")
        self.supply("AC", type="Mains", online="0")
        self.assertFalse(L.on_ac_power_linux(root))
        (self.root / "AC" / "online").write_text("1\n")
        self.assertTrue(L.on_ac_power_linux(root))
        (self.root / "AC" / "online").write_text("0\n")
        # real Linux name has a ":" (not allowed in a Windows folder name when this suite runs on Windows CI)
        self.supply("ucsi-source-psy-USBC000" + ("-001" if os.name == "nt" else ":001"), type="USB", online="1")
        self.assertTrue(L.on_ac_power_linux(root), "USB-C charger")
        self.assertTrue(L.on_ac_power_linux(str(self.root / "missing")))

    def test_peripheral_battery_is_not_the_laptop(self):
        self.supply("hidpp_battery_0", type="Battery", scope="Device")
        self.assertTrue(L.on_ac_power_linux(str(self.root)))

    def test_inhibitor_follows_power_and_dies_with_the_launcher(self):
        started = []

        class Proc:
            def __init__(self, cmd):
                self.cmd, self.pid, self.returncode, self.terminated = cmd, 999, None, False

            def poll(self):
                return self.returncode

            def terminate(self):
                self.terminated, self.returncode = True, -15

            def wait(self, _t=None):
                return self.returncode

            def kill(self):
                self.returncode = -9

        def popen(cmd, **_kw):
            started.append(Proc(cmd))
            return started[-1]

        ka = L.KeepAwake(system="Linux", popen=popen)
        with mock.patch.object(L, "on_ac_power_linux", side_effect=[True, True, False, True]):
            ka.tick()
            ka.tick()  # still running: not started twice
            ka.tick()  # battery: stopped
            ka.tick()  # AC again: started again
        self.assertEqual(len(started), 2)
        self.assertTrue(started[0].terminated)
        cmd = started[0].cmd
        self.assertEqual(cmd[:5], ["systemd-inhibit", "--what=sleep:idle", "--who=Scalefox", cmd[3], "--mode=block"])
        self.assertEqual(cmd[-1], str(os.getpid()), "the child watches THIS launcher's pid")
        ka.stop()
        self.assertTrue(started[1].terminated)

    def test_refused_inhibitor_is_not_retried(self):
        calls = []

        class Dead:
            pid, returncode = 1, 1

            def poll(self):
                return 1

        ka = L.KeepAwake(system="Linux", popen=lambda cmd, **kw: calls.append(cmd) or Dead())
        with mock.patch.object(L, "on_ac_power_linux", return_value=True):
            for _ in range(4):
                ka.tick()
        self.assertEqual(len(calls), 1)
        missing = L.KeepAwake(system="Linux", popen=mock.Mock(side_effect=FileNotFoundError("systemd-inhibit")))
        with mock.patch.object(L, "on_ac_power_linux", return_value=True):
            missing.tick()
            missing.tick()
        self.assertEqual(missing._popen.call_count, 1)

    @unittest.skipIf(S.IS_WIN, "POSIX: os.kill(pid, 0)")
    def test_watch_snippet_exits_when_the_pid_is_gone(self):
        target = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        watcher = subprocess.Popen([sys.executable, "-c", L.WATCH_PID_SNIPPET, str(target.pid)])
        try:
            self.assertIsNone(watcher.poll())
            target.kill()
            target.wait()
            self.assertEqual(watcher.wait(15), 0)
        finally:
            for p in (target, watcher):
                if p.poll() is None:
                    p.kill()
                    p.wait()


class SessionEnvTests(unittest.TestCase):
    SHOW_ENV = ("HOME=/home/a\nDISPLAY=:0\nWAYLAND_DISPLAY=wayland-0\nXAUTHORITY=/run/user/1000/.mutter-Xwaylandauth\n"
                "LANG=en_IN.UTF-8\nXDG_CURRENT_DESKTOP=$'odd\\nvalue'\n")

    def runner(self, rc=0):
        calls = []

        def run(cmd, **_kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, rc, self.SHOW_ENV, "")
        return run, calls

    def test_imports_only_display_variables_under_systemd(self):
        run, calls = self.runner()
        with mock.patch.object(L, "system_name", return_value="Linux"):
            env = {"SCALEFOX_SERVICE": "systemd", "HOME": "/home/a"}
            self.assertEqual(L.import_session_env(env, runner=run), ["DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"])
            self.assertEqual(calls, [["systemctl", "--user", "show-environment"]])
            self.assertNotIn("LANG", env)
            self.assertNotIn("XDG_CURRENT_DESKTOP", env, "shell-escaped values are skipped")
            self.assertEqual(L.import_session_env(env, runner=run), [], "a display is set now: nothing asked")
            self.assertEqual(len(calls), 1)
            self.assertEqual(L.import_session_env({"HOME": "/h"}, runner=run), [], "not started by systemd")
            bad, _ = self.runner(rc=1)
            self.assertEqual(L.import_session_env({"SCALEFOX_SERVICE": "systemd"}, runner=bad), [])
        with mock.patch.object(L, "system_name", return_value="Darwin"):
            self.assertEqual(L.import_session_env({"SCALEFOX_SERVICE": "systemd"}, runner=run), [])

    def test_wait_for_display_is_bounded(self):
        with mock.patch.object(L, "system_name", return_value="Linux"), \
                mock.patch.dict(os.environ, {"SCALEFOX_SERVICE": "systemd"}), \
                mock.patch.object(L.time, "sleep"):
            os.environ.pop("DISPLAY", None)
            os.environ.pop("WAYLAND_DISPLAY", None)
            empty = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "HOME=/h\n", "")  # noqa: E731
            with mock.patch.object(L.time, "monotonic", side_effect=[0.0, 1.0, 5.0, 25.0]):
                self.assertFalse(L.wait_for_display(20, runner=empty))
            run, _ = self.runner()
            self.assertTrue(L.wait_for_display(20, runner=run))
            self.assertEqual(os.environ.get("DISPLAY"), ":0")

    def test_direct_and_macos_launchers_never_wait(self):
        with mock.patch.object(L, "system_name", return_value="Darwin"), \
                mock.patch.object(L.time, "sleep", side_effect=AssertionError("must not wait")):
            L.wait_for_display(20, runner=lambda *a, **k: self.fail("must not ask systemctl"))


# ------------------------------------------------------------------------------- real installer on a Linux host

@unittest.skipUnless(S.IS_LINUX, "runs the real installer end to end on Linux (CI ubuntu legs)")
class LinuxInstallFlowTests(unittest.TestCase):
    def setUp(self):
        self.root = S.make_tmp("linuxflow-")
        self.port = S.free_port()
        self.env = S.make_env(self.root, self.port)
        self.uv = S.make_fake_uv(self.root)
        self.home = Path(self.env["SCALEFOX_HOME"])
        self.data = Path(self.env["SCALEFOX_DATA_DIR"])
        self.unit = Path(self.env["SCALEFOX_SYSTEMD_USER_DIR"]) / "scalefox.service"
        self.xdg = Path(self.env["SCALEFOX_XDG_AUTOSTART_DIR"]) / "scalefox.desktop"

    def tearDown(self):
        S.stop_all(self.env)
        S.cleanup_tmp(self.root)

    def install(self, *args):
        proc = S.run_install(self.env, "--uv", str(self.uv), *args)
        self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}\n"
                                             f"LAUNCHER LOG:\n{S.tail(self.data / 'logs' / 'launcher.log')}")
        return proc

    def test_install_with_systemd_unit_then_uninstall(self):
        repo = S.make_fake_repo(self.root)
        out = self.install("--source", str(repo)).stdout
        self.assertIn("Linux", out)
        self.assertNotIn("not an officially supported system", out)
        self.assertIn("systemd user service scalefox.service", out)
        self.assertEqual(S.get_health(self.port)[1]["version"], "1.1.0")
        self.assertTrue((self.home / "current").is_symlink())
        svc = parse_unit(self.unit.read_text())["Service"]
        self.assertEqual(unquote_systemd(svc["ExecStart"][0])[:2],
                         [str(self.home / "launcher-venv" / "bin" / "python"), str(self.home / "launcher.py")])
        log = (self.home / "installer.log").read_text()
        self.assertIn("DRY RUN (not executed): systemctl --user enable --now scalefox.service", log)
        self.assertEqual(json.loads((self.home / "install-state.json").read_text())["autostart"], "systemd")
        link = S.link_file(self.env)
        self.assertIn(f"xdg-open http://127.0.0.1:{self.port}/", link.read_text())
        self.assertEqual(stat.S_IMODE((self.data / "api_token").stat().st_mode), 0o600)
        (self.data / "accounts.json").write_text('{"accounts": ["keep"]}')

        proc = S.run_install(self.env, "--uninstall")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(self.unit.exists())
        self.assertFalse(link.exists())
        self.assertFalse(self.home.exists())
        self.assertIn("keep", (self.data / "accounts.json").read_text())
        self.assertIsNone(S.get_health(self.port)[0])
        self.assertIn("DRY RUN (not executed): systemctl --user disable scalefox.service", proc.stdout)

    def test_install_with_xdg_fallback(self):
        self.env["SCALEFOX_SYSTEMD_USER"] = "0"
        repo = S.make_fake_repo(self.root, tags=("v1.0.0",))
        self.install("--source", str(repo), "--no-shortcut")
        self.assertEqual(S.get_health(self.port)[1]["version"], "1.0.0")
        self.assertFalse(self.unit.exists())
        self.assertIn("--data-dir", desktop_entry(self.xdg.read_text())["Exec"])
        self.assertEqual(json.loads((self.home / "install-state.json").read_text())["autostart"], "xdg")
        self.assertNotIn("systemctl", (self.home / "installer.log").read_text())
        # a repair with --no-autostart removes the entry
        self.install("--source", str(repo), "--no-shortcut", "--no-autostart")
        self.assertFalse(self.xdg.exists())


if __name__ == "__main__":
    unittest.main()
