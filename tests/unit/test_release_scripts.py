from __future__ import annotations

import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROMOTE_WORKFLOW = ROOT / ".github" / "workflows" / "promote-prod.yml"
UPDATE_SCRIPT = ROOT / "deploy" / "update.sh"


class PromoteWorkflowTests(unittest.TestCase):
    def test_prod_is_never_force_pushed(self):
        """AGENTS.md section 7.5: no force push, stop when branches diverge."""
        text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
        pushes = [line.strip() for line in text.splitlines() if "git push" in line]
        self.assertTrue(pushes, "workflow must still push the promoted commit")
        for line in pushes:
            self.assertNotRegex(line, r"--force|--force-with-lease|(\s|^)-f(\s|$)|\+HEAD|\+refs")

    def test_divergence_stops_the_release(self):
        text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
        match = re.search(r"else\n(?P<body>(?:\s+.*\n)+?)\s+fi", text)
        self.assertIsNotNone(match, "expected an else branch for diverged histories")
        self.assertIn("exit 1", match.group("body"))


@unittest.skipUnless(shutil.which("bash"), "bash is required")
class UpdateHealthWaitTests(unittest.TestCase):
    """wait_for_health must tolerate a slow start instead of triggering a rollback."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.bin = Path(self.temp.name) / "bin"
        self.bin.mkdir()
        self.counter = Path(self.temp.name) / "curl-calls"
        self.counter.write_text("0")

    def tearDown(self):
        self.temp.cleanup()

    def _script(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def _function_source(self) -> str:
        text = UPDATE_SCRIPT.read_text(encoding="utf-8")
        match = re.search(r"^wait_for_health\(\) \{\n.*?^\}\n", text, re.S | re.M)
        self.assertIsNotNone(match, "update.sh must define wait_for_health()")
        return match.group(0)

    def _run(self, *, fail_first: int, timeout: int):
        self._script("systemctl", "exit 0\n")
        self._script(
            "curl",
            f'n=$(($(cat "{self.counter}") + 1)); echo $n > "{self.counter}"\n'
            f'[ "$n" -gt {fail_first} ]\n',
        )
        script = (
            f'export PATH="{self.bin}:$PATH" SERVICE=svc HEALTH_URL=http://x '
            f"HEALTH_TIMEOUT={timeout} HEALTH_INTERVAL=0.05\n"
            + self._function_source()
            + "wait_for_health\n"
        )
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)

    def test_waits_until_the_service_answers(self):
        result = self._run(fail_first=3, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(int(self.counter.read_text()), 4)

    def test_fails_after_the_timeout(self):
        result = self._run(fail_first=10_000, timeout=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not become healthy", result.stderr)


if __name__ == "__main__":
    unittest.main()
