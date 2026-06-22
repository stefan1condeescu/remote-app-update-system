import json
import socket
import struct

HEADER_SIZE = 4
ENCODING = "utf-8"


def recv_exact(conn: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise ConnectionError("connection closed")
        data += chunk
    return data


def send_header(conn: socket.socket, header: dict) -> None:
    raw = json.dumps(header).encode(ENCODING)
    conn.sendall(struct.pack("!I", len(raw)))
    conn.sendall(raw)


def recv_header(conn: socket.socket) -> dict:
    raw_len = recv_exact(conn, HEADER_SIZE)
    msg_len = struct.unpack("!I", raw_len)[0]
    raw = recv_exact(conn, msg_len)
    return json.loads(raw.decode(ENCODING))


def send_msg(conn: socket.socket, header: dict) -> None:
    send_header(conn, header)


def send_bytes(conn: socket.socket, header: dict, data: bytes) -> None:
    msg = dict(header)
    msg["size"] = len(data)
    send_header(conn, msg)
    if data:
        conn.sendall(data)


def recv_payload_if_any(conn: socket.socket, header: dict) -> bytes:
    size = int(header.get("size", 0))
    if size <= 0:
        return b""
    return recv_exact(conn, size)
