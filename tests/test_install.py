"""Install entry-point tests with a disposable HOME and no system writes."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WIDGET = ("manifest.json", "SensorWidget.qml", "SensorPanel.qml", "Model.js", "collector.py", "dram-ics.tsv", "i18n/en.json")


class InstallTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.log = self.home / "calls"
        self.plugin = self.home / ".config/omarchy/plugins/typhoon.hwinfo"
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.stub("omarchy-shell", 'printf "shell %s\\n" "$*" >> "$HOME/calls"; [[ $* == "shell ping" ]] && printf "ok\\n"; exit 0')
        self.stub("omarchy", '''
            printf 'omarchy %s\\n' "$*" >> "$HOME/calls"
            case "$*" in
                'plugin validate '*) [[ -f $3/manifest.json && -f $3/collector.py ]];;
                'plugin list --json')
                    [[ -f "$HOME/.config/omarchy/plugins/typhoon.hwinfo/manifest.json" ]] || exit 0
                    enabled=false
                    if [[ -e "$HOME/widget-enabled" ]]; then enabled=true; fi
                    printf '[{"id":"typhoon.hwinfo","enabled":%s}]\\n' "$enabled";;
                'plugin enable typhoon.hwinfo --section right')
                    [[ ! -e "$HOME/enable-fails" ]]
                    if [[ ! -e "$HOME/enable-noop" ]]; then touch -- "$HOME/widget-enabled"; fi;;
                'restart shell') exit 0;;
                *) exit 88;;
            esac
        ''')
        self.stub("sudo", 'printf "unexpected sudo\\n" >> "$HOME/calls"; exit 90')

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/usr/bin/bash\nset -eu\n" + body + "\n")
        path.chmod(0o755)

    def run_installer(self, *args):
        self.assertTrue((ROOT / "install.sh").is_file(), "supported installer is missing")
        env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin", "TMPDIR": str(self.home), "LC_ALL": "C"}
        return subprocess.run(["/usr/bin/bash", ROOT / "install.sh", *args], cwd=self.home, env=env,
                              capture_output=True, text=True, timeout=15, check=False)

    def check_widget(self):
        for name in WIDGET:
            self.assertEqual((self.plugin / name).read_bytes(), (ROOT / name).read_bytes(), name)

    def stub_system_install(self):
        version = json.loads((ROOT / "manifest.json").read_text())["version"]
        self.stub("makepkg", f'touch -- "$PKGDEST/omarchy-hwinfo-rapl-{version}-1-x86_64.pkg.tar.zst"')
        self.stub("pacman", f'''
            if [[ $1 == -Q ]]; then [[ -e "$HOME/package-installed" ]]; else [[ $1 == -Qp ]]; fi
            printf '%s\\n' 'omarchy-hwinfo-rapl {version}-1'
        ''')
        self.stub("sudo", '''
            case "$*" in
                '-- /usr/bin/pacman -U -- '*)
                    [[ -f $5 ]]; touch -- "$HOME/package-installed"; printf 'package installed\\n' >> "$HOME/calls";;
                '-- /usr/bin/systemctl enable --now omarchy-hwinfo-rapl.timer')
                    [[ -e "$HOME/package-installed" && ! -e "$HOME/timer-fails" ]]
                    touch -- "$HOME/timer-active"; printf 'sampler activated\\n' >> "$HOME/calls";;
                '-- /usr/bin/systemctl enable --now omarchy-hwinfo-rapl.timer omarchy-hwinfo-memory.timer')
                    [[ -e "$HOME/package-installed" && ! -e "$HOME/timer-fails" ]]
                    touch -- "$HOME/timer-active"; printf 'timer activated\\n' >> "$HOME/calls";;
                *) exit 91;;
            esac
        ''')
        self.stub("systemctl", '''
            [[ -e "$HOME/timer-active" ]]
            case "$*" in
                'is-enabled --quiet omarchy-hwinfo-rapl.timer'|'is-enabled --quiet omarchy-hwinfo-memory.timer') ;;
                'is-active --quiet omarchy-hwinfo-rapl.timer') ;;
                'is-active --quiet omarchy-hwinfo-memory.timer') [[ ! -e "$HOME/memory-timer-inactive" ]];;
                'show --property=ConditionResult --value omarchy-hwinfo-memory.timer') cat "$HOME/memory-timer-inactive";;
                *) exit 92;;
            esac
        ''')

    def test_sampler_only_needs_no_omarchy_session_or_memory_timer(self):
        self.stub_system_install()
        self.stub("omarchy", "exit 96")
        self.stub("omarchy-shell", "exit 96")
        result = self.run_installer("--sampler-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.plugin.exists())
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["package installed", "sampler activated"])
        (self.home / "timer-fails").touch()
        self.assertNotEqual(self.run_installer("--sampler-only").returncode, 0)

    def test_readers_only_enables_both_timers_without_a_desktop(self):
        self.stub_system_install()
        self.stub("omarchy", "exit 96")
        self.stub("omarchy-shell", "exit 96")
        result = self.run_installer("--readers-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.plugin.exists())
        self.assertEqual(self.log.read_text().splitlines(), ["package installed", "timer activated"])
        inactive = self.home / "memory-timer-inactive"
        inactive.write_text("yes\n")
        self.assertNotEqual(self.run_installer("--readers-only").returncode, 0)
        inactive.write_text("no\n")
        self.assertEqual(self.run_installer("--readers-only").returncode, 0)
        self.assertFalse(self.plugin.exists())

    def test_package_stages_the_unprivileged_umc_reader(self):
        self.stub_system_install()
        self.stub("makepkg", '''
            [[ -s "$SRCDEST/umc-reader.c" ]] || { printf 'missing UMC source\\n' >&2; exit 1; }
            source "$SRCDEST/PKGBUILD"
            [[ " ${source[*]} " == *" umc-reader.c "* ]]
            touch "$PKGDEST/$pkgname-$pkgver-$pkgrel-x86_64.pkg.tar.zst"
        ''')
        result = self.run_installer("--build-package", str(self.home / "archives"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.log.exists())

    def test_widget_only_install_enables_once_without_administrator(self):
        result = self.run_installer("--widget-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.check_widget()
        repeat = self.run_installer("--widget-only")
        self.assertEqual(repeat.returncode, 0, repeat.stderr)
        self.assertNotIn("omarchy plugin enable", repeat.stderr)
        calls = self.log.read_text().splitlines()
        self.assertEqual(calls.count("omarchy plugin enable typhoon.hwinfo --section right"), 1)
        self.assertNotIn("omarchy restart shell", calls)
        self.assertNotIn("unexpected sudo", calls)

    def test_reinstall_reports_missing_bar_entry_without_reenabling(self):
        self.assertEqual(self.run_installer("--widget-only").returncode, 0)
        enabled = self.home / "widget-enabled"
        enabled.unlink()
        result = self.run_installer("--widget-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("omarchy plugin enable typhoon.hwinfo", result.stderr)
        self.assertFalse(enabled.exists())
        self.assertNotIn("omarchy restart shell", self.log.read_text())

    def test_upgrade_preserves_previous_copy_and_keeps_bar_placement(self):
        self.plugin.mkdir(parents=True)
        original = {"id": "typhoon.hwinfo", "version": "1.2.2"}
        (self.plugin / "manifest.json").write_text(json.dumps(original))
        (self.plugin / "user-note").write_text("retain this\n")
        result = self.run_installer("--widget-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.check_widget()
        matches = list((self.home / ".config/omarchy").glob(".hwinfo-backup.*/user-note"))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].read_text(), "retain this\n")
        self.assertEqual(json.loads(matches[0].with_name("manifest.json").read_text()), original)
        calls = self.log.read_text().splitlines()
        self.assertEqual(calls.count("omarchy restart shell"), 1)
        self.assertIn("omarchy plugin enable typhoon.hwinfo", result.stderr)
        self.assertFalse(any("plugin enable" in call or "sudo" in call for call in calls))

    def test_fresh_install_resumes_registration_after_enable_failure(self):
        fail = self.home / "enable-fails"
        fail.touch()
        first = self.run_installer("--widget-only")
        self.assertNotEqual(first.returncode, 0, first.stdout)
        fail.unlink()
        retry = self.run_installer("--widget-only")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.check_widget()
        self.assertEqual(self.log.read_text().splitlines().count("omarchy plugin enable typhoon.hwinfo --section right"), 2)
        files = sorted(str(p.relative_to(self.plugin)) for p in self.plugin.rglob("*") if p.is_file())
        self.assertEqual(files, sorted(WIDGET))

    def test_full_install_activates_sampler_before_publishing_widget(self):
        self.stub_system_install()
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.check_widget()
        calls = self.log.read_text().splitlines()
        self.assertLess(calls.index("package installed"), calls.index("timer activated"))
        self.assertLess(calls.index("timer activated"), calls.index("shell shell rescanPlugins"))

    def test_memory_timer_may_only_stay_inactive_without_a_supported_controller(self):
        self.stub_system_install()
        inactive = self.home / "memory-timer-inactive"
        inactive.write_text("yes\n")
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse(self.plugin.exists())
        inactive.write_text("no\n")
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.check_widget()

    def test_memory_service_gets_read_only_files_and_no_capability(self):
        lines = (ROOT / "packaging/omarchy-hwinfo-memory.service").read_text().splitlines()
        self.assertEqual([line for line in lines if line.startswith("OpenFile=")], [
            f"OpenFile=/sys/bus/pci/devices/0000\\x3a{bus}\\x3a{device}.{function}/config:{bus}:read-only,graceful"
            for bus in ("7f", "ff")
            for device, functions in ((13, "2345"), (14, "0123"), (15, "01"), (16, "2345"), (17, "0123"), (18, "01"))
            for function in functions] + [
            f"OpenFile=/sys/bus/pci/devices/0000\\x3a{bus}\\x3a{device}.{function}/config:{bus}:read-only,graceful"
            for bus in ("3f", "7f", "bf", "ff")
            for device, functions in (("0f", "2345"), ("10", "0145"), ("1d", "2345"), ("1e", "0145"))
            for function in functions] + [
            f"OpenFile=/sys/bus/pci/devices/0000\\x3a00\\x3a{slot:02x}.2/config:k8-{slot:02x}:read-only,graceful"
            for slot in range(0x18, 0x20)])
        for unit in (lines, (ROOT / "packaging/omarchy-hwinfo-memory.timer").read_text().splitlines()):
            self.assertEqual([line for line in unit if line.startswith("ConditionPath")], [
                f"ConditionPathExists=|/sys/bus/pci/devices/0000:{slot}" for slot in
                ("7f:14.0", "ff:14.0", "3f:10.0", "7f:10.0", "bf:10.0", "ff:10.0", "00:18.2")])
        self.assertEqual([line for line in lines if "Capabilit" in line],
                         ["CapabilityBoundingSet=", "AmbientCapabilities="])
        self.assertIn("User=omarchy-hwinfo", lines)
        self.assertIn("NoNewPrivileges=yes", lines)

    def test_first_install_checks_registration_after_successful_enable_command(self):
        noop = self.home / "enable-noop"
        noop.touch()
        result = self.run_installer("--widget-only")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse((self.home / "widget-enabled").exists())
        noop.unlink()
        retry = self.run_installer("--widget-only")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertTrue((self.home / "widget-enabled").exists())

    def test_timer_failure_leaves_existing_widget_and_retry_upgrades(self):
        self.stub_system_install()
        self.plugin.mkdir(parents=True)
        original = '{"id":"typhoon.hwinfo","version":"1.2.2"}\n'
        (self.plugin / "manifest.json").write_text(original)
        fail = self.home / "timer-fails"
        fail.touch()
        first = self.run_installer()
        self.assertNotEqual(first.returncode, 0, first.stdout)
        self.assertEqual((self.plugin / "manifest.json").read_text(), original)
        self.assertNotIn("omarchy restart shell", self.log.read_text())
        fail.unlink()
        retry = self.run_installer()
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.check_widget()
        backups = list(self.plugin.parent.parent.glob(".hwinfo-backup.*/manifest.json"))
        self.assertEqual([p.read_text() for p in backups], [original])

    def test_refuses_foreign_or_linked_plugin_before_privileged_steps(self):
        self.plugin.mkdir(parents=True)
        original = '{"id":"somebody.else"}\n'
        (self.plugin / "manifest.json").write_text(original)
        first = self.run_installer()
        self.assertNotEqual(first.returncode, 0, first.stdout)
        self.assertEqual((self.plugin / "manifest.json").read_text(), original)
        aside = self.plugin.with_name("foreign")
        self.plugin.rename(aside)
        self.plugin.symlink_to(aside, target_is_directory=True)
        second = self.run_installer()
        self.assertNotEqual(second.returncode, 0, second.stdout)
        self.assertTrue(self.plugin.is_symlink())
        self.assertEqual((aside / "manifest.json").read_text(), original)
        calls = self.log.read_text() if self.log.exists() else ""
        self.assertNotIn("unexpected sudo", calls)


if __name__ == "__main__":
    unittest.main()
