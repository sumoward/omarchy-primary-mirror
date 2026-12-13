"""Unit and CLI integration tests for omarchy-primary-mirror."""

from __future__ import annotations

from importlib.machinery import SourceFileLoader
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "omarchy-primary-mirror"


def load_mirror_module():
    loader = SourceFileLoader("omarchy_primary_mirror", str(SCRIPT_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


mirror = load_mirror_module()


class FakeClipboardBackend:
    def __init__(
        self,
        mime_types: list[str] | None = None,
        clipboard_data: bytes = b"",
        primary_data: bytes | None = None,
        force_truncated: bool = False,
    ) -> None:
        self.mime_types = list(mime_types or [])
        self.clipboard_data = clipboard_data
        self.primary_data = primary_data
        self.force_truncated = force_truncated
        self.writes: list[tuple[bytes, str]] = []
        self.read_mimes: list[str] = []

    def list_types(self) -> list[str]:
        return list(self.mime_types)

    def read_clipboard(self, mime_type: str, max_bytes: int) -> tuple[bytes, bool]:
        self.read_mimes.append(mime_type)
        if self.force_truncated or len(self.clipboard_data) > max_bytes:
            return self.clipboard_data[: max_bytes + 1], True
        return self.clipboard_data, False

    def read_primary(self, mime_type: str, max_bytes: int) -> bytes | None:
        return self.primary_data

    def write_primary(self, payload: bytes, mime_type: str = "text/plain;charset=utf-8") -> None:
        self.writes.append((payload, mime_type))
        self.primary_data = payload


class MirrorLogicTests(unittest.TestCase):
    def test_mirrors_utf8_text_plain(self) -> None:
        cfg = mirror.default_config()
        st = mirror.default_state()
        backend = FakeClipboardBackend(
            mime_types=["text/html", "text/plain;charset=utf-8"],
            clipboard_data="hello Omarchy ✨".encode("utf-8"),
        )
        res = mirror.mirror_once(cfg, st, backend, now_ts=1700000000)
        self.assertEqual(res.action, "mirrored")
        self.assertEqual(res.reason, "ok")
        self.assertEqual(len(backend.writes), 1)
        self.assertEqual(backend.writes[0][0], "hello Omarchy ✨".encode("utf-8"))
        self.assertEqual(st["mirrored_count"], 1)
        self.assertEqual(st["last_mirrored_at"], 1700000000)
        self.assertEqual(st["last_mirrored_hash"], res.digest)

    def test_skips_sensitive_kde_password_manager_hint(self) -> None:
        cfg = mirror.default_config()
        st = mirror.default_state()
        backend = FakeClipboardBackend(
            mime_types=["text/plain;charset=utf-8", "x-kde-passwordManagerHint"],
            clipboard_data=b"super-secret-password",
        )
        res = mirror.mirror_once(cfg, st, backend)
        self.assertEqual(res.action, "skipped")
        self.assertEqual(res.reason, "sensitive_mime")
        self.assertEqual(backend.writes, [])
        self.assertEqual(st["skipped_count"], 1)
        self.assertEqual(st["mirrored_count"], 0)

    def test_skips_sensitive_mime_case_insensitive_and_substring(self) -> None:
        cfg = mirror.default_config()
        st = mirror.default_state()
        for hint in [
            "APPLICATION/X-KDE-PASSWORDMANAGERHINT",
            "org.freedesktop.secret.item",
            "application/x-bitwarden",
            "x-1password-secret",
        ]:
            backend = FakeClipboardBackend(
                mime_types=["text/plain", hint],
                clipboard_data=b"secret",
            )
            res = mirror.mirror_once(cfg, st, backend)
            self.assertEqual(res.action, "skipped", hint)
            self.assertEqual(res.reason, "sensitive_mime", hint)
            self.assertEqual(backend.writes, [], hint)

    def test_allows_sensitive_mime_when_skip_sensitive_disabled(self) -> None:
        cfg = mirror.default_config()
        cfg["skip_sensitive"] = False
        st = mirror.default_state()
        backend = FakeClipboardBackend(
            mime_types=["text/plain;charset=utf-8", "x-kde-passwordManagerHint"],
            clipboard_data=b"allowed-when-disabled",
        )
        res = mirror.mirror_once(cfg, st, backend)
        self.assertEqual(res.action, "mirrored")
        self.assertEqual(len(backend.writes), 1)

    def test_skips_non_text_mime_types(self) -> None:
        cfg = mirror.default_config()
        st = mirror.default_state()
        backend = FakeClipboardBackend(
            mime_types=["image/png", "image/jpeg"],
            clipboard_data=b"\x89PNG\r\n",
        )
        res = mirror.mirror_once(cfg, st, backend)
        self.assertEqual(res.action, "skipped")
        self.assertEqual(res.reason, "unsupported_mime")
        self.assertEqual(backend.writes, [])

    def test_enforces_max_bytes_limit(self) -> None:
        cfg = mirror.default_config()
        cfg["max_bytes"] = 16
        st = mirror.default_state()

        exact = FakeClipboardBackend(
            mime_types=["text/plain"],
            clipboard_data=b"0123456789abcdef",
        )
        res_ok = mirror.mirror_once(cfg, st, exact)
        self.assertEqual(res_ok.action, "mirrored")
        self.assertEqual(res_ok.bytes_mirrored, 16)

        too_big = FakeClipboardBackend(
            mime_types=["text/plain"],
            clipboard_data=b"0123456789abcdefX",
        )
        res_big = mirror.mirror_once(cfg, st, too_big)
        self.assertEqual(res_big.action, "skipped")
        self.assertEqual(res_big.reason, "oversized")
        self.assertEqual(too_big.writes, [])

    def test_skips_invalid_utf8(self) -> None:
        cfg = mirror.default_config()
        st = mirror.default_state()
        backend = FakeClipboardBackend(
            mime_types=["text/plain"],
            clipboard_data=b"\xff\xfe\xfd",
        )
        res = mirror.mirror_once(cfg, st, backend)
        self.assertEqual(res.action, "skipped")
        self.assertEqual(res.reason, "invalid_utf8")
        self.assertEqual(backend.writes, [])

    def test_deduplicates_consecutive_identical_payloads(self) -> None:
        cfg = mirror.default_config()
        st = mirror.default_state()
        backend = FakeClipboardBackend(
            mime_types=["text/plain;charset=utf-8"],
            clipboard_data=b"same text",
        )
        first = mirror.mirror_once(cfg, st, backend)
        self.assertEqual(first.action, "mirrored")
        second = mirror.mirror_once(cfg, st, backend)
        self.assertEqual(second.action, "skipped")
        self.assertEqual(second.reason, "duplicate")
        self.assertEqual(len(backend.writes), 1)
        self.assertEqual(st["mirrored_count"], 1)

        # New text mirrors, and returning to original mirrors again
        backend.clipboard_data = b"new text"
        third = mirror.mirror_once(cfg, st, backend)
        self.assertEqual(third.action, "mirrored")
        backend.clipboard_data = b"same text"
        backend.primary_data = b"new text"
        fourth = mirror.mirror_once(cfg, st, backend)
        self.assertEqual(fourth.action, "mirrored")
        self.assertEqual(st["mirrored_count"], 3)

    def test_loop_prevention_when_primary_already_matches(self) -> None:
        cfg = mirror.default_config()
        st = mirror.default_state()
        backend = FakeClipboardBackend(
            mime_types=["text/plain;charset=utf-8"],
            clipboard_data=b"already selected",
            primary_data=b"already selected",
        )
        res = mirror.mirror_once(cfg, st, backend)
        self.assertEqual(res.action, "skipped")
        self.assertEqual(res.reason, "already_in_primary")
        self.assertEqual(backend.writes, [])
        self.assertEqual(st["mirrored_count"], 0)

    def test_paused_skips_unless_forced(self) -> None:
        cfg = mirror.default_config()
        st = mirror.default_state()
        st["paused"] = True
        backend = FakeClipboardBackend(
            mime_types=["text/plain"],
            clipboard_data=b"paused payload",
        )
        skipped = mirror.mirror_once(cfg, st, backend, force=False)
        self.assertEqual(skipped.action, "skipped")
        self.assertEqual(skipped.reason, "paused")
        self.assertEqual(backend.writes, [])

        forced = mirror.mirror_once(cfg, st, backend, force=True)
        self.assertEqual(forced.action, "mirrored")
        self.assertEqual(len(backend.writes), 1)


class CliIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.mock_dir = self.root / "mock"
        self.mock_dir.mkdir()
        self.config_home = self.root / "config"
        self.state_home = self.root / "state"

        # Create mock wl-paste and wl-copy scripts
        wl_paste = self.bin_dir / "wl-paste"
        wl_paste.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys, time\n"
            "from pathlib import Path\n"
            "mock = Path(os.environ['MOCK_CLIP_DIR'])\n"
            "args = sys.argv[1:]\n"
            "if '--watch' in args:\n"
            "    time.sleep(30)\n"
            "    sys.exit(0)\n"
            "if '--list-types' in args:\n"
            "    p = mock / 'types.txt'\n"
            "    if p.exists():\n"
            "        sys.stdout.write(p.read_text(encoding='utf-8'))\n"
            "    sys.exit(0)\n"
            "if '--primary' in args:\n"
            "    p = mock / 'primary.bin'\n"
            "    if not p.exists():\n"
            "        sys.exit(1)\n"
            "    sys.stdout.buffer.write(p.read_bytes())\n"
            "    sys.exit(0)\n"
            "p = mock / 'clipboard.bin'\n"
            "if not p.exists():\n"
            "    sys.exit(1)\n"
            "sys.stdout.buffer.write(p.read_bytes())\n",
            encoding="utf-8",
        )
        wl_paste.chmod(0o755)

        wl_copy = self.bin_dir / "wl-copy"
        wl_copy.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "from pathlib import Path\n"
            "mock = Path(os.environ['MOCK_CLIP_DIR'])\n"
            "data = sys.stdin.buffer.read()\n"
            "(mock / 'primary.bin').write_bytes(data)\n",
            encoding="utf-8",
        )
        wl_copy.chmod(0o755)

        self.env = os.environ.copy()
        self.env["PATH"] = f"{self.bin_dir}:{self.env.get('PATH', '')}"
        self.env["XDG_CONFIG_HOME"] = str(self.config_home)
        self.env["XDG_STATE_HOME"] = str(self.state_home)
        self.env["MOCK_CLIP_DIR"] = str(self.mock_dir)

    def tearDown(self) -> None:
        self.run_cli("stop", check=False)
        self.tmp.cleanup()

    def run_cli(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=check,
        )

    def test_cli_once_and_status(self) -> None:
        (self.mock_dir / "types.txt").write_text("text/plain;charset=utf-8\n", encoding="utf-8")
        (self.mock_dir / "clipboard.bin").write_bytes(b"electron copied text")

        res = self.run_cli("once", "--json")
        data = json.loads(res.stdout)
        self.assertEqual(data["action"], "mirrored")
        self.assertEqual((self.mock_dir / "primary.bin").read_bytes(), b"electron copied text")

        # Duplicate event should be skipped
        res_dup = self.run_cli("once", "--json")
        self.assertEqual(json.loads(res_dup.stdout)["reason"], "duplicate")

        # State file should have 0600 permissions
        st_file = self.state_home / "omarchy" / "primary-mirror" / "state.json"
        self.assertEqual(stat.S_IMODE(st_file.stat().st_mode), 0o600)

        status = json.loads(self.run_cli("status", "--json").stdout)
        self.assertEqual(status["mirrored_count"], 1)
        self.assertEqual(status["mode"], "stopped")

    def test_cli_start_toggle_stop_lifecycle(self) -> None:
        self.run_cli("start")
        st_active = json.loads(self.run_cli("status", "--json").stdout)
        self.assertTrue(st_active["running"])
        self.assertEqual(st_active["mode"], "active")
        self.assertIsNotNone(st_active["pid"])

        self.run_cli("toggle")
        st_paused = json.loads(self.run_cli("status", "--json").stdout)
        self.assertTrue(st_paused["running"])
        self.assertTrue(st_paused["paused"])
        self.assertEqual(st_paused["mode"], "paused")

        self.run_cli("toggle")
        st_resumed = json.loads(self.run_cli("status", "--json").stdout)
        self.assertEqual(st_resumed["mode"], "active")

        self.run_cli("stop")
        st_stopped = json.loads(self.run_cli("status", "--json").stdout)
        self.assertFalse(st_stopped["running"])
        self.assertEqual(st_stopped["mode"], "stopped")

    def test_cli_config_commands_and_install_service(self) -> None:
        self.run_cli("set-skip-sensitive", "off")
        st = json.loads(self.run_cli("status", "--json").stdout)
        self.assertFalse(st["skip_sensitive"])

        self.run_cli("set-skip-sensitive", "toggle")
        st2 = json.loads(self.run_cli("status", "--json").stdout)
        self.assertTrue(st2["skip_sensitive"])

        self.run_cli("set-max-bytes", "4096")
        st3 = json.loads(self.run_cli("status", "--json").stdout)
        self.assertEqual(st3["max_bytes"], 4096)

        bad = self.run_cli("set-max-bytes", "0", check=False)
        self.assertEqual(bad.returncode, 2)

        self.run_cli("install-service")
        unit = self.config_home / "systemd" / "user" / "omarchy-primary-mirror.service"
        self.assertTrue(unit.exists())
        content = unit.read_text(encoding="utf-8")
        self.assertIn("start --foreground", content)
        st4 = json.loads(self.run_cli("status", "--json").stdout)
        self.assertTrue(st4["service_installed"])


if __name__ == "__main__":
    unittest.main()
