"""Framing, discovery files and versions shared by both ends of the bridge.

A message is a 4-byte big-endian length followed by UTF-8 JSON. The host listens on a
random localhost port and publishes ``<state>/bridges/<pid>.json`` (port, token,
version); a client must present that token first, so only processes that can read the
user's own state folder can drive FreeCAD.
"""

from __future__ import annotations

import json
import os
import struct
import sys
from pathlib import Path

#: Raise on any incompatible change to the messages or the plan-step format.
PROTOCOL_VERSION = 1
MAX_MESSAGE = 256 * 1024 * 1024
_HEADER = struct.Struct(">I")


class BridgeClosed(ConnectionError):
    """The other side closed the connection."""


def send(sock, message: dict) -> None:
    payload = json.dumps(message, default=str, ensure_ascii=False).encode("utf-8", "replace")
    if len(payload) > MAX_MESSAGE:
        raise ValueError(f"message of {len(payload)} bytes is over the {MAX_MESSAGE} byte limit")
    sock.sendall(_HEADER.pack(len(payload)) + payload)


def receive(sock) -> dict:
    (length,) = _HEADER.unpack(_read(sock, _HEADER.size))
    if length > MAX_MESSAGE:
        raise BridgeClosed(f"announced message of {length} bytes is over the limit")
    message = json.loads(_read(sock, length).decode("utf-8"))
    if not isinstance(message, dict):
        raise BridgeClosed("malformed message")
    return message


def _read(sock, count: int) -> bytes:
    chunks = []
    while count:
        chunk = sock.recv(min(count, 1 << 20))
        if not chunk:
            raise BridgeClosed("connection closed")
        chunks.append(chunk)
        count -= len(chunk)
    return b"".join(chunks)


# -- state folder ------------------------------------------------------------


def state_root(state_dir: str | os.PathLike | None = None) -> Path:
    """The per-user folder for checkpoints, leases, logs and bridge files.

    ``state_dir`` (or ``FREECAD_MCP_STATE_DIR``) names the executions folder inside it.
    """
    configured = state_dir or os.environ.get("FREECAD_MCP_STATE_DIR")
    if configured:
        return Path(configured).parent
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "freecad-mcp"
    return Path.home() / ".freecad-mcp"


def bridges_dir(root: Path | None = None) -> Path:
    return (root or state_root()) / "bridges"


def publish(record: dict, root: Path | None = None) -> Path:
    """Write this process's discovery file, readable by the current user only."""
    folder = bridges_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{record['pid']}.json"
    temp = target.with_suffix(".tmp")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    os.replace(temp, target)
    return target


def discover(root: Path | None = None) -> list[dict]:
    """Bridges of live processes, windowed ones first, newest first. Stale files are removed."""
    found = []
    folder = bridges_dir(root)
    if not folder.is_dir():
        return found
    for path in folder.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            pid = int(record["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not pid_alive(pid):
            path.unlink(missing_ok=True)
            continue
        found.append(record)
    return sorted(found, key=lambda r: (not r.get("gui"), -float(r.get("started", 0))))


def pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True
