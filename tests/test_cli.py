"""Installed commands and modules work from outside the source tree."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class InstalledCommandTests(unittest.TestCase):
    def test_all_public_commands_and_module_alternatives_show_help_outside_repository(self):
        entries = {
            "ecoflow-scan": "scan", "ecoflow-probe": "probe",
            "ecoflow-inspect": "protocol", "ecoflow-type7": "type7",
            "ecoflow-type7-session": "type7_auth", "ecoflow-account": "account_tool",
            "ecoflow-battery-sample": "battery_sample", "ecoflow-sample": None,
            "ecoflow-board": "board", "ecoflow-history": "board_history_query",
        }
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        with tempfile.TemporaryDirectory() as directory:
            for command, module in entries.items():
                invocations = [[str(Path(sys.executable).parent / command)]]
                if module:
                    invocations.append([sys.executable, "-m", f"ecoflow_ble.{module}"])
                for invocation in invocations:
                    with self.subTest(invocation=invocation):
                        result = subprocess.run(invocation + ["--help"], cwd=directory, env=env,
                                                capture_output=True, text=True, timeout=10)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertIn("usage:", result.stdout)
                        self.assertEqual(result.stderr, "")

    def test_installed_board_demo_works_narrow_and_without_color_outside_repository(self):
        env = dict(os.environ, NO_COLOR="1")
        env.pop("PYTHONPATH", None)
        with tempfile.TemporaryDirectory() as directory:
            for invocation in [[str(Path(sys.executable).parent / "ecoflow-board")],
                               [sys.executable, "-m", "ecoflow_ble.board"]]:
                result = subprocess.run(invocation + ["--demo", "--width", "24"], cwd=directory,
                                        env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("DEMO", result.stdout)
                self.assertNotIn("\033", result.stdout)
                self.assertEqual(result.stderr, "")
                self.assertTrue(all(len(line) <= 24 for line in result.stdout.splitlines()))
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_installed_account_command_rejects_private_arguments_without_echo(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([str(Path(sys.executable).parent / "ecoflow-account"),
                                     "--user-id", "synthetic-private-value"], cwd=directory,
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("synthetic-private-value", result.stdout + result.stderr)
