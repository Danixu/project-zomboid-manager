"""Minimal Source RCON client (Valve protocol over TCP).

Project Zomboid's dedicated server speaks the **standard Source RCON**
protocol on ``RCONPort`` (default 27015), authenticated with
``RCONPassword`` (RCON is **disabled when ``RCONPassword`` is empty**).
Packet types used:

- ``SERVERDATA_AUTH`` (3) -> client->server: password; server replies
  ``SERVERDATA_AUTH_RESPONSE`` (2) with ``id=-1`` on auth failure (and may
  send an empty ``SERVERDATA_RESPONSE_VALUE`` first).
- ``SERVERDATA_EXECCOMMAND`` (2) -> client->server: command string; server
  replies one or more ``SERVERDATA_RESPONSE_VALUE`` (0) packets for our id
  (large output is split across packets; we read until the socket goes
  quiet), which we concatenate.

Wire format (little-endian)::

    int32 size    # bytes following this field
    int32 id      # request id chosen by us
    int32 type
    byte[] body   # NUL-terminated string
    byte   0x00   # trailing empty string

``size = 4 + 4 + len(body_utf8) + 1 + 1``.

Pure stdlib, no Django. See https://developer.valvesoftware.com/wiki/Source_RCON_Protocol
"""

from __future__ import annotations

import socket
import struct

SERVERDATA_RESPONSE_VALUE = 0
SERVERDATA_AUTH_RESPONSE = 2
SERVERDATA_EXECCOMMAND = 2
SERVERDATA_AUTH = 3

DEFAULT_RCON_PORT = 27015
DEFAULT_TIMEOUT = 5.0        # connect + read timeout (seconds)
RESPONSE_IDLE_TIMEOUT = 0.5  # after first response packet, wait this long for more (localhost RCON)
MAX_PACKET_SIZE = 1 << 22    # sanity cap (4 MiB) for a single packet

AUTH_FAILED_ID = -1


class RconError(Exception):
    """RCON connection / protocol error."""


class RconAuthError(RconError):
    """Authentication failed (bad password) or RCON is disabled."""


class RconTimeout(RconError):
    """A socket read timed out (used internally to detect end-of-response)."""


def _encode_packet(packet_id: int, packet_type: int, body: str) -> bytes:
    body_bytes = body.encode('utf-8')
    payload = struct.pack('<ii', packet_id, packet_type) + body_bytes + b'\x00\x00'
    return struct.pack('<i', len(payload)) + payload


def _recv_exactly(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except socket.timeout as exc:
            raise RconTimeout('timed out reading from server') from exc
        except OSError as exc:
            raise RconError(f'connection error: {exc}') from exc
        if not chunk:
            raise RconError('connection closed by server')
        buf.extend(chunk)
    return bytes(buf)


def _recv_packet(sock: socket.socket) -> tuple[int, int, str]:
    """Read one packet. Returns (id, type, body)."""
    (size,) = struct.unpack('<i', _recv_exactly(sock, 4))
    if size < 10:  # id(4)+type(4)+two NULs; body may be empty
        raise RconError(f'invalid packet size {size}')
    if size > MAX_PACKET_SIZE:
        raise RconError(f'packet too large ({size} bytes)')
    data = _recv_exactly(sock, size)
    packet_id, packet_type = struct.unpack('<ii', data[:8])
    raw_body = data[8:]
    # body is NUL-terminated + extra trailing NUL; strip trailing NULs
    raw_body = raw_body.rstrip(b'\x00')
    body = raw_body.decode('utf-8', errors='replace')
    return packet_id, packet_type, body


class RconClient:
    """One RCON connection. Use as a context manager or call close()."""

    def __init__(self, host: str, port: int, password: str, timeout: float = DEFAULT_TIMEOUT):
        self.host = host
        self.port = int(port)
        self.password = password
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._id = 0

    # -- connection ---------------------------------------------------
    def connect(self) -> 'RconClient':
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            self._sock.settimeout(self.timeout)
        except socket.timeout as exc:
            raise RconError(f'timed out connecting to {self.host}:{self.port}') from exc
        except ConnectionRefusedError as exc:
            raise RconError(
                f'connection refused at {self.host}:{self.port} '
                '(is PZ running and RCONPort correct?)'
            ) from exc
        except OSError as exc:
            raise RconError(f'cannot connect to {self.host}:{self.port}: {exc}') from exc
        return self

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def __enter__(self) -> 'RconClient':
        return self.connect()

    def __exit__(self, *exc) -> None:
        self.close()

    # -- protocol -----------------------------------------------------
    def _next_id(self) -> int:
        self._id += 1
        if self._id > 0x7FFFFFFF:
            self._id = 1
        return self._id

    def _send(self, packet_type: int, body: str) -> int:
        if self._sock is None:
            raise RconError('not connected')
        packet_id = self._next_id()
        try:
            self._sock.sendall(_encode_packet(packet_id, packet_type, body))
        except OSError as exc:
            raise RconError(f'failed to send: {exc}') from exc
        return packet_id

    def authenticate(self) -> None:
        """Send SERVERDATA_AUTH; raise RconAuthError on failure."""
        if not self.password:
            raise RconAuthError(
                'RCON password is empty; RCON is disabled on the server. '
                'Set RCONPassword (and a strong value) in the PZ server config.'
            )
        self._send(SERVERDATA_AUTH, self.password)
        # Read until SERVERDATA_AUTH_RESPONSE; tolerate a leading empty RESPONSE_VALUE.
        while True:
            packet_id, packet_type, _body = _recv_packet(self._require_sock())
            if packet_type == SERVERDATA_AUTH_RESPONSE:
                # id=-1 -> auth failed; otherwise success (id normally == req_id;
                # PZ's RCON has known quirks sending extra packets, we tolerate).
                if packet_id == AUTH_FAILED_ID:
                    raise RconAuthError('RCON authentication failed (bad password)')
                return
            # ignore anything else (e.g. empty SERVERDATA_RESPONSE_VALUE)

    def send_command(self, command: str) -> None:
        """Send SERVERDATA_EXECCOMMAND without waiting for the response.

        Useful for commands such as ``quit`` that make the server close the
        connection before sending a normal response.
        """
        if not command or not command.strip():
            raise RconError('empty command')
        cleaned = command.replace('\x00', '').strip()
        if not cleaned:
            raise RconError('empty command')
        self._send(SERVERDATA_EXECCOMMAND, cleaned)

    def command(self, command: str) -> str:
        """Send SERVERDATA_EXECCOMMAND; return concatenated response text."""
        if not command or not command.strip():
            raise RconError('empty command')
        cleaned = command.replace('\x00', '').strip()
        if not cleaned:
            raise RconError('empty command')
        req_id = self._send(SERVERDATA_EXECCOMMAND, cleaned)

        sock = self._require_sock()
        # After the first packet, read until the socket goes quiet.
        original_timeout = sock.gettimeout()
        chunks: list[str] = []
        first = True
        try:
            while True:
                sock.settimeout(self.timeout if first else RESPONSE_IDLE_TIMEOUT)
                try:
                    packet_id, packet_type, body = _recv_packet(sock)
                except RconTimeout:
                    break  # socket went quiet -> response complete
                except RconError as exc:
                    # connection closed after we already have data -> done
                    if chunks and 'closed' in str(exc):
                        break
                    raise
                if packet_id != req_id or packet_type != SERVERDATA_RESPONSE_VALUE:
                    continue
                chunks.append(body)
                first = False
        finally:
            sock.settimeout(original_timeout)
        return ''.join(chunks)

    def command_batch(self, commands: list[str]) -> list[str]:
        """Send several commands without waiting between them, then read replies.

        RCON responses carry the request id, so PZ can process the commands
        sequentially while we avoid one idle timeout per command. The result
        preserves the input order; missing replies become empty strings.
        """
        cleaned = []
        for command in commands:
            text = (command or '').replace('\x00', '').strip()
            if not text:
                raise RconError('empty command')
            cleaned.append(text)
        if not cleaned:
            return []

        requests: dict[int, int] = {}
        for index, text in enumerate(cleaned):
            requests[self._send(SERVERDATA_EXECCOMMAND, text)] = index

        outputs: list[list[str]] = [[] for _ in cleaned]
        sock = self._require_sock()
        original_timeout = sock.gettimeout()
        first = True
        try:
            while True:
                sock.settimeout(self.timeout if first else RESPONSE_IDLE_TIMEOUT)
                try:
                    packet_id, packet_type, body = _recv_packet(sock)
                except RconTimeout:
                    break
                except RconError as exc:
                    if 'closed' in str(exc).lower():
                        break
                    raise
                first = False
                reply_index = requests.get(packet_id)
                if reply_index is not None and packet_type == SERVERDATA_RESPONSE_VALUE:
                    outputs[reply_index].append(body)
        finally:
            sock.settimeout(original_timeout)
        return [''.join(chunks) for chunks in outputs]

    def _require_sock(self) -> socket.socket:
        if self._sock is None:
            raise RconError('not connected')
        return self._sock


def rcon_execute(host: str, port: int, password: str, command: str, timeout: float = DEFAULT_TIMEOUT) -> str:
    """One-shot: connect + authenticate + run `command` + close. Returns output."""
    with RconClient(host, port, password, timeout=timeout) as client:
        client.authenticate()
        return client.command(command)
