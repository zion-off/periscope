"""Unit tests for bin/periscope. Standard library only: `make test`."""

import contextlib
import importlib.machinery
import importlib.util
import io
import os
import pwd
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
_loader = importlib.machinery.SourceFileLoader("periscope", str(ROOT / "bin" / "periscope"))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
periscope = importlib.util.module_from_spec(_spec)
sys.modules["periscope"] = periscope  # dataclasses look the module up here
_loader.exec_module(periscope)


def healthy_raw():
    unit = {"LoadState": "loaded", "ActiveState": "active", "SubState": "running",
            "UnitFileState": "enabled", "NRestarts": "0"}
    return {
        "units": {s.name: dict(unit) for s in periscope.SERVICES},
        "cdp_version": {"Browser": "Chrome/158.0.1.2"},
        "tabs": 2,
        "vnc_banner": "RFB 003.008",
        "installed_chrome": "158.0.1.2",
        "profile_dir": "/home/u/.local/share/periscope/chrome-profile",
        "profile_exists": True,
        "profile_bytes": 1024,
        "disk_free_bytes": 50 * 1024 ** 3,
        "vnc_password_set": True,
        "fonts_missing": False,
        "memory": {"setting": "4G", "current": 1024 ** 3, "cap": 4 * 1024 ** 3, "oom_kills": 0,
                   "host_total": 32 * 1024 ** 3, "host_available": 12 * 1024 ** 3},
    }


ALICE = pwd.struct_passwd(("alice", "x", 1000, 1000, "", "/home/alice", "/bin/sh"))
BINARIES = {"xvnc": "/usr/bin/Xvnc", "openbox": "/usr/bin/openbox"}


def unit(name):
    """Render the named service's unit file for the test user."""
    service = next(s for s in periscope.SERVICES if s.name == name)
    return periscope.render_unit(service, ALICE, BINARIES)


def services(*names):
    return [s for s in periscope.SERVICES if s.name in names]


def run_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = periscope.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class ReportTests(unittest.TestCase):
    def test_healthy(self):
        report = periscope.build_report(healthy_raw())
        self.assertTrue(report["healthy"])
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["chrome"]["open_tabs"], 2)
        self.assertEqual(report["version"], periscope.__version__)

    def test_inactive_service_is_a_problem(self):
        raw = healthy_raw()
        raw["units"]["chrome"]["ActiveState"] = "failed"
        report = periscope.build_report(raw)
        self.assertFalse(report["healthy"])
        self.assertTrue(any("periscope-chrome.service is failed" in p for p in report["problems"]))

    def test_missing_unit_suggests_install(self):
        raw = healthy_raw()
        raw["units"]["vnc"] = {"LoadState": "not-found", "ActiveState": "inactive"}
        report = periscope.build_report(raw)
        self.assertTrue(any("periscope install" in p for p in report["problems"]))

    def test_unanswering_chrome_and_vnc(self):
        raw = healthy_raw()
        raw["cdp_version"] = None
        raw["vnc_banner"] = None
        problems = periscope.build_report(raw)["problems"]
        self.assertEqual(len(problems), 2)

    def test_vnc_refusing_connections_is_a_problem(self):
        raw = healthy_raw()
        raw["vnc_banner"] = "RFB 003.003"
        raw["vnc_refused"] = "Too many security failures"
        report = periscope.build_report(raw)
        self.assertFalse(report["healthy"])
        self.assertFalse(report["vnc"]["responding"])
        self.assertTrue(any("Too many security failures" in p for p in report["problems"]))

    def test_vnc_unit_does_not_blacklist_loopback(self):
        threshold = int(unit("vnc").split("-BlacklistThreshold=")[1].split()[0])
        self.assertGreater(threshold, 1000)  # 0 would block every connection

    def test_missing_window_manager_is_only_a_warning(self):
        raw = healthy_raw()
        raw["units"]["wm"] = {"LoadState": "not-found", "ActiveState": "inactive"}
        report = periscope.build_report(raw)
        self.assertTrue(report["healthy"])
        self.assertTrue(any("periscope-wm.service is not installed" in w for w in report["warnings"]))

    def test_missing_fonts_are_a_warning(self):
        raw = healthy_raw()
        raw["fonts_missing"] = True
        report = periscope.build_report(raw)
        self.assertTrue(report["healthy"])
        self.assertTrue(any("boxes instead of characters" in w for w in report["warnings"]))

    def test_fonts_missing_without_fontconfig(self):
        with mock.patch.object(periscope.shutil, "which", return_value=None):
            self.assertTrue(periscope.fonts_missing())

    def test_fonts_missing_when_a_check_matches_nothing(self):
        def fake_run(cmd, **kwargs):
            empty = cmd[1] == ":lang=bn"
            return mock.Mock(stdout="" if empty else "Some Font\n")
        with mock.patch.object(periscope.shutil, "which", return_value="/usr/bin/fc-list"), \
                mock.patch.object(periscope.subprocess, "run", side_effect=fake_run):
            self.assertTrue(periscope.fonts_missing())
        with mock.patch.object(periscope.shutil, "which", return_value="/usr/bin/fc-list"), \
                mock.patch.object(periscope.subprocess, "run",
                                  return_value=mock.Mock(stdout="Some Font\n")):
            self.assertFalse(periscope.fonts_missing())

    def test_stopped_window_manager_is_a_problem(self):
        raw = healthy_raw()
        raw["units"]["wm"]["ActiveState"] = "failed"
        self.assertFalse(periscope.build_report(raw)["healthy"])

    def test_pending_chrome_upgrade_is_a_warning(self):
        raw = healthy_raw()
        raw["installed_chrome"] = "159.0.0.0"
        report = periscope.build_report(raw)
        self.assertTrue(report["healthy"])
        self.assertTrue(any("restart chrome" in w for w in report["warnings"]))

    def test_restarts_and_low_disk_are_warnings(self):
        raw = healthy_raw()
        raw["units"]["chrome"]["NRestarts"] = "3"
        raw["disk_free_bytes"] = 1024
        report = periscope.build_report(raw)
        self.assertTrue(report["healthy"])
        self.assertEqual(len(report["warnings"]), 2)

    def test_render_without_color_has_no_escape_codes(self):
        text = periscope.render_status(periscope.build_report(healthy_raw()), periscope.Style(False))
        self.assertIn("healthy", text)
        self.assertNotIn("\033[", text)

    def test_render_error_only(self):
        text = periscope.render_status(None, periscope.Style(False), where="h",
                                       problems=["cannot connect"])
        self.assertIn("UNHEALTHY on h", text)
        self.assertIn("problem: cannot connect", text)


def fake_vnc_server(replies):
    """Serve one connection on a free loopback port, sending `replies` in order
    and reading the client's message between them. Returns the port."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve():
        conn, _ = server.accept()
        with conn, server:
            for i, reply in enumerate(replies):
                if i:
                    conn.recv(12)
                conn.sendall(reply)

    threading.Thread(target=serve, daemon=True).start()
    return server.getsockname()[1]


class VncProbeTests(unittest.TestCase):
    def test_normal_server(self):
        port = fake_vnc_server([b"RFB 003.008\n"])
        self.assertEqual(periscope.vnc_probe(port), ("RFB 003.008", None))

    def test_refusing_server(self):
        reason = b"Too many security failures"
        port = fake_vnc_server([b"RFB 003.003\n",
                                b"\0\0\0\0" + len(reason).to_bytes(4, "big") + reason])
        self.assertEqual(periscope.vnc_probe(port), ("RFB 003.003", reason.decode()))

    def test_nothing_listening(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        self.assertEqual(periscope.vnc_probe(port), (None, None))


class ServiceTests(unittest.TestCase):
    def test_resolve_defaults_to_all(self):
        self.assertEqual(periscope.resolve_services([]), list(periscope.SERVICES))

    def test_resolve_accepts_short_and_unit_names_in_dependency_order(self):
        names = [s.name for s in periscope.resolve_services(["periscope-chrome.service", "vnc", "chrome"])]
        self.assertEqual(names, ["vnc", "chrome"])

    def test_resolve_unknown_is_a_usage_error(self):
        with self.assertRaises(periscope.CLIError) as cm:
            periscope.resolve_services(["nope"])
        self.assertEqual(cm.exception.code, periscope.EXIT_USAGE)

    def test_resolve_uses_the_given_default(self):
        default = services("vnc", "chrome")
        self.assertEqual(periscope.resolve_services([], default=default), default)

    def test_vnc_brings_its_installed_dependents_along(self):
        vnc = services("vnc")
        everything = list(periscope.SERVICES)
        self.assertEqual([s.name for s in periscope.with_dependents(vnc, everything)],
                         ["vnc", "wm", "chrome"])
        no_wm = services("vnc", "chrome")
        self.assertEqual([s.name for s in periscope.with_dependents(vnc, no_wm)], ["vnc", "chrome"])

    def test_restarting_wm_leaves_chrome_alone(self):
        wm = services("wm")
        self.assertEqual(periscope.with_dependents(wm, list(periscope.SERVICES)), wm)

    def test_units_render_with_user_paths(self):
        vnc, wm, chrome = unit("vnc"), unit("wm"), unit("chrome")
        self.assertIn("User=alice", vnc)
        self.assertIn("-PasswordFile /home/alice/.config/periscope/vnc-passwd", vnc)
        self.assertIn("-localhost", vnc)
        self.assertIn("ExecStart=/usr/bin/openbox", wm)
        self.assertIn("Environment=DISPLAY=" + periscope.DISPLAY, wm)
        self.assertIn("--user-data-dir=/home/alice/.local/share/periscope/chrome-profile", chrome)
        self.assertNotIn("{", vnc + wm + chrome)

    def test_chrome_needs_the_display_but_only_wants_the_window_manager(self):
        chrome = unit("chrome")
        self.assertIn("Requires=periscope-vnc.service", chrome)
        self.assertIn("Wants=periscope-wm.service", chrome)
        self.assertNotIn("Requires=periscope-wm.service", chrome)

    def test_chrome_window_fills_the_display_with_or_without_a_window_manager(self):
        chrome = unit("chrome")
        width, height = periscope.GEOMETRY.split("x")
        self.assertIn("--start-maximized", chrome)
        self.assertIn("--window-position=0,0", chrome)
        self.assertIn("--window-size={},{}".format(width, height), chrome)

    def test_chrome_does_not_throttle_background_tabs(self):
        chrome = unit("chrome")
        for flag in ("--disable-background-timer-throttling",
                     "--disable-backgrounding-occluded-windows",
                     "--disable-renderer-backgrounding"):
            self.assertIn(flag, chrome)

    def test_parse_properties(self):
        self.assertEqual(periscope.parse_properties("A=1\nB=x=y\njunk\n"), {"A": "1", "B": "x=y"})


GIB = 1024 ** 3


class MemoryTests(unittest.TestCase):
    def test_chrome_unit_caps_memory_and_survives_a_killed_tab(self):
        self.assertIn("\nMemoryMax=4G\n", unit("chrome"))
        self.assertIn("\nOOMPolicy=continue\n", unit("chrome"))
        service = next(s for s in periscope.SERVICES if s.name == "chrome")
        self.assertIn("\nMemoryMax=25%\n", periscope.render_unit(service, ALICE, BINARIES, "25%"))
        self.assertNotIn("MemoryMax", unit("vnc") + unit("wm"))

    def test_parse_size(self):
        for text, want in (("4G", "4G"), ("4g", "4G"), ("4GB", "4G"), ("4GiB", "4G"),
                           ("3500M", "3500M"), ("1.5G", "1.5G"), ("25%", "25%"),
                           ("4294967296", "4294967296"), ("infinity", "infinity")):
            self.assertEqual(periscope.parse_size(text), want, text)
        for text in ("", "abc", "0", "0G", "-1G", "150%", "4X", "4 G"):
            with self.assertRaises(periscope.argparse.ArgumentTypeError, msg=text):
                periscope.parse_size(text)

    def test_size_bytes(self):
        self.assertEqual(periscope.size_bytes("4G", None), 4 * GIB)
        self.assertEqual(periscope.size_bytes("512M", None), 512 * 1024 ** 2)
        self.assertEqual(periscope.size_bytes("25%", 32 * GIB), 8 * GIB)
        self.assertIsNone(periscope.size_bytes("25%", None))
        self.assertIsNone(periscope.size_bytes("infinity", 32 * GIB))

    def test_default_cap_is_4g_or_half_of_a_small_host(self):
        self.assertEqual(periscope.default_chrome_memory(32 * GIB), "4G")
        self.assertEqual(periscope.default_chrome_memory(8 * GIB), "4G")
        self.assertEqual(periscope.default_chrome_memory(4 * GIB), "50%")
        self.assertEqual(periscope.default_chrome_memory(None), "4G")

    def test_unit_memory_setting(self):
        self.assertEqual(periscope.unit_memory_setting(unit("chrome")), "4G")
        self.assertIsNone(periscope.unit_memory_setting(unit("vnc")))
        self.assertIsNone(periscope.unit_memory_setting(None))

    def test_changing_only_the_cap_needs_no_restart(self):
        service = next(s for s in periscope.SERVICES if s.name == "chrome")
        old = unit("chrome")
        self.assertFalse(periscope.needs_restart(old, periscope.render_unit(
            service, ALICE, BINARIES, "8G")))
        # Units from before periscope capped memory gain only the cap and comments.
        uncapped = "\n".join(line for line in old.splitlines()
                             if not line.startswith(periscope.LIVE_UNIT_KEYS + ("#",)))
        self.assertFalse(periscope.needs_restart(uncapped, old))
        self.assertTrue(periscope.needs_restart(old, old.replace("--no-first-run ", "")))
        self.assertTrue(periscope.needs_restart(None, old))

    def test_meminfo(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as fh:
            fh.write("MemTotal:       32137600 kB\nMemFree: 1 kB\nMemAvailable:   11311448 kB\n")
        self.addCleanup(os.unlink, fh.name)
        self.assertEqual(periscope.meminfo(fh.name),
                         {"MemTotal": 32137600 * 1024, "MemAvailable": 11311448 * 1024})
        self.assertEqual(periscope.meminfo("/nonexistent"), {})

    def test_to_bytes(self):
        self.assertEqual(periscope.to_bytes("4294967296"), 4 * GIB)
        for value in ("infinity", "[not set]", "18446744073709551615", "", None):
            self.assertIsNone(periscope.to_bytes(value))

    def test_healthy_memory_has_no_warnings(self):
        report = periscope.build_report(healthy_raw())
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["memory"]["cap_bytes"], 4 * GIB)

    def test_memory_warnings(self):
        mem = healthy_raw()["memory"]
        cases = (
            (dict(cap=None), "no memory cap"),
            (dict(current=int(3.9 * GIB)), "of its 4.0 GiB memory cap"),
            (dict(oom_kills=2), "reached its memory cap 2 time(s)"),
            (dict(host_available=GIB), "only 1.0 GiB of 32.0 GiB memory available"),
        )
        for change, text in cases:
            _, warnings = periscope.memory_report(dict(mem, **change))
            self.assertEqual(len(warnings), 1, change)
            self.assertIn(text, warnings[0])

    def test_missing_cap_suggests_the_command_that_can_set_it(self):
        _, warnings = periscope.memory_report({"cap": None, "setting": None})
        self.assertIn("run `periscope install`", warnings[0])
        _, warnings = periscope.memory_report({"cap": None, "setting": "infinity"})
        self.assertIn("run `periscope memory SIZE`", warnings[0])

    def test_missing_cap_is_not_reported_when_chrome_is_not_installed(self):
        _, warnings = periscope.memory_report({"cap": None}, installed=False)
        self.assertEqual(warnings, [])

    def test_memory_row(self):
        report, _ = periscope.memory_report(dict(healthy_raw()["memory"], setting="25%"))
        self.assertEqual(periscope.memory_rows(report), [(
            "Memory", "Chrome 1.0 GiB of its 4.0 GiB cap (MemoryMax=25%), reached 0 times; "
                      "host 12.0 GiB of 32.0 GiB available")])
        report, _ = periscope.memory_report({"current": GIB})
        self.assertIn("Chrome 1.0 GiB, no cap", periscope.memory_rows(report)[0][1])

    def test_status_renders_memory_and_tolerates_older_hosts(self):
        report = periscope.build_report(healthy_raw())
        self.assertIn("Memory", periscope.render_status(report, periscope.Style(False)))
        del report["memory"]
        self.assertNotIn("Memory", periscope.render_status(report, periscope.Style(False)))

    def test_memory_size_is_validated_by_the_parser(self):
        code, _, err = run_main("--host=", "memory", "lots")
        self.assertEqual(code, 2)
        self.assertIn("invalid size", err)


class PasswordTests(unittest.TestCase):
    def test_length_limits(self):
        periscope.check_password("abcdef")
        periscope.check_password("abcdefgh")
        for bad in ("abcde", "abcdefghi"):
            with self.assertRaises(periscope.CLIError):
                periscope.check_password(bad)

    def test_generated_password_is_valid(self):
        password = periscope.generate_password()
        periscope.check_password(password)
        self.assertTrue(password.isalnum())


class ClientTests(unittest.TestCase):
    def test_strip_host_option(self):
        self.assertEqual(
            periscope.strip_host_option(["--host", "a", "status", "--host=b", "-q"]),
            ["status", "-q"])

    def test_remote_cli_quotes_arguments_and_forces_local(self):
        settings = periscope.Settings(host="h", local_vnc_port=5901, local_cdp_port=9222,
                                      remote_command="~/.local/bin/periscope", sources={},
                                      path=Path("/x"))
        remote = periscope.Remote(periscope.Context(color="never"), settings)
        self.assertEqual(remote.cli(["logs", "--since", "1 hour ago"]),
                         "~/.local/bin/periscope --host= logs --since '1 hour ago'")

    def test_remote_tty_sessions_use_a_term_the_host_knows(self):
        settings = periscope.Settings(host="h", local_vnc_port=5901, local_cdp_port=9222,
                                      remote_command="x", sources={}, path=Path("/x"))
        remote = periscope.Remote(periscope.Context(color="never"), settings)
        with mock.patch.dict(os.environ, {"TERM": "xterm-ghostty"}), \
                mock.patch.object(periscope.subprocess, "run") as run:
            remote.call("x logs", tty=True)
            self.assertEqual(run.call_args.kwargs["env"]["TERM"], "xterm-256color")
            remote.call("x status", tty=False)
            self.assertIsNone(run.call_args.kwargs["env"])  # inherit the environment as is
            self.assertEqual(os.environ["TERM"], "xterm-ghostty")  # ours is untouched

    def test_deploy_leaves_a_linked_install_alone(self):
        settings = periscope.Settings(host="h", local_vnc_port=5901, local_cdp_port=9222,
                                      remote_command="~/.local/bin/periscope", sources={},
                                      path=Path("/x"))
        err = io.StringIO()
        remote = periscope.Remote(periscope.Context(color="never", err=err), settings)
        linked = mock.Mock(returncode=0, stdout="linked /home/u/periscope/bin/periscope\n")
        with mock.patch.object(remote, "call", return_value=linked) as call:
            periscope.deploy(remote.ctx, remote)
        self.assertIn('if [ -L "$dest" ]', call.call_args.args[0])
        self.assertIn("not copied", err.getvalue())
        self.assertIn("/home/u/periscope/bin/periscope", err.getvalue())

    def test_remote_requires_a_host(self):
        settings = periscope.Settings(host=None, local_vnc_port=1, local_cdp_port=2,
                                      remote_command="x", sources={}, path=Path("/x"))
        with self.assertRaises(periscope.CLIError):
            periscope.Remote(periscope.Context(color="never"), settings)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.tmp.name})
        patcher.start()
        os.environ.pop("PERISCOPE_HOST", None)
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_defaults(self):
        s = periscope.load_settings(None)
        self.assertIsNone(s.host)
        self.assertEqual((s.local_vnc_port, s.local_cdp_port), (5901, 9222))
        self.assertEqual(s.sources["local_vnc_port"], "default")

    def test_precedence_flag_over_env_over_file(self):
        periscope.save_config_value(periscope.config_path(), "host", "from-file")
        self.assertEqual(periscope.load_settings(None).host, "from-file")
        with mock.patch.dict(os.environ, {"PERISCOPE_HOST": "from-env"}):
            self.assertEqual(periscope.load_settings(None).host, "from-env")
            s = periscope.load_settings("from-flag")
            self.assertEqual((s.host, s.sources["host"]), ("from-flag", "--host"))
            self.assertIsNone(periscope.load_settings("").host)  # '' means this machine

    def test_save_keeps_other_keys(self):
        path = periscope.config_path()
        periscope.save_config_value(path, "local_vnc_port", "6000")
        periscope.save_config_value(path, "host", "h")
        s = periscope.load_settings(None)
        self.assertEqual((s.host, s.local_vnc_port), ("h", 6000))

    def test_bad_port_is_a_usage_error(self):
        periscope.save_config_value(periscope.config_path(), "local_cdp_port", "lots")
        with self.assertRaises(periscope.CLIError) as cm:
            periscope.load_settings(None)
        self.assertEqual(cm.exception.code, periscope.EXIT_USAGE)


class OutputTests(unittest.TestCase):
    def test_color_choice(self):
        tty = mock.Mock(isatty=lambda: True)
        pipe = mock.Mock(isatty=lambda: False)
        with mock.patch.dict(os.environ, {"TERM": "xterm"}, clear=True):
            self.assertTrue(periscope.color_enabled("auto", tty))
            self.assertFalse(periscope.color_enabled("auto", pipe))
            self.assertTrue(periscope.color_enabled("always", pipe))
            self.assertFalse(periscope.color_enabled("never", tty))
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
            self.assertFalse(periscope.color_enabled("auto", tty))

    def test_human_bytes(self):
        self.assertEqual(periscope.human_bytes(512), "512 B")
        self.assertEqual(periscope.human_bytes(1536), "1.5 KiB")
        self.assertEqual(periscope.human_bytes(None), "?")


class CommandLineTests(unittest.TestCase):
    def test_version(self):
        code, out, _ = run_main("--version")
        self.assertEqual((code, out.strip()), (0, "periscope " + periscope.__version__))

    def test_missing_and_unknown_commands_are_usage_errors(self):
        for argv in ((), ("bogus",), ("status", "--bogus")):
            code, _, err = run_main(*argv)
            self.assertEqual(code, periscope.EXIT_USAGE, argv)
            self.assertIn("--help", err)

    def test_abbreviated_options_are_rejected(self):
        code, _, _ = run_main("--ho", "x", "config")
        self.assertEqual(code, periscope.EXIT_USAGE)

    def test_global_options_work_after_the_command(self):
        args = periscope.build_parser().parse_args(["--color", "always", "status", "-q"])
        self.assertEqual((args.color, args.quiet), ("always", True))
        args = periscope.build_parser().parse_args(["-v", "status"])
        self.assertTrue(args.verbose)

    def test_quiet_and_verbose_conflict(self):
        code, _, _ = run_main("-q", "-v", "status")
        self.assertEqual(code, periscope.EXIT_USAGE)

    def test_every_command_has_help(self):
        for name in periscope.SUMMARY:
            code, out, _ = run_main(name, "--help")
            self.assertEqual(code, 0, name)
            self.assertIn("usage:", out)


class ScriptTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.exe = Path(self.dir.name) / "run.sh"
        self.exe.write_text("#!/bin/sh\n")
        self.exe.chmod(0o755)

    def build(self, command=("./run.sh", "--flag", "a b"), env=None, memory=None, path="/usr/bin"):
        return periscope.build_script("watcher", command, self.dir.name, env or {}, memory,
                                      ALICE, environ_path=path)

    def test_names_are_validated(self):
        for bad in ("", "Watch", "-x", "a b", "a" * 33, "../x"):
            with self.assertRaises(periscope.CLIError, msg=bad):
                periscope.check_script_name(bad)
        self.assertEqual(periscope.check_script_name("apt_watch-2"), "apt_watch-2")

    def test_relative_command_resolves_against_the_working_directory(self):
        script = self.build()
        self.assertEqual(script.command, (str(self.exe), "--flag", "a b"))

    def test_symlinked_interpreters_are_not_resolved(self):
        link = Path(self.dir.name) / "python"
        link.symlink_to(self.exe)
        self.assertEqual(self.build(("python",), path=self.dir.name).command[0], str(link))
        self.assertEqual(self.build(("./python",)).command[0], str(link))

    def test_missing_or_empty_command_is_an_error(self):
        with self.assertRaises(periscope.CLIError):
            self.build(("./nope",))
        with self.assertRaises(periscope.CLIError) as ctx:
            self.build(())
        self.assertEqual(ctx.exception.code, periscope.EXIT_USAGE)

    def test_path_gets_local_bin_and_can_be_overridden(self):
        self.assertEqual(self.build().env["PATH"], "/usr/bin:/home/alice/.local/bin")
        self.assertEqual(self.build(path="/usr/bin:/home/alice/.local/bin").env["PATH"],
                         "/usr/bin:/home/alice/.local/bin")
        self.assertEqual(self.build(env={"PATH": "/x"}).env["PATH"], "/x")

    def test_unit_follows_chrome_and_runs_as_the_user(self):
        text = periscope.render_script_unit(self.build(memory="1G"), ALICE)
        for line in ("Requires=periscope-chrome.service", "After=periscope-chrome.service",
                     "PartOf=periscope-chrome.service", "User=alice", "Restart=always",
                     "MemoryMax=1G", "WantedBy=multi-user.target",
                     'Environment="PATH=/usr/bin:/home/alice/.local/bin"'):
            self.assertIn(line + "\n", text)
        self.assertIn('ExecStart={} --flag "a b"\n'.format(self.exe), text)
        self.assertNotIn("MemoryMax", periscope.render_script_unit(self.build(), ALICE))

    def test_special_characters_are_escaped_for_systemd(self):
        self.assertEqual(periscope.systemd_quote("50%"), "50%%")
        self.assertEqual(periscope.systemd_quote("$HOME"), "$$HOME")
        self.assertEqual(periscope.systemd_quote('say "hi"'), '"say \\"hi\\""')
        self.assertEqual(periscope.systemd_quote(""), '""')
        self.assertEqual(periscope.systemd_environment("K", 'a"b%'), 'Environment="K=a\\"b%%"\n')

    def test_unit_round_trips_through_its_data_line(self):
        script = self.build(env={"TOKEN": "x y"}, memory="2G")
        text = periscope.render_script_unit(script, ALICE)
        self.assertEqual(periscope.parse_script_unit("watcher", text), script)
        self.assertIsNone(periscope.parse_script_unit("watcher", "[Unit]\n"))
        self.assertIsNone(periscope.parse_script_unit("watcher", None))

    def test_command_after_double_dash_is_not_parsed_as_options(self):
        args = periscope.parse_args(["script", "add", "w", "--cwd", "/x", "--env", "A=b", "--",
                                     "python", "-u", "w.py", "--cwd", "--help"])
        self.assertEqual(args.script_command, ["python", "-u", "w.py", "--cwd", "--help"])
        self.assertEqual((args.name, args.cwd, args.env), ("w", "/x", [("A", "b")]))
        self.assertEqual(periscope.parse_args(["script", "add", "w"]).script_command, [])

    def test_env_assignments_are_validated(self):
        self.assertEqual(periscope.parse_env_assignment("A=b=c"), ("A", "b=c"))
        for bad in ("A", "1A=b", "=b"):
            with self.assertRaises(Exception):
                periscope.parse_env_assignment(bad)

    def test_bare_script_command_lists(self):
        with mock.patch.object(periscope, "installed_scripts", return_value=[]), \
                mock.patch.object(periscope, "require_host_platform"):
            code, _, err = run_main("--host=", "script")
        self.assertEqual(code, 0)
        self.assertIn("no scripts", err)

    def test_unknown_script_is_a_usage_error(self):
        with mock.patch.object(periscope, "installed_scripts", return_value=[]):
            with self.assertRaises(periscope.CLIError) as ctx:
                periscope.resolve_scripts(["nope"])
        self.assertEqual(ctx.exception.code, periscope.EXIT_USAGE)

    def test_forwarding_leaves_the_scripts_own_host_option_alone(self):
        argv = ["--host", "box", "script", "add", "w", "--cwd", "/x", "--", "python", "w.py",
                "--host", "db", "--host=x"]
        self.assertEqual(periscope.strip_host_option(argv),
                         ["script", "add", "w", "--cwd", "/x", "--", "python", "w.py",
                          "--host", "db", "--host=x"])

    def test_adding_over_ssh_needs_an_explicit_cwd(self):
        with mock.patch.object(periscope, "forward") as forward:
            code, _, err = run_main("--host", "box", "script", "add", "w", "--", "python")
            self.assertEqual(code, periscope.EXIT_USAGE)
            self.assertIn("--cwd", err)
            forward.assert_not_called()
            forward.return_value = 0
            self.assertEqual(run_main("--host", "box", "script", "add", "w", "--cwd", "/x",
                                      "--", "python")[0], 0)

    def test_working_directory_only_doubles_percent(self):
        cwd = Path(self.dir.name) / "a b$c%d"
        cwd.mkdir()
        (cwd / "run.sh").write_text("#!/bin/sh\n")
        (cwd / "run.sh").chmod(0o755)
        script = periscope.build_script("w", ["./run.sh"], str(cwd), {}, None, ALICE,
                                        environ_path="/usr/bin")
        text = periscope.render_script_unit(script, ALICE)
        self.assertIn("WorkingDirectory={}/a b$c%%d\n".format(self.dir.name), text)

    def test_control_characters_are_rejected(self):
        for kwargs in ({"command": ("./run.sh", "a\nb")}, {"env": {"K": "a\nExecStart=x"}}):
            with self.assertRaises(periscope.CLIError):
                self.build(**kwargs)

    def test_damaged_unit_is_still_listed_so_it_can_be_removed(self):
        unit_dir = Path(self.dir.name)
        (unit_dir / "periscope-script-old.service").write_text("[Unit]\n")
        with mock.patch.object(periscope, "UNIT_DIR", unit_dir):
            self.assertEqual([s.name for s in periscope.installed_scripts()], ["old"])

    def test_uninstall_removes_scripts_before_chrome(self):
        unit_dir = Path(self.dir.name)
        (unit_dir / "periscope-chrome.service").write_text("")
        script = self.build()
        (unit_dir / script.unit).write_text(periscope.render_script_unit(script, ALICE))
        with mock.patch.object(periscope, "UNIT_DIR", unit_dir), \
                mock.patch.object(periscope, "require_host_platform"), \
                mock.patch.object(periscope, "target_user", return_value=ALICE):
            code, _, err = run_main("--host=", "--dry-run", "uninstall", "-y")
        self.assertEqual(code, 0)
        self.assertLess(err.index(script.unit), err.index("periscope-chrome.service"))

    def test_journal_cap_is_written_once(self):
        conf = Path(self.dir.name) / "journald.conf.d" / "periscope.conf"
        ctx = mock.Mock()
        with mock.patch.object(periscope, "JOURNAL_DROPIN", conf), \
                mock.patch.object(periscope, "write_root_file") as write:
            periscope.ensure_journal_cap(ctx)
            write.assert_called_once_with(ctx, conf, periscope.JOURNAL_CONF)
            conf.parent.mkdir()
            conf.write_text(periscope.JOURNAL_CONF)
            write.reset_mock()
            periscope.ensure_journal_cap(ctx)
            write.assert_not_called()
        self.assertIn("SystemMaxUse=100M", periscope.JOURNAL_CONF)

    def test_monitor_restarts_itself_when_its_script_changes(self):
        script = Path(self.dir.name) / "periscope"
        script.write_text("x = 1\n")
        stamp = periscope.file_stamp(script)
        err = io.StringIO()
        ctx = periscope.Context(color="never", err=err)
        with mock.patch.object(periscope.os, "execv") as execv:
            self.assertEqual(periscope.restart_if_updated(ctx, script, stamp), stamp)
            execv.assert_not_called()  # unchanged

            script.write_text("x = (\n")  # a broken or half-written update
            os.utime(script, ns=(1, 1))
            broken = periscope.restart_if_updated(ctx, script, stamp)
            execv.assert_not_called()
            self.assertIn("still running the previous version", err.getvalue())

            script.write_text("x = 2\n")
            os.utime(script, ns=(2, 2))
            with mock.patch.object(periscope.sys, "argv", ["periscope", "--host=", "monitor"]):
                periscope.restart_if_updated(ctx, script, broken)
            execv.assert_called_once_with(
                sys.executable, [sys.executable, str(script), "--host=", "monitor"])

    def test_monitor_announces_once_and_reports_recovery(self):
        issues = {"problem: a": "a is down"}
        step = periscope.monitor_step
        self.assertEqual(step(set(), issues), [("problem: a", "a is down")])
        self.assertEqual(step({"problem: a"}, issues), [])
        self.assertEqual([k for k, _ in step({"problem: a"}, {})], ["recovered"])
        self.assertEqual(step(set(), {}), [])

    def test_monitor_remembers_announced_problems_across_restarts(self):
        sent = []
        report = {"problems": [], "scripts": [{"name": "w", "active": "inactive"}]}
        ctx = periscope.Context(color="never", quiet=True, verbose=False, dry_run=False)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.dir.name}), \
                mock.patch.object(periscope, "gather"), \
                mock.patch.object(periscope, "build_report", side_effect=lambda raw: dict(report)), \
                mock.patch.object(periscope, "send_notification",
                                  side_effect=lambda c, m, *a: sent.append(m)):
            periscope.monitor_once(ctx, periscope.load_announced(ctx), "cmd")
            periscope.monitor_once(ctx, periscope.load_announced(ctx), "cmd")
            self.assertEqual(len(sent), 1)
            self.assertIn("script 'w' is inactive", sent[0])
            report["scripts"] = []
            periscope.monitor_once(ctx, periscope.load_announced(ctx), "cmd")
            self.assertIn("recovered", sent[1])
            self.assertEqual(periscope.load_announced(ctx), set())

    def test_monitor_ignores_an_unreadable_state_file(self):
        err = io.StringIO()
        ctx = periscope.Context(color="never", err=err)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.dir.name}):
            path = periscope.monitor_state_path()
            path.parent.mkdir(parents=True)
            path.write_text("{not json")
            self.assertEqual(periscope.load_announced(ctx), set())
            path.write_text('{"script: w": 1}')
            self.assertEqual(periscope.load_announced(ctx), set())
        self.assertIn("will be announced again", err.getvalue())

    def test_monitor_issues_include_stopped_scripts(self):
        report = {"problems": ["chrome is inactive"],
                  "scripts": [{"name": "w", "active": "failed"}, {"name": "ok", "active": "active"}]}
        self.assertEqual(set(periscope.monitor_issues(report)), {"problem: chrome is inactive",
                                                                 "script: w"})

    def test_monitor_once_sends_recovery_after_everything_clears(self):
        notified, sent = set(), []
        report = {"problems": ["chrome down"], "scripts": []}
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.dir.name}), \
                mock.patch.object(periscope, "gather"), \
                mock.patch.object(periscope, "build_report", side_effect=lambda raw: dict(report)), \
                mock.patch.object(periscope, "send_notification",
                                  side_effect=lambda c, m, *a: sent.append(m)):
            ctx = periscope.Context(color="never", quiet=True, verbose=False, dry_run=False)
            periscope.monitor_once(ctx, notified, "cmd")
            periscope.monitor_once(ctx, notified, "cmd")
            report["problems"] = []
            periscope.monitor_once(ctx, notified, "cmd")
            periscope.monitor_once(ctx, notified, "cmd")
        self.assertEqual(len(sent), 2)
        self.assertIn("chrome down", sent[0])
        self.assertIn("recovered", sent[1])
        self.assertEqual(notified, set())

    def test_notify_command_gets_message_on_stdin_and_in_environment(self):
        out = Path(self.dir.name) / "out"
        periscope.send_notification('cat > "{0}"; echo "$PERISCOPE_TITLE" >> "{0}"'.format(out),
                                    "hello", "t")
        self.assertEqual(out.read_text(), "hellot\n")
        with self.assertRaises(periscope.CLIError):
            periscope.send_notification("exit 3", "x")

    def test_notify_set_survives_percent_and_dollar(self):
        conf = Path(self.dir.name) / "config"
        with mock.patch.object(periscope, "config_path", return_value=conf):
            run_main("--host=", "notify", "--set", "echo 50% $PERISCOPE_MESSAGE")
            self.assertEqual(periscope.notify_command(), "echo 50% $PERISCOPE_MESSAGE")
            self.assertEqual(run_main("--host=", "notify", "--test")[0], 0)

    def test_status_warns_about_scripts_that_are_not_running(self):
        raw = healthy_raw()
        entry = {"name": "w", "unit": "periscope-script-w.service", "active": "failed",
                 "enabled": "enabled"}
        raw["scripts"] = [entry, dict(entry, name="v", active="active", enabled="disabled")]
        report = periscope.build_report(raw)
        self.assertTrue(report["healthy"])  # a broken script doesn't make Chrome unhealthy
        self.assertEqual(len(report["warnings"]), 2)
        self.assertIn("script logs w", report["warnings"][0])
        self.assertIn("at boot", report["warnings"][1])
        self.assertIn("Scripts", periscope.render_status(report, periscope.Style(False)))
        self.assertEqual(periscope.build_report(healthy_raw())["scripts"], [])


if __name__ == "__main__":
    unittest.main()
