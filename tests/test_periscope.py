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


if __name__ == "__main__":
    unittest.main()
