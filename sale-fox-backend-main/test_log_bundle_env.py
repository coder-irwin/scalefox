"""'Send logs' bundle: environment.json (Windows audit G9) and timestamps on every app.log line.

environment.json answers in one round what the 28 Dec client case needed a separate handoff for: Windows edition +
build, Smart App Control, CodeIntegrity blocks, Defender real-time, the "Scalefox" scheduled task, install state
(current.txt / VERSION / releases / venv-* / launcher.py + update.py vs the active release), free disk, Chrome, the
app port. Every probe has a short timeout and can never fail the bundle; PowerShell runs -NoProfile -NonInteractive
-ExecutionPolicy Bypass and a Constrained Language Mode / blocked PowerShell is reported with its reason.
Windows is simulated on any host (oscompat.system, winreg / subprocess mocked); paths contain a space (First Last).
Temporary folders only; no real Chrome, no app on 5077, no network except a throwaway local /health server.
"""
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402,F401
import log_bundle as lb  # noqa: E402

WIN_HOME = r"C:\Users\First Last"
DEV_HOME = r"\Device\HarddiskVolume3\Users\First Last"
NS = "http://schemas.microsoft.com/win/2004/08/events/event"


def ci_event(eid, when, file, process):
    return (f"<Event xmlns='{NS}'><System><Provider Name='Microsoft-Windows-CodeIntegrity'/><EventID>{eid}</EventID>"
            f"<TimeCreated SystemTime='{when}'/><Computer>LAPTOP-QX12RT7</Computer></System><EventData>"
            f"<Data Name='File Name'>{file}</Data><Data Name='Process Name'>{process}</Data>"
            f"<Data Name='PolicyName'>VerifiedAndReputableDesktop</Data></EventData></Event>")


def ci_event_3033(when, file, process):  # 3033/3034 carry FileNameBuffer/ProcessNameBuffer (no "File Name")
    return (f"<Event xmlns='{NS}'><System><Provider Name='Microsoft-Windows-CodeIntegrity'/><EventID>3033</EventID>"
            f"<TimeCreated SystemTime='{when}'/></System><EventData><Data Name='FileNameBuffer'>{file}</Data>"
            f"<Data Name='ProcessNameBuffer'>{process}</Data><Data Name='RequestedSigningLevel'>8</Data></EventData></Event>")


CI_XML = (ci_event(3077, "2026-12-28T04:26:56.1234567Z", DEV_HOME + r"\AppData\Local\Scalefox\venv-v1.0.0\Scripts\python.exe",
                   DEV_HOME + r"\AppData\Local\Scalefox\bin\uv.exe")
          + ci_event(3033, "2026-12-28T04:46:09.5Z", WIN_HOME + r"\AppData\Local\Scalefox\python\cpython-3.12\pythonw.exe",
                     WIN_HOME + r"\AppData\Local\Scalefox\launcher-venv\Scripts\pythonw.exe"))
PS_OK = {"language_mode": "FullLanguage",
         "defender": {"realtime": True, "antivirus": True, "mode": "Normal"},
         "task": {"exists": True, "state": "Running", "last_run": "2026-12-28T10:32:38+05:30", "last_result": 267009,
                  "actions": [f'"{WIN_HOME}\\AppData\\Local\\Scalefox\\launcher-venv\\Scripts\\python.exe" '
                              f'"{WIN_HOME}\\AppData\\Local\\Scalefox\\launcher.py" --wait-lock --home '
                              f'"{WIN_HOME}\\AppData\\Local\\Scalefox"'],
                  "run_level": "Limited", "logon_type": "Interactive", "user": "LAPTOP-QX12RT7\\First Last"}}
TASK_XML = ("<?xml version='1.0'?><Task xmlns='http://schemas.microsoft.com/windows/2004/02/mit/task'><Principals>"
            "<Principal id='Author'><UserId>LAPTOP-QX12RT7\\First Last</UserId><RunLevel>LeastPrivilege</RunLevel>"
            "</Principal></Principals><Actions><Exec>"
            f"<Command>\"{WIN_HOME}\\AppData\\Local\\Scalefox\\launcher-venv\\Scripts\\pythonw.exe\"</Command>"
            f"<Arguments>\"{WIN_HOME}\\AppData\\Local\\Scalefox\\launcher.py\" --wait-lock</Arguments>"
            "</Exec></Actions></Task>")
REG = {("HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", "ProductName"): "Windows 10 Home Single Language",
       ("HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", "EditionID"): "CoreSingleLanguage",
       ("HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", "DisplayVersion"): "25H2",
       ("HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", "CurrentBuild"): "26300",
       ("HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", "UBR"): 7309,
       ("HKLM\\SYSTEM\\CurrentControlSet\\Control\\CI\\Policy", "VerifiedAndReputablePolicyState"): 1}


def done(cmd, rc=0, out="", err=""):
    return subprocess.CompletedProcess(cmd, rc, out, err)


class FakeWindows:
    """_run stand-in: answers powershell / wevtutil / schtasks / reg like a Windows 11 laptop; records the calls."""

    def __init__(self, ps=None, ps_rc=0, ps_raise=None, wevtutil=CI_XML, schtasks_rc=0):
        self.calls = []
        self.ps, self.ps_rc, self.ps_raise, self.wevtutil, self.schtasks_rc = ps, ps_rc, ps_raise, wevtutil, schtasks_rc

    def __call__(self, cmd, timeout):
        self.calls.append((list(cmd), timeout))
        exe = Path(cmd[0]).name.lower()
        if exe.startswith("powershell"):
            if self.ps_raise:
                raise self.ps_raise
            out = self.ps if isinstance(self.ps, str) else json.dumps(PS_OK if self.ps is None else self.ps)
            return done(cmd, self.ps_rc, out, "" if self.ps_rc == 0 else "Cannot invoke method. Method invocation is "
                                                                         "supported only on core types in this language mode.")
        if exe.startswith("wevtutil"):
            return done(cmd, 0, self.wevtutil)
        if exe.startswith("schtasks"):
            if self.schtasks_rc:
                return done(cmd, 1, "", "ERROR: The system cannot find the file specified.")
            if "/XML" in cmd:
                return done(cmd, 0, TASK_XML)
            return done(cmd, 0, "TaskName: \\Scalefox\nStatus: Running\nLast Run Time: 28-12-2026 10:32:38\n"
                                "Last Result: 267009\n")
        raise FileNotFoundError(cmd[0])


class EnvBase(unittest.TestCase):
    def setUp(self):
        # 29 Dec 2026 (full-suite run): a test that runs app.main() (test_app_update) leaves SERVING_PORT set in the
        # process; every test here starts outside the app unless it sets the port itself
        port = patch.object(lb, "SERVING_PORT", None)
        port.start()
        self.addCleanup(port.stop)
        self.root = Path(tempfile.mkdtemp(prefix="g9 env "))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = self.root / "Users" / "First Last" / "AppData" / "Local" / "Scalefox"
        self.data = self.root / "Users" / "First Last" / "AppData" / "Local" / "ScalefoxData"
        (self.data / "logs" / "activity").mkdir(parents=True)
        self.home.mkdir(parents=True)
        env = {"SALEFOX_DATA_DIR": str(self.data), "SALEFOX_EVIDENCE_DIR": str(self.data / "evidence"),
               "SALEFOX_JOURNAL_DIR": str(self.data / "logs" / "journal"), "SCALEFOX_HOME": str(self.home),
               "SALEFOX_SETTINGS_FILE": str(self.data / "settings.json"), "SCALEFOX_LOGS_SAVE_DIR": str(self.root / "dl"),
               "SCALEFOX_PORT": "5099",
               # the simulated user's home IS the home (as on the laptop: C:\\Users\\First Last), so the bundle
               # hides it as ~ wherever the temp folder of the machine running the test is (29 Dec: the result used
               # to depend on that folder - passed under the project, failed under /var/folders)
               "HOME": str(self.root / "Users" / "First Last"), "USERPROFILE": str(self.root / "Users" / "First Last")}
        p = patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("SALEFOX_ACTIVITY_DIR", None)
        self.health = patch.object(lb, "_health", return_value={"answers": True, "status": 200, "version": "v1.0.7"})
        self.health_mock = self.health.start()
        self.addCleanup(self.health.stop)

    def windows(self, fake=None, reg=None):
        fake = fake or FakeWindows()
        reg = REG if reg is None else reg
        for p in (patch.dict(os.environ, {"USERNAME": "First Last", "COMPUTERNAME": "LAPTOP-QX12RT7",
                                          "USERDOMAIN": "LAPTOP-QX12RT7"}),
                  patch.object(lb.oscompat, "system", return_value="Windows"),
                  patch.object(lb, "_run", side_effect=fake),
                  patch.object(lb, "_reg_value", side_effect=lambda path, name: reg.get((path, name))),
                  patch.object(lb, "chrome_version", return_value="159.0.8154.113")):
            p.start()
            self.addCleanup(p.stop)
        return fake

    # 29 Dec 2026 (GitHub Windows): bytes, never text mode - Windows text mode writes \r\n and the sha256
    # checks below compare exact bytes
    def plant_install(self, update_differs=True):
        rel = self.home / "releases" / "v1.0.6"
        (rel / "installer").mkdir(parents=True)
        (rel / "updater").mkdir(parents=True)
        (self.home / "releases" / "v1.0.5").mkdir()
        for name in ("venv-v1.0.5", "venv-v1.0.6", "launcher-venv"):
            (self.home / name).mkdir()
        (rel / "installer" / "launcher.py").write_bytes(b"launcher 1.0.6\n")
        (rel / "updater" / "update.py").write_bytes(b"update 1.0.6\n")
        (self.home / "launcher.py").write_bytes(b"launcher 1.0.6\n")
        (self.home / "update.py").write_bytes(b"update 1.0.0 locally patched\n" if update_differs else b"update 1.0.6\n")
        (self.home / "current.txt").write_bytes(b"v1.0.6\n")
        (self.home / "VERSION").write_bytes(b"v1.0.6\n")


class WindowsFacts(EnvBase):
    def test_all_facts_of_a_windows_11_laptop(self):
        fake = self.windows()
        self.plant_install()
        facts = lb.environment_facts()
        self.assertEqual(facts["os_name"], "Windows")
        self.assertEqual(facts["windows"]["edition"], "Windows 11 Home Single Language 26300")
        self.assertEqual(facts["windows"]["display_version"], "25H2")
        self.assertEqual(facts["windows"]["ubr"], 7309)
        self.assertEqual(facts["smart_app_control"]["state"], "on")
        ci = facts["codeintegrity"]
        self.assertEqual(ci["counts"], {"3033": 1, "3077": 1})
        self.assertEqual(ci["events"][0]["id"], 3077)
        self.assertEqual(ci["events"][0]["time"], "2026-12-28T04:26:56.1234567Z")
        self.assertTrue(ci["events"][0]["file"].endswith(r"Scalefox\venv-v1.0.0\Scripts\python.exe"))
        self.assertEqual(facts["defender"]["realtime"], True)
        task = facts["scheduled_task"]
        self.assertEqual((task["exists"], task["state"], task["last_result"]), (True, "Running", 267009))
        self.assertEqual(task["last_result_hex"], "0x41301")
        self.assertEqual(task["last_run"], "2026-12-28T10:32:38+05:30")
        self.assertIn("launcher.py", task["actions"][0])
        self.assertEqual(task["user"], "[user]")  # the account, never its name
        self.assertEqual(facts["powershell"]["language_mode"], "FullLanguage")
        inst = facts["install"]
        self.assertEqual((inst["current_txt"], inst["version_file"]), ("v1.0.6", "v1.0.6"))
        self.assertEqual(inst["releases"], ["v1.0.5", "v1.0.6"])
        self.assertEqual(inst["venvs"], ["venv-v1.0.5", "venv-v1.0.6"])
        self.assertTrue(inst["launcher_venv"])
        self.assertEqual(inst["files"]["launcher.py"]["matches_release"], True)
        self.assertEqual(inst["files"]["update.py"]["matches_release"], False)
        self.assertEqual(inst["files"]["launcher.py"]["sha256"],
                         hashlib.sha256(b"launcher 1.0.6\n").hexdigest())
        self.assertGreater(facts["disk"]["data_root"]["free_gb"], 0)
        self.assertEqual(facts["chrome"], "159.0.8154.113")
        self.assertEqual(facts["app"]["port"], 5099)
        # every probe: short timeout; PowerShell never reads a profile, never prompts, ignores the execution policy
        self.assertTrue(fake.calls)
        for cmd, timeout in fake.calls:
            self.assertLessEqual(timeout, lb.FACT_TIMEOUT)
        ps = [c for c, _ in fake.calls if Path(c[0]).name.lower().startswith("powershell")]
        self.assertEqual(len(ps), 1)
        for flag in ("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"):
            self.assertIn(flag, ps[0])
        wev = [c for c, _ in fake.calls if Path(c[0]).name.lower().startswith("wevtutil")][0]
        self.assertIn("Microsoft-Windows-CodeIntegrity/Operational", wev)
        self.assertTrue(any("3076" in a and "3034" in a for a in wev))
        self.assertIn("/c:50", wev)

    def test_environment_json_in_the_bundle_is_redacted(self):
        self.windows()
        self.plant_install()
        built = lb.build_bundle(days=1, screenshots=False)
        with zipfile.ZipFile(built["path"]) as z:
            env = z.read("environment.json").decode("utf-8")
        facts = json.loads(env)
        self.assertEqual(facts["windows"]["edition"], "Windows 11 Home Single Language 26300")
        for leak in ("First Last", "First", "LAPTOP-QX12RT7", str(self.root)):
            self.assertNotIn(leak, env)
        self.assertTrue(facts["codeintegrity"]["events"][0]["file"].startswith("~\\AppData\\Local\\Scalefox"))
        self.assertTrue(facts["scheduled_task"]["actions"][0].startswith('"~\\AppData\\Local\\Scalefox'))

    def test_constrained_language_mode_falls_back_and_says_why(self):
        fake = self.windows(FakeWindows(ps="not json", ps_rc=1))
        reg = dict(REG)
        reg[("HKLM\\SOFTWARE\\Microsoft\\Windows Defender\\Real-Time Protection", "DisableRealtimeMonitoring")] = 0
        with patch.object(lb, "_reg_value", side_effect=lambda path, name: reg.get((path, name))):
            facts = lb.environment_facts()
        self.assertIn("exit 1", facts["powershell"]["error"])
        self.assertIn("language mode", facts["powershell"]["error"])
        task = facts["scheduled_task"]  # schtasks.exe fallback
        self.assertEqual(task["source"], "schtasks")
        self.assertTrue(task["exists"])
        self.assertEqual(task["run_level"], "LeastPrivilege")
        self.assertEqual(task["user"], "[user]")
        self.assertIn("launcher.py", task["actions"][0])
        self.assertIn("Last Result: 267009", task["status_text"])
        self.assertEqual(facts["defender"], {"realtime": True, "source": "registry"})
        self.assertTrue(any(Path(c[0]).name.lower().startswith("schtasks") for c, _ in fake.calls))

    def test_powershell_missing_or_timed_out_never_fails_the_bundle(self):
        for exc in (FileNotFoundError("powershell.exe"), subprocess.TimeoutExpired("powershell.exe", 8)):
            self.windows(FakeWindows(ps_raise=exc, schtasks_rc=1))
            facts = lb.environment_facts()
            self.assertIn("error", facts["powershell"])
            self.assertEqual(facts["scheduled_task"]["exists"], False)
            built = lb.build_bundle(days=1, screenshots=False)
            self.assertTrue(Path(built["path"]).is_file())

    def test_a_broken_probe_is_reported_not_raised(self):
        self.windows()
        with patch.object(lb, "_win_codeintegrity", side_effect=RuntimeError("boom")):
            facts = lb.environment_facts()
        self.assertEqual(facts["codeintegrity"], {"error": "RuntimeError: boom"})
        self.assertEqual(facts["smart_app_control"]["state"], "on")

    def test_slow_probe_is_cut_at_the_deadline(self):
        self.windows()

        def slow():
            time.sleep(3)
            return {"late": True}
        started = time.monotonic()
        with patch.object(lb, "FACTS_DEADLINE", 0.5), patch.object(lb, "_win_codeintegrity", side_effect=slow):
            facts = lb.environment_facts()
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertIn("timed out", facts["codeintegrity"]["error"])
        self.assertEqual(facts["smart_app_control"]["state"], "on")

    def test_sac_states_and_no_install_root(self):
        for raw, state in ((0, "off"), (2, "evaluation"), (None, "not set")):
            reg = dict(REG)
            reg[("HKLM\\SYSTEM\\CurrentControlSet\\Control\\CI\\Policy", "VerifiedAndReputablePolicyState")] = raw
            self.windows(reg=reg)
            self.assertEqual(lb.environment_facts()["smart_app_control"]["state"], state)
        os.environ.pop("SCALEFOX_HOME")
        self.assertIsNone(lb.environment_facts()["install"]["install_root"])

    def test_whole_bundle_survives_environment_facts_crashing(self):
        with patch.object(lb, "environment_facts", side_effect=RuntimeError("boom")):
            built = lb.build_bundle(days=1, screenshots=False)
        with zipfile.ZipFile(built["path"]) as z:
            self.assertIn("boom", z.read("environment.json").decode())


class PosixFacts(EnvBase):
    def test_macos_launchagent_and_install_state(self):
        self.plant_install(update_differs=False)
        os.symlink(self.home / "releases" / "v1.0.6", self.home / "current")
        calls = []

        def run(cmd, timeout):
            calls.append(cmd)
            self.assertLessEqual(timeout, lb.FACT_TIMEOUT)
            if cmd[0] == "launchctl":
                return done(cmd, 0, "gui/501/in.scalefox.user = {\n\tstate = running\n\tpid = 4242\n"
                                    "\tlast exit code = 0\n}\n")
            if cmd[0] == "sw_vers":
                return done(cmd, 0, "ProductName:\t\tmacOS\nProductVersion:\t\t15.2\nBuildVersion:\t\t24C101\n")
            raise FileNotFoundError(cmd[0])
        # os.getuid exists on every real Mac; a Windows host running this simulated-macOS test has none
        with patch.object(lb.oscompat, "system", return_value="Darwin"), patch.object(lb, "_run", side_effect=run), \
                patch.object(lb.os, "getuid", create=True, return_value=501):
            facts = lb.environment_facts()
        self.assertEqual(facts["os_name"], "macOS")
        self.assertEqual(facts["macos"]["version"], "15.2")
        self.assertEqual(facts["macos"]["build"], "24C101")
        auto = facts["autostart"]
        self.assertEqual((auto["label"], auto["state"], auto["pid"], auto["last_exit_code"]),
                         ("in.scalefox.user", "running", 4242, 0))
        self.assertTrue(any(c[0] == "launchctl" and "print" in c for c in calls))
        self.assertFalse(any("com.scalefox.app" in " ".join(c) for c in calls))  # the developer build: never asked
        self.assertEqual(facts["install"]["current"], "v1.0.6")
        self.assertEqual(facts["install"]["files"]["update.py"]["matches_release"], True)

    def test_linux_systemd_unit(self):
        def run(cmd, timeout):
            if cmd[0] == "systemctl":
                return done(cmd, 0, "ActiveState=active\nSubState=running\nUnitFileState=enabled\nExecMainStatus=0\n")
            raise FileNotFoundError(cmd[0])
        with patch.object(lb.oscompat, "system", return_value="Linux"), patch.object(lb, "_run", side_effect=run):
            facts = lb.environment_facts()
        self.assertEqual(facts["autostart"]["unit"], "scalefox.service")
        self.assertEqual(facts["autostart"]["ActiveState"], "active")


class ExtraLogs(EnvBase):
    def test_installer_bootstrap_and_other_logs_are_packed(self):
        (self.home / "installer.log").write_text(f"installer ran for {WIN_HOME}\n", encoding="utf-8")
        (self.home / "installer.log.1").write_text("older installer run\n", encoding="utf-8")
        (self.home / "logs").mkdir()
        (self.home / "logs" / "bootstrap.log").write_text("bootstrap: chrome installed\n", encoding="utf-8")
        (self.data / "logs" / "setup-chrome.log").write_text("chrome setup ok\n", encoding="utf-8")
        (self.data / "logs" / "app.log").write_text("now\n", encoding="utf-8")
        (self.data / "logs" / "app.log.1").write_text("before the restart\n", encoding="utf-8")
        with patch.object(lb, "environment_facts", return_value={}):
            built = lb.build_bundle(days=1, screenshots=False)
        with zipfile.ZipFile(built["path"]) as z:
            names = set(z.namelist())
            for want in ("logs/installer.log", "logs/installer.log.1", "logs/install_root/bootstrap.log",
                         "logs/setup-chrome.log", "logs/app.log", "logs/app.log.1", "environment.json"):
                self.assertIn(want, names)
            self.assertNotIn("First Last", z.read("logs/installer.log").decode())
        groups = {g["id"]: g["files"] for g in lb.summary(1, False)["groups"]}
        self.assertEqual(groups["installer"], 3)


class RealProbes(EnvBase):
    def test_real_probes_of_this_computer_finish_and_are_json(self):
        # the real PowerShell / wevtutil / reg on the Windows CI runner, launchctl / sw_vers on macOS, systemctl on
        # Linux: whatever is missing or refused is written down, nothing raises, everything stays in the time limit
        started = time.monotonic()
        facts = lb.environment_facts()
        self.assertLess(time.monotonic() - started, lb.FACTS_DEADLINE + lb.FACT_TIMEOUT + 2)
        json.dumps(lb.clean_obj(facts))
        for key in ("os_name", "install", "disk", "app", "chrome"):
            self.assertIn(key, facts)
        if lb.oscompat.is_windows():
            for key in ("windows", "smart_app_control", "codeintegrity", "defender", "scheduled_task", "powershell"):
                self.assertIn(key, facts)
            self.assertTrue(facts["windows"].get("build"), facts["windows"])
        self.health_mock.assert_not_called()  # SERVING_PORT is unset outside the app


class Health(unittest.TestCase):
    def test_health_probe_against_a_local_server(self):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"status": "ok", "version": "v9.9.9"}).encode()
                self.send_response(200 if self.path == "/health" else 404)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = tests_support.ReplicaServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            port = srv.server_address[1]
            self.assertEqual(lb._health(port), {"answers": True, "status": 200, "version": "v9.9.9"})
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertFalse(lb._health(port)["answers"])

    def test_health_only_probed_inside_the_running_app(self):
        with patch.object(lb, "_health", return_value={"answers": True}) as h, patch.object(lb, "SERVING_PORT", None):
            self.assertIn("not checked", lb._app_port()["health"])
            h.assert_not_called()
        with patch.object(lb, "_health", return_value={"answers": True}) as h, patch.object(lb, "SERVING_PORT", 5123):
            out = lb._app_port()
            h.assert_called_once_with(5123)
            self.assertEqual(out["serving_port"], 5123)


class AppLogTimestamps(unittest.TestCase):
    ISO = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"

    def test_log_records_start_with_an_iso_date_time(self):
        import logging
        import app as appmod
        rec = logging.LogRecord("order-tracking", logging.INFO, __file__, 1, "checked %d orders", (3,), None)
        line = logging.Formatter(appmod.LOG_FORMAT, appmod.LOG_DATEFMT).format(rec)
        self.assertRegex(line, self.ISO + r"[+-]\d{4} INFO:order-tracking:checked 3 orders$")

    def test_printed_lines_get_a_date_time_too(self):
        import app as appmod
        buf = io.StringIO()
        s = appmod.StampedStream(buf)
        s.write("[JioMart] [21:50:44] [INFO] one\n[JioMart] two")
        s.write(" still two\n")
        s.write("2026-12-29T10:00:00+0530 INFO:x:already stamped\n")
        s.write("Traceback (most recent call last):\n  File \"x\"\n")
        lines = buf.getvalue().splitlines()
        self.assertEqual(len(lines), 5)
        for line in lines:
            self.assertRegex(line, self.ISO)
        self.assertTrue(lines[1].endswith("[JioMart] two still two"))
        self.assertEqual(lines[2], "2026-12-29T10:00:00+0530 INFO:x:already stamped")
        self.assertEqual(s.encoding, buf.encoding)

    def test_main_stamps_stdout_and_stderr(self):
        import inspect
        import app as appmod
        self.assertIn("stamp_console()", inspect.getsource(appmod.main))
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "stdout", out), patch.object(sys, "stderr", err):
            appmod.stamp_console()
            appmod.stamp_console()  # twice: still one stamp per line
            print("hello")
            sys.stderr.write("oops\n")
            self.assertIsInstance(sys.stdout, appmod.StampedStream)
        self.assertRegex(out.getvalue(), self.ISO + r"\S* hello\n$")
        self.assertRegex(err.getvalue(), self.ISO + r"\S* oops\n$")



class CodeIntegrity3033Names(unittest.TestCase):
    def test_3033_file_and_process_are_read(self):
        import log_bundle as LB
        xml = ci_event_3033("2027-01-01T06:22:45.58Z", DEV_HOME + r"\AppData\Local\Scalefox\python\cpython-3.12\python312.dll",
                            DEV_HOME + r"\AppData\Local\Scalefox\launcher-venv\Scripts\python.exe")
        ev = LB._parse_ci_events(xml)
        self.assertEqual(len(ev), 1)
        self.assertTrue(ev[0]["file"].endswith("python312.dll"))
        self.assertTrue(ev[0]["process"].endswith(r"launcher-venv\Scripts\python.exe"))


if __name__ == "__main__":
    unittest.main()
