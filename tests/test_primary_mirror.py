"""Unit and CLI integration tests for omarchy-primary-mirror."""

from __future__ import annotations

import array
from contextlib import contextmanager
from importlib.machinery import SourceFileLoader
import importlib.util
import json
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Iterator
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


class _FakeSelectionSnapshot:
    def __init__(self, backend: "FakeClipboardBackend") -> None:
        self._backend = backend

    @property
    def mime_types(self) -> list[str]:
        return list(self._backend.mime_types)

    def read(self, mime_type: str, max_bytes: int) -> tuple[bytes, bool]:
        self._backend.read_mimes.append(mime_type)
        if self._backend.raise_on_read is not None:
            raise self._backend.raise_on_read
        if self._backend.force_truncated or len(self._backend.clipboard_data) > max_bytes:
            return self._backend.clipboard_data[: max_bytes + 1], True
        return self._backend.clipboard_data, False

    def read_primary(self, mime_type: str, max_bytes: int) -> bytes | None:
        return self._backend.primary_data


class FakeClipboardBackend:
    def __init__(
        self,
        mime_types: list[str] | None = None,
        clipboard_data: bytes = b"",
        primary_data: bytes | None = None,
        force_truncated: bool = False,
        raise_on_open: Exception | None = None,
        raise_on_read: Exception | None = None,
    ) -> None:
        self.mime_types = list(mime_types or [])
        self.clipboard_data = clipboard_data
        self.primary_data = primary_data
        self.force_truncated = force_truncated
        self.raise_on_open = raise_on_open
        self.raise_on_read = raise_on_read
        self.writes: list[tuple[bytes, str]] = []
        self.read_mimes: list[str] = []

    @contextmanager
    def open_selection(self) -> Iterator[_FakeSelectionSnapshot | None]:
        if self.raise_on_open is not None:
            raise self.raise_on_open
        if not self.mime_types:
            yield None
            return
        yield _FakeSelectionSnapshot(self)

    def write_primary(self, payload: bytes, mime_type: str = "text/plain;charset=utf-8") -> None:
        self.writes.append((payload, mime_type))
        self.primary_data = payload


class FakeWaylandCompositor:
    """Minimal Unix-socket Wayland server implementing data-control protocols for tests."""

    def __init__(
        self,
        sock_path: Path,
        *,
        manager_iface: str | None = "ext_data_control_manager_v1",
        manager_version: int = 1,
        selection_mimes: list[str] | None = None,
        selection_payload: bytes = b"",
        primary_mimes: list[str] | None = None,
        primary_payload: bytes = b"",
        change_selection_on_receive: bool = False,
    ) -> None:
        self.sock_path = sock_path
        self.manager_iface = manager_iface
        self.manager_version = manager_version
        self.selection_mimes = list(selection_mimes or [])
        self.selection_payload = selection_payload
        self.primary_mimes = list(primary_mimes or [])
        self.primary_payload = primary_payload
        self.change_selection_on_receive = change_selection_on_receive
        self.received_offers: list[tuple[int, str]] = []
        self._stop = threading.Event()
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(sock_path))
        self._server.listen(8)
        self._server.settimeout(0.1)
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._server.close()
        self.sock_path.unlink(missing_ok=True)

    @staticmethod
    def _pack_msg(obj_id: int, opcode: int, payload: bytes = b"") -> bytes:
        size = 8 + len(payload)
        return struct.pack("=II", obj_id, (size << 16) | opcode) + payload

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self._handle_client(conn)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _handle_client(self, conn: socket.socket) -> None:
        conn.settimeout(1.0)
        buf = bytearray()
        fds: list[int] = []
        registry_id = 0
        manager_id = 0
        device_id = 0
        sel_offer_id = 0xFF000001
        pri_offer_id = 0xFF000002

        while not self._stop.is_set():
            try:
                data, anc, _, _ = conn.recvmsg(4096, socket.CMSG_SPACE(16 * 4))
            except socket.timeout:
                break
            if not data:
                break
            buf.extend(data)
            for lvl, typ, cdata in anc:
                if lvl == socket.SOL_SOCKET and typ == socket.SCM_RIGHTS:
                    arr = array.array("i")
                    arr.frombytes(cdata[: len(cdata) - (len(cdata) % arr.itemsize)])
                    fds.extend(arr)

            while len(buf) >= 8:
                obj_id, size_op = struct.unpack_from("=II", buf, 0)
                size = size_op >> 16
                opcode = size_op & 0xFFFF
                if len(buf) < size:
                    break
                payload = bytes(buf[8:size])
                del buf[:size]

                if obj_id == 1 and opcode == 1:  # wl_display.get_registry
                    (registry_id,) = struct.unpack_from("=I", payload, 0)
                    conn.sendall(
                        self._pack_msg(
                            registry_id,
                            0,
                            struct.pack("=I", 1)
                            + mirror._wl_pack_string("wl_seat")
                            + struct.pack("=I", 1),
                        )
                    )
                    if self.manager_iface:
                        conn.sendall(
                            self._pack_msg(
                                registry_id,
                                0,
                                struct.pack("=I", 2)
                                + mirror._wl_pack_string(self.manager_iface)
                                + struct.pack("=I", self.manager_version),
                            )
                        )
                elif obj_id == 1 and opcode == 0:  # wl_display.sync
                    (cb_id,) = struct.unpack_from("=I", payload, 0)
                    conn.sendall(self._pack_msg(cb_id, 0, struct.pack("=I", 0)))
                elif obj_id == registry_id and opcode == 0:  # wl_registry.bind
                    (name,) = struct.unpack_from("=I", payload, 0)
                    iface, off = mirror._wl_unpack_string(payload, 4)
                    _ver, new_id = struct.unpack_from("=II", payload, off)
                    if iface == "wl_seat":
                        # Emit wl_seat.capabilities (opcode 0) to ensure client doesn't confuse it with callback.done
                        conn.sendall(self._pack_msg(new_id, 0, struct.pack("=I", 3)))
                    elif iface == self.manager_iface:
                        manager_id = new_id
                elif obj_id == manager_id and opcode == 1:  # get_data_device
                    device_id, _seat = struct.unpack_from("=II", payload, 0)
                    if self.selection_mimes:
                        conn.sendall(self._pack_msg(device_id, 0, struct.pack("=I", sel_offer_id)))
                        for mime in self.selection_mimes:
                            conn.sendall(self._pack_msg(sel_offer_id, 0, mirror._wl_pack_string(mime)))
                        conn.sendall(self._pack_msg(device_id, 1, struct.pack("=I", sel_offer_id)))
                    else:
                        conn.sendall(self._pack_msg(device_id, 1, struct.pack("=I", 0)))

                    if self.primary_mimes:
                        conn.sendall(self._pack_msg(device_id, 0, struct.pack("=I", pri_offer_id)))
                        for mime in self.primary_mimes:
                            conn.sendall(self._pack_msg(pri_offer_id, 0, mirror._wl_pack_string(mime)))
                        conn.sendall(self._pack_msg(device_id, 3, struct.pack("=I", pri_offer_id)))
                    else:
                        conn.sendall(self._pack_msg(device_id, 3, struct.pack("=I", 0)))
                elif obj_id in (sel_offer_id, pri_offer_id) and opcode == 0:  # offer.receive
                    mime, _ = mirror._wl_unpack_string(payload, 0)
                    self.received_offers.append((obj_id, mime))
                    fd = fds.pop(0) if fds else -1
                    try:
                        if obj_id == sel_offer_id and self.change_selection_on_receive:
                            # Simulate selection changing to a new sensitive offer during read
                            new_offer_id = 0xFF000003
                            conn.sendall(self._pack_msg(device_id, 0, struct.pack("=I", new_offer_id)))
                            conn.sendall(
                                self._pack_msg(
                                    new_offer_id,
                                    0,
                                    mirror._wl_pack_string("x-kde-passwordManagerHint"),
                                )
                            )
                            conn.sendall(self._pack_msg(device_id, 1, struct.pack("=I", new_offer_id)))
                        if fd >= 0:
                            out = self.selection_payload if obj_id == sel_offer_id else self.primary_payload
                            os.write(fd, out)
                    finally:
                        if fd >= 0:
                            os.close(fd)

        for leaked in fds:
            try:
                os.close(leaked)
            except OSError:
                pass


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
        self.assertEqual(backend.read_mimes, [])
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

    def test_skips_when_selection_unverifiable_or_changed(self) -> None:
        cfg = mirror.default_config()
        st = mirror.default_state()

        unverifiable = FakeClipboardBackend(
            raise_on_open=mirror.SelectionUnverifiableError("no data-control")
        )
        res1 = mirror.mirror_once(cfg, st, unverifiable)
        self.assertEqual(res1.action, "skipped")
        self.assertEqual(res1.reason, "unverifiable_selection")
        self.assertEqual(unverifiable.writes, [])

        changed = FakeClipboardBackend(
            mime_types=["text/plain;charset=utf-8"],
            clipboard_data=b"stale",
            raise_on_read=mirror.SelectionChangedError("selection replaced"),
        )
        res2 = mirror.mirror_once(cfg, st, changed)
        self.assertEqual(res2.action, "skipped")
        self.assertEqual(res2.reason, "selection_changed")
        self.assertEqual(changed.writes, [])


class _BlockingSelection:
    def __init__(
        self,
        payload: bytes,
        read_started: threading.Event,
        allow_read_finish: threading.Event,
    ) -> None:
        self._payload = payload
        self._read_started = read_started
        self._allow_read_finish = allow_read_finish

    @property
    def mime_types(self) -> list[str]:
        return ["text/plain;charset=utf-8"]

    def read(self, mime_type: str, max_bytes: int) -> tuple[bytes, bool]:
        self._read_started.set()
        if not self._allow_read_finish.wait(timeout=5.0):
            raise TimeoutError("test read barrier timed out")
        return self._payload[:max_bytes], len(self._payload) > max_bytes

    def read_primary(self, mime_type: str, max_bytes: int) -> bytes | None:
        return None


class _BlockingBackend:
    def __init__(
        self,
        payload: bytes,
        *,
        read_started: threading.Event | None = None,
        allow_read_finish: threading.Event | None = None,
        write_started: threading.Event | None = None,
        allow_write_finish: threading.Event | None = None,
    ) -> None:
        self._payload = payload
        self._read_started = read_started or threading.Event()
        self._allow_read_finish = allow_read_finish or threading.Event()
        if allow_read_finish is None:
            self._allow_read_finish.set()
        self._write_started = write_started
        self._allow_write_finish = allow_write_finish
        self.writes: list[tuple[bytes, str]] = []

    @contextmanager
    def open_selection(self) -> Iterator[_BlockingSelection]:
        yield _BlockingSelection(self._payload, self._read_started, self._allow_read_finish)

    def write_primary(self, payload: bytes, mime_type: str = "text/plain;charset=utf-8") -> None:
        if self._write_started is not None:
            self._write_started.set()
        if self._allow_write_finish is not None:
            if not self._allow_write_finish.wait(timeout=5.0):
                raise TimeoutError("test write barrier timed out")
        self.writes.append((payload, mime_type))


class PauseConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._orig_config = os.environ.get("XDG_CONFIG_HOME")
        self._orig_state = os.environ.get("XDG_STATE_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "config")
        os.environ["XDG_STATE_HOME"] = str(self.root / "state")

    def tearDown(self) -> None:
        if self._orig_config is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._orig_config
        if self._orig_state is None:
            os.environ.pop("XDG_STATE_HOME", None)
        else:
            os.environ["XDG_STATE_HOME"] = self._orig_state
        self.tmp.cleanup()

    def test_pause_succeeds_immediately_during_blocked_read_and_aborts_publish(self) -> None:
        read_started = threading.Event()
        allow_read_finish = threading.Event()
        backend = _BlockingBackend(
            b"secret copied while pausing",
            read_started=read_started,
            allow_read_finish=allow_read_finish,
        )
        results: list[mirror.MirrorResult] = []

        worker = threading.Thread(
            target=lambda: results.append(mirror.execute_mirror_pass(backend, force=False)),
            daemon=True,
        )
        worker.start()
        self.assertTrue(read_started.wait(timeout=2.0), "clipboard read did not start")

        t0 = time.monotonic()
        rc = mirror.cmd_pause(True)
        elapsed = time.monotonic() - t0
        self.assertEqual(rc, 0)
        self.assertLess(elapsed, 0.5, "cmd_pause blocked behind clipboard read")
        self.assertTrue(mirror.load_state()["paused"])

        allow_read_finish.set()
        worker.join(timeout=3.0)
        self.assertFalse(worker.is_alive())

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].action, "skipped")
        self.assertEqual(results[0].reason, "paused")
        self.assertEqual(backend.writes, [])
        st = mirror.load_state()
        self.assertTrue(st["paused"])
        self.assertEqual(st["mirrored_count"], 0)

    def test_pause_and_resume_during_read_aborts_stale_publish(self) -> None:
        read_started = threading.Event()
        allow_read_finish = threading.Event()
        backend = _BlockingBackend(
            b"stale pre-pause payload",
            read_started=read_started,
            allow_read_finish=allow_read_finish,
        )
        results: list[mirror.MirrorResult] = []

        worker = threading.Thread(
            target=lambda: results.append(mirror.execute_mirror_pass(backend, force=False)),
            daemon=True,
        )
        worker.start()
        self.assertTrue(read_started.wait(timeout=2.0))

        self.assertEqual(mirror.cmd_pause(True), 0)
        self.assertEqual(mirror.cmd_pause(False), 0)

        allow_read_finish.set()
        worker.join(timeout=3.0)
        self.assertFalse(worker.is_alive())

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].action, "skipped")
        self.assertEqual(results[0].reason, "paused")
        self.assertEqual(backend.writes, [])

    def test_pause_succeeds_immediately_during_blocked_primary_write(self) -> None:
        write_started = threading.Event()
        allow_write_finish = threading.Event()
        backend = _BlockingBackend(
            b"payload during slow write",
            write_started=write_started,
            allow_write_finish=allow_write_finish,
        )
        results: list[mirror.MirrorResult] = []

        worker = threading.Thread(
            target=lambda: results.append(mirror.execute_mirror_pass(backend, force=False)),
            daemon=True,
        )
        worker.start()
        self.assertTrue(write_started.wait(timeout=2.0), "primary write did not start")

        t0 = time.monotonic()
        rc = mirror.cmd_pause(True)
        elapsed = time.monotonic() - t0
        self.assertEqual(rc, 0)
        self.assertLess(elapsed, 0.5, "cmd_pause blocked behind primary write")
        self.assertTrue(mirror.load_state()["paused"])

        allow_write_finish.set()
        worker.join(timeout=3.0)
        self.assertFalse(worker.is_alive())

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].action, "mirrored")
        # Pause state updated concurrently must not be clobbered when write finishes.
        self.assertTrue(mirror.load_state()["paused"])


class WaylandDataControlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._orig_wayland = os.environ.get("WAYLAND_DISPLAY")
        self._orig_runtime = os.environ.get("XDG_RUNTIME_DIR")

    def tearDown(self) -> None:
        if self._orig_wayland is None:
            os.environ.pop("WAYLAND_DISPLAY", None)
        else:
            os.environ["WAYLAND_DISPLAY"] = self._orig_wayland
        if self._orig_runtime is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self._orig_runtime
        self.tmp.cleanup()

    def test_wayland_binds_metadata_and_read_for_ext_and_zwlr(self) -> None:
        for iface, version in [
            ("ext_data_control_manager_v1", 1),
            ("zwlr_data_control_manager_v1", 2),
        ]:
            sock = self.root / f"wl-{iface}.sock"
            comp = FakeWaylandCompositor(
                sock,
                manager_iface=iface,
                manager_version=version,
                selection_mimes=["text/plain;charset=utf-8", "text/html"],
                selection_payload=b"bound payload",
            )
            comp.start()
            try:
                os.environ["WAYLAND_DISPLAY"] = str(sock)
                backend = mirror.WaylandClipboardBackend(timeout=2.0)
                writes: list[tuple[bytes, str]] = []
                backend.write_primary = lambda data, mime="text/plain;charset=utf-8": writes.append((data, mime))  # type: ignore[method-assign]
                res = mirror.mirror_once(mirror.default_config(), mirror.default_state(), backend)
                self.assertEqual(res.action, "mirrored", iface)
                self.assertEqual(writes, [(b"bound payload", "text/plain;charset=utf-8")], iface)
                self.assertEqual(comp.received_offers, [(0xFF000001, "text/plain;charset=utf-8")], iface)
            finally:
                comp.stop()

    def test_wayland_skips_sensitive_offer_without_reading(self) -> None:
        sock = self.root / "wl-sensitive.sock"
        comp = FakeWaylandCompositor(
            sock,
            selection_mimes=["text/plain;charset=utf-8", "x-kde-passwordManagerHint"],
            selection_payload=b"top-secret",
        )
        comp.start()
        try:
            os.environ["WAYLAND_DISPLAY"] = str(sock)
            backend = mirror.WaylandClipboardBackend(timeout=2.0)
            writes: list[bytes] = []
            backend.write_primary = lambda data, mime="text/plain;charset=utf-8": writes.append(data)  # type: ignore[method-assign]
            res = mirror.mirror_once(mirror.default_config(), mirror.default_state(), backend)
            self.assertEqual(res.action, "skipped")
            self.assertEqual(res.reason, "sensitive_mime")
            self.assertEqual(writes, [])
            self.assertEqual(comp.received_offers, [])
        finally:
            comp.stop()

    def test_wayland_skips_when_selection_changes_during_read(self) -> None:
        sock = self.root / "wl-race.sock"
        comp = FakeWaylandCompositor(
            sock,
            selection_mimes=["text/plain;charset=utf-8"],
            selection_payload=b"old text",
            change_selection_on_receive=True,
        )
        comp.start()
        try:
            os.environ["WAYLAND_DISPLAY"] = str(sock)
            backend = mirror.WaylandClipboardBackend(timeout=2.0)
            writes: list[bytes] = []
            backend.write_primary = lambda data, mime="text/plain;charset=utf-8": writes.append(data)  # type: ignore[method-assign]
            res = mirror.mirror_once(mirror.default_config(), mirror.default_state(), backend)
            self.assertEqual(res.action, "skipped")
            self.assertEqual(res.reason, "selection_changed")
            self.assertEqual(writes, [])
        finally:
            comp.stop()

    def test_wayland_skips_when_data_control_protocol_missing(self) -> None:
        sock = self.root / "wl-no-dc.sock"
        comp = FakeWaylandCompositor(sock, manager_iface=None)
        comp.start()
        try:
            os.environ["WAYLAND_DISPLAY"] = str(sock)
            backend = mirror.WaylandClipboardBackend(timeout=2.0)
            writes: list[bytes] = []
            backend.write_primary = lambda data, mime="text/plain;charset=utf-8": writes.append(data)  # type: ignore[method-assign]
            res = mirror.mirror_once(mirror.default_config(), mirror.default_state(), backend)
            self.assertEqual(res.action, "skipped")
            self.assertEqual(res.reason, "unverifiable_selection")
            self.assertEqual(writes, [])
        finally:
            comp.stop()

    def test_wayland_defaults_to_wayland_0_when_display_unset(self) -> None:
        sock = self.root / "wayland-0"
        comp = FakeWaylandCompositor(
            sock,
            selection_mimes=["text/plain;charset=utf-8"],
            selection_payload=b"default display payload",
        )
        comp.start()
        try:
            os.environ.pop("WAYLAND_DISPLAY", None)
            os.environ["XDG_RUNTIME_DIR"] = str(self.root)
            backend = mirror.WaylandClipboardBackend(timeout=2.0)
            writes: list[bytes] = []
            backend.write_primary = lambda data, mime="text/plain;charset=utf-8": writes.append(data)  # type: ignore[method-assign]
            res = mirror.mirror_once(mirror.default_config(), mirror.default_state(), backend)
            self.assertEqual(res.action, "mirrored")
            self.assertEqual(writes, [b"default display payload"])
        finally:
            comp.stop()

    def test_wayland_primary_selection_prevents_loop(self) -> None:
        sock = self.root / "wl-primary.sock"
        comp = FakeWaylandCompositor(
            sock,
            selection_mimes=["text/plain;charset=utf-8"],
            selection_payload=b"already there",
            primary_mimes=["text/plain;charset=utf-8"],
            primary_payload=b"already there",
        )
        comp.start()
        try:
            os.environ["WAYLAND_DISPLAY"] = str(sock)
            backend = mirror.WaylandClipboardBackend(timeout=2.0)
            writes: list[bytes] = []
            backend.write_primary = lambda data, mime="text/plain;charset=utf-8": writes.append(data)  # type: ignore[method-assign]
            res = mirror.mirror_once(mirror.default_config(), mirror.default_state(), backend)
            self.assertEqual(res.action, "skipped")
            self.assertEqual(res.reason, "already_in_primary")
            self.assertEqual(writes, [])
        finally:
            comp.stop()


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
        self.wl_sock = self.root / "wayland-test.sock"
        self.compositor = FakeWaylandCompositor(
            self.wl_sock,
            selection_mimes=["text/plain;charset=utf-8"],
            selection_payload=b"electron copied text",
        )
        self.compositor.start()

        # Create mock wl-paste (--watch), wl-copy, and systemctl scripts
        wl_paste = self.bin_dir / "wl-paste"
        wl_paste.write_text(
            "#!/usr/bin/env python3\n"
            "import sys, time\n"
            "if '--watch' in sys.argv[1:]:\n"
            "    time.sleep(30)\n"
            "sys.exit(0)\n",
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

        systemctl = self.bin_dir / "systemctl"
        systemctl.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "from pathlib import Path\n"
            "mock = Path(os.environ['MOCK_CLIP_DIR'])\n"
            "with open(mock / 'systemctl.log', 'a', encoding='utf-8') as f:\n"
            "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "fail_cmd = os.environ.get('MOCK_SYSTEMCTL_FAIL', '')\n"
            "if fail_cmd and fail_cmd in sys.argv[1:]:\n"
            "    print(f'mock systemctl failure on {fail_cmd}', file=sys.stderr)\n"
            "    sys.exit(1)\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        systemctl.chmod(0o755)

        self.env = os.environ.copy()
        self.env["PATH"] = f"{self.bin_dir}:{self.env.get('PATH', '')}"
        self.env["XDG_CONFIG_HOME"] = str(self.config_home)
        self.env["XDG_STATE_HOME"] = str(self.state_home)
        self.env["MOCK_CLIP_DIR"] = str(self.mock_dir)
        self.env["WAYLAND_DISPLAY"] = str(self.wl_sock)

    def tearDown(self) -> None:
        self.run_cli("stop", check=False)
        self.compositor.stop()
        self.tmp.cleanup()

    def run_cli(
        self,
        *args: str,
        check: bool = True,
        env_extra: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(self.env)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=check,
        )

    def test_cli_once_and_status(self) -> None:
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

        # PID file should contain structured identity metadata
        pid_file = self.state_home / "omarchy" / "primary-mirror" / "daemon.pid"
        pid_data = json.loads(pid_file.read_text(encoding="utf-8"))
        self.assertEqual(pid_data["pid"], st_active["pid"])
        self.assertIsInstance(pid_data["starttime"], int)
        self.assertEqual(Path(pid_data["script"]).resolve(), SCRIPT_PATH.resolve())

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

    def test_relative_foreground_daemon_verified_from_other_cwd(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, "./omarchy-primary-mirror", "start", "--foreground"],
            cwd=str(REPO_ROOT),
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            pid_file = self.state_home / "omarchy" / "primary-mirror" / "daemon.pid"
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not pid_file.exists():
                time.sleep(0.05)
            self.assertTrue(pid_file.exists())

            st_res = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "status", "--json"],
                cwd=str(self.root),
                env=self.env,
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            st = json.loads(st_res.stdout)
            self.assertTrue(st["running"])
            self.assertEqual(st["pid"], proc.pid)

            subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "stop"],
                cwd=str(self.root),
                env=self.env,
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)

    def test_legacy_integer_pid_file_verifies_and_stops_real_daemon(self) -> None:
        self.run_cli("start")
        pid_file = self.state_home / "omarchy" / "primary-mirror" / "daemon.pid"
        pid = json.loads(pid_file.read_text(encoding="utf-8"))["pid"]

        # Simulate pre-upgrade v1.0.0 bare integer PID file
        pid_file.write_text(f"{pid}\n", encoding="utf-8")

        st = json.loads(self.run_cli("status", "--json").stdout)
        self.assertTrue(st["running"])
        self.assertEqual(st["pid"], pid)

        self.run_cli("stop")
        st_after = json.loads(self.run_cli("status", "--json").stdout)
        self.assertFalse(st_after["running"])
        self.assertFalse(pid_file.exists())

    def test_stop_does_not_signal_unrelated_or_reused_pid(self) -> None:
        decoy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            pid_file = self.state_home / "omarchy" / "primary-mirror" / "daemon.pid"
            pid_file.parent.mkdir(parents=True, exist_ok=True)

            # Case 1: legacy bare integer PID file
            pid_file.write_text(f"{decoy.pid}\n", encoding="utf-8")
            self.run_cli("stop")
            time.sleep(0.1)
            self.assertIsNone(decoy.poll(), "stop must not signal legacy bare PID")

            # Case 2: JSON PID file with matching PID and starttime, but unrelated cmdline
            stat_info = mirror._read_proc_stat_info(decoy.pid)
            assert stat_info is not None
            pid_file.write_text(
                json.dumps(
                    {
                        "pid": decoy.pid,
                        "starttime": stat_info[1],
                        "script": str(SCRIPT_PATH.resolve()),
                    }
                ),
                encoding="utf-8",
            )
            st = json.loads(self.run_cli("status", "--json").stdout)
            self.assertFalse(st["running"])
            self.run_cli("stop")
            time.sleep(0.1)
            self.assertIsNone(decoy.poll(), "stop must not signal unrelated process with reused PID")
            self.assertFalse(pid_file.exists(), "stale PID file should be cleaned up")
        finally:
            decoy.terminate()
            decoy.wait(timeout=5)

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
        self.assertTrue(content.startswith(mirror.SYSTEMD_UNIT_MARKER + "\n"))
        self.assertIn("start --foreground", content)
        st4 = json.loads(self.run_cli("status", "--json").stdout)
        self.assertTrue(st4["service_installed"])

        # Re-installing over our own managed unit succeeds
        self.run_cli("install-service", "--enable")
        self.run_cli("uninstall-service")
        self.assertFalse(unit.exists())

    def test_service_upgrades_and_removes_legacy_v1_unit(self) -> None:
        unit = self.config_home / "systemd" / "user" / "omarchy-primary-mirror.service"
        unit.parent.mkdir(parents=True, exist_ok=True)
        legacy_unit = (
            "[Unit]\n"
            "Description=Omarchy Primary Selection Mirror Daemon\n"
            "PartOf=graphical-session.target\n"
            "After=graphical-session.target\n"
            "\n"
            "[Service]\n"
            "Type=simple\n"
            f"ExecStart={SCRIPT_PATH.resolve()} start --foreground\n"
            "Restart=on-failure\n"
            "RestartSec=2\n"
            "\n"
            "[Install]\n"
            "WantedBy=graphical-session.target\n"
        )
        unit.write_text(legacy_unit, encoding="utf-8")

        st = json.loads(self.run_cli("status", "--json").stdout)
        self.assertTrue(st["service_installed"])

        self.run_cli("install-service")
        self.assertTrue(unit.read_text(encoding="utf-8").startswith(mirror.SYSTEMD_UNIT_MARKER + "\n"))

        # Legacy unit can also be directly uninstalled
        unit.write_text(legacy_unit, encoding="utf-8")
        self.run_cli("uninstall-service")
        self.assertFalse(unit.exists())

    def test_service_preserves_unmanaged_units_and_symlinks(self) -> None:
        unit = self.config_home / "systemd" / "user" / "omarchy-primary-mirror.service"
        unit.parent.mkdir(parents=True, exist_ok=True)
        custom_content = "[Unit]\nDescription=User Custom Unit\n"
        unit.write_text(custom_content, encoding="utf-8")

        st = json.loads(self.run_cli("status", "--json").stdout)
        self.assertFalse(st["service_installed"])

        res_install = self.run_cli("install-service", check=False)
        self.assertEqual(res_install.returncode, 1)
        self.assertIn("unmanaged", res_install.stderr.lower())
        self.assertEqual(unit.read_text(encoding="utf-8"), custom_content)

        res_uninstall = self.run_cli("uninstall-service", check=False)
        self.assertEqual(res_uninstall.returncode, 1)
        self.assertIn("unmanaged", res_uninstall.stderr.lower())
        self.assertEqual(unit.read_text(encoding="utf-8"), custom_content)
        self.assertFalse((self.mock_dir / "systemctl.log").exists())

        # Symlink pointing even to a file with the marker must not be overwritten or deleted
        target = self.root / "external.service"
        target.write_text(mirror.SYSTEMD_UNIT_MARKER + "\n[Unit]\n", encoding="utf-8")
        unit.unlink()
        unit.symlink_to(target)

        res_sym_install = self.run_cli("install-service", check=False)
        self.assertEqual(res_sym_install.returncode, 1)
        self.assertTrue(unit.is_symlink())

        res_sym_uninstall = self.run_cli("uninstall-service", check=False)
        self.assertEqual(res_sym_uninstall.returncode, 1)
        self.assertTrue(unit.is_symlink())
        self.assertTrue(target.exists())

    def test_pause_does_not_wait_for_clipboard_io_and_skips_publish(self) -> None:
        read_started = threading.Event()
        allow_read_finish = threading.Event()
        write_started = threading.Event()
        allow_write_finish = threading.Event()

        class BlockingSnapshot:
            def __init__(self, payload: bytes, block_read: bool) -> None:
                self._payload = payload
                self._block_read = block_read

            @property
            def mime_types(self) -> list[str]:
                return ["text/plain;charset=utf-8"]

            def read(self, mime_type: str, max_bytes: int) -> tuple[bytes, bool]:
                if self._block_read:
                    read_started.set()
                    allow_read_finish.wait(timeout=5.0)
                return self._payload, False

            def read_primary(self, mime_type: str, max_bytes: int) -> bytes | None:
                return None

        class BlockingBackend:
            def __init__(self, payload: bytes, *, block_read: bool = False, block_write: bool = False) -> None:
                self.payload = payload
                self.block_read = block_read
                self.block_write = block_write
                self.writes: list[tuple[bytes, str]] = []

            @contextmanager
            def open_selection(self) -> Iterator[BlockingSnapshot]:
                yield BlockingSnapshot(self.payload, self.block_read)

            def write_primary(self, payload: bytes, mime_type: str = "text/plain;charset=utf-8") -> None:
                if self.block_write:
                    write_started.set()
                    allow_write_finish.wait(timeout=5.0)
                self.writes.append((payload, mime_type))

        old_cfg = os.environ.get("XDG_CONFIG_HOME")
        old_state = os.environ.get("XDG_STATE_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.config_home)
        os.environ["XDG_STATE_HOME"] = str(self.state_home)
        try:
            # Case 1: Pause during clipboard read must not block and must prevent publishing.
            read_backend = BlockingBackend(b"should not publish", block_read=True)
            results: list[mirror.MirrorResult] = []
            worker = threading.Thread(
                target=lambda: results.append(mirror.run_mirror_pass(read_backend, force=False))
            )
            worker.start()
            self.assertTrue(read_started.wait(timeout=2.0), "clipboard read did not start")

            pause_res = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "pause"],
                env=self.env,
                capture_output=True,
                text=True,
                timeout=2.0,
                check=True,
            )
            self.assertIn("paused", pause_res.stdout.lower())
            self.assertTrue(worker.is_alive(), "pause should complete while clipboard read is still blocked")

            allow_read_finish.set()
            worker.join(timeout=2.0)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].action, "skipped")
            self.assertEqual(results[0].reason, "paused")
            self.assertEqual(read_backend.writes, [])
            st_after_read = mirror.load_state()
            self.assertTrue(st_after_read["paused"])
            self.assertEqual(st_after_read["last_skip_reason"], "paused")

            # Case 2: Pause during primary write must not block and must not be clobbered on write completion.
            self.run_cli("resume")
            write_backend = BlockingBackend(b"in flight write", block_write=True)
            results2: list[mirror.MirrorResult] = []
            worker2 = threading.Thread(
                target=lambda: results2.append(mirror.run_mirror_pass(write_backend, force=False))
            )
            worker2.start()
            self.assertTrue(write_started.wait(timeout=2.0), "primary write did not start")

            pause_res2 = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "pause"],
                env=self.env,
                capture_output=True,
                text=True,
                timeout=2.0,
                check=True,
            )
            self.assertIn("paused", pause_res2.stdout.lower())
            self.assertTrue(worker2.is_alive(), "pause should complete while primary write is still blocked")

            allow_write_finish.set()
            worker2.join(timeout=2.0)
            self.assertFalse(worker2.is_alive())
            self.assertEqual(len(results2), 1)
            self.assertEqual(results2[0].action, "mirrored")
            st_after_write = mirror.load_state()
            self.assertTrue(st_after_write["paused"], "paused flag must survive concurrent write completion")
            self.assertEqual(st_after_write["mirrored_count"], 1)
        finally:
            allow_read_finish.set()
            allow_write_finish.set()
            if old_cfg is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old_cfg
            if old_state is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = old_state

    def test_enabling_skip_sensitive_during_read_skips_publish(self) -> None:
        read_started = threading.Event()
        allow_read_finish = threading.Event()

        class BlockingSensitiveSnapshot:
            @property
            def mime_types(self) -> list[str]:
                return ["text/plain;charset=utf-8", "x-kde-passwordManagerHint"]

            def read(self, mime_type: str, max_bytes: int) -> tuple[bytes, bool]:
                read_started.set()
                allow_read_finish.wait(timeout=5.0)
                return b"top-secret-password", False

            def read_primary(self, mime_type: str, max_bytes: int) -> bytes | None:
                return None

        class BlockingSensitiveBackend:
            def __init__(self) -> None:
                self.writes: list[tuple[bytes, str]] = []

            @contextmanager
            def open_selection(self) -> Iterator[BlockingSensitiveSnapshot]:
                yield BlockingSensitiveSnapshot()

            def write_primary(self, payload: bytes, mime_type: str = "text/plain;charset=utf-8") -> None:
                self.writes.append((payload, mime_type))

        self.run_cli("set-skip-sensitive", "off")
        old_cfg = os.environ.get("XDG_CONFIG_HOME")
        old_state = os.environ.get("XDG_STATE_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.config_home)
        os.environ["XDG_STATE_HOME"] = str(self.state_home)
        try:
            backend = BlockingSensitiveBackend()
            results: list[mirror.MirrorResult] = []
            worker = threading.Thread(
                target=lambda: results.append(mirror.run_mirror_pass(backend, force=False))
            )
            worker.start()
            self.assertTrue(read_started.wait(timeout=2.0))

            self.run_cli("set-skip-sensitive", "on")
            self.assertTrue(worker.is_alive())

            allow_read_finish.set()
            worker.join(timeout=2.0)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].action, "skipped")
            self.assertEqual(results[0].reason, "sensitive_mime")
            self.assertEqual(backend.writes, [])
        finally:
            allow_read_finish.set()
            if old_cfg is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old_cfg
            if old_state is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = old_state

    def test_pause_and_resume_during_read_skips_stale_publish(self) -> None:
        read_started = threading.Event()
        allow_read_finish = threading.Event()

        class BlockingSelection:
            @property
            def mime_types(self) -> list[str]:
                return ["text/plain;charset=utf-8"]

            def read(self, mime_type: str, max_bytes: int) -> tuple[bytes, bool]:
                read_started.set()
                allow_read_finish.wait(timeout=5.0)
                return b"stale pre-pause payload", False

            def read_primary(self, mime_type: str, max_bytes: int) -> bytes | None:
                return None

        class BlockingBackend:
            def __init__(self) -> None:
                self.writes: list[tuple[bytes, str]] = []

            @contextmanager
            def open_selection(self) -> Iterator[BlockingSelection]:
                yield BlockingSelection()

            def write_primary(
                self, payload: bytes, mime_type: str = "text/plain;charset=utf-8"
            ) -> None:
                self.writes.append((payload, mime_type))

        backend = BlockingBackend()
        results: list[mirror.MirrorResult] = []
        old_cfg = os.environ.get("XDG_CONFIG_HOME")
        old_state = os.environ.get("XDG_STATE_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.config_home)
        os.environ["XDG_STATE_HOME"] = str(self.state_home)
        try:
            worker = threading.Thread(
                target=lambda: results.append(mirror.run_mirror_pass(backend, force=False)),
                daemon=True,
            )
            worker.start()
            self.assertTrue(read_started.wait(timeout=2.0))

            # Pause and resume while the read is still in flight; pause_generation advances.
            self.run_cli("pause")
            self.run_cli("resume")

            allow_read_finish.set()
            worker.join(timeout=5.0)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].action, "skipped")
            self.assertEqual(results[0].reason, "paused")
            self.assertEqual(backend.writes, [])
        finally:
            allow_read_finish.set()
            if old_cfg is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old_cfg
            if old_state is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = old_state

    def test_service_reports_systemctl_failures(self) -> None:
        unit = self.config_home / "systemd" / "user" / "omarchy-primary-mirror.service"
        res_enable = self.run_cli(
            "install-service",
            "--enable",
            check=False,
            env_extra={"MOCK_SYSTEMCTL_FAIL": "enable"},
        )
        self.assertEqual(res_enable.returncode, 1)
        self.assertIn("mock systemctl failure on enable", res_enable.stderr)
        self.assertTrue(unit.exists())

        res_uninstall = self.run_cli(
            "uninstall-service",
            check=False,
            env_extra={"MOCK_SYSTEMCTL_FAIL": "disable"},
        )
        self.assertEqual(res_uninstall.returncode, 1)
        self.assertIn("mock systemctl failure on disable", res_uninstall.stderr)
        self.assertIn("incomplete uninstall", res_uninstall.stderr.lower())
        self.assertTrue(unit.exists(), "unit must be preserved when disable --now fails")

        st = json.loads(self.run_cli("status", "--json").stdout)
        self.assertTrue(st["service_installed"])

        # Retrying uninstall after stop/disable succeeds should remove the preserved unit.
        res_retry = self.run_cli("uninstall-service", check=False)
        self.assertEqual(res_retry.returncode, 0)
        self.assertFalse(unit.exists())

        # If daemon-reload fails after disable --now succeeded and unit was removed, report error.
        self.run_cli("install-service")
        res_reload_fail = self.run_cli(
            "uninstall-service",
            check=False,
            env_extra={"MOCK_SYSTEMCTL_FAIL": "daemon-reload"},
        )
        self.assertEqual(res_reload_fail.returncode, 1)
        self.assertIn("mock systemctl failure on daemon-reload", res_reload_fail.stderr)
        self.assertFalse(unit.exists())


if __name__ == "__main__":
    unittest.main()
