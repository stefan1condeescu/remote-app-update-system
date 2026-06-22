import argparse
import json
import os
import socket
import stat
import threading
from dataclasses import dataclass, field
from pathlib import Path

from common import recv_header, recv_payload_if_any, send_bytes, send_msg

BASE_DIR = Path(__file__).resolve().parent
APPS_DIR = Path(os.environ.get("APPS_DIR", BASE_DIR / "server_apps"))
VERSIONS_FILE = APPS_DIR / "versions.json"
DOWNLOADS_FILE = APPS_DIR / "downloads.json"

apps_lock = threading.Lock()
clients_lock = threading.Lock()
versions = {}
client_downloads = {}
clients = {}


@dataclass
class ClientInfo:
    client_id: str
    conn: socket.socket
    addr: tuple
    send_lock: threading.Lock = field(default_factory=threading.Lock)


def app_code(name: str, version: int) -> str:
    return f'''#!/usr/bin/env python3
import time

APP_NAME = "{name}"
VERSION = {version}

print(f"{{APP_NAME}} version {{VERSION}} started", flush=True)
try:
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    print(f"{{APP_NAME}} stopped", flush=True)
'''


def load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default


def save_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def make_executable(path: Path) -> None:
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def prepare_files() -> None:
    global versions, client_downloads
    APPS_DIR.mkdir(exist_ok=True)

    defaults = {"app1.py": 1, "app2.py": 1}
    for name, version in defaults.items():
        path = APPS_DIR / name
        if not path.exists():
            path.write_text(app_code(name, version), encoding="utf-8")
            make_executable(path)

    versions = load_json(VERSIONS_FILE, defaults)
    for name, version in defaults.items():
        versions.setdefault(name, version)
    save_json(VERSIONS_FILE, versions)

    loaded = load_json(DOWNLOADS_FILE, {})
    client_downloads = {client: set(apps) for client, apps in loaded.items()}


def save_downloads() -> None:
    data = {client: sorted(apps) for client, apps in client_downloads.items()}
    save_json(DOWNLOADS_FILE, data)


def list_apps() -> list:
    with apps_lock:
        result = []
        for name in sorted(versions):
            path = APPS_DIR / name
            if path.exists():
                result.append({
                    "name": name,
                    "version": int(versions[name]),
                    "size": path.stat().st_size,
                })
        return result


def read_app(name: str):
    with apps_lock:
        if name not in versions:
            return None, None
        path = APPS_DIR / name
        if not path.exists():
            return None, None
        return int(versions[name]), path.read_bytes()


def send_locked(info: ClientInfo, header: dict, data: bytes | None = None) -> bool:
    try:
        with info.send_lock:
            if data is None:
                send_msg(info.conn, header)
            else:
                send_bytes(info.conn, header, data)
        return True
    except OSError:
        return False


def record_download(client_id: str, app: str) -> None:
    with clients_lock:
        client_downloads.setdefault(client_id, set()).add(app)
        save_downloads()
        view = {c: sorted(a) for c, a in client_downloads.items()}
    print(f"[DOWNLOADS] {view}", flush=True)


def publish_app(app: str, data: bytes):
    with apps_lock:
        if app not in versions:
            return False, f"unknown app: {app}", None
        path = APPS_DIR / app
        if not path.exists():
            return False, f"missing app file: {app}", None
        path.write_bytes(data)
        make_executable(path)
        versions[app] = int(versions.get(app, 0)) + 1
        save_json(VERSIONS_FILE, versions)
        new_version = int(versions[app])

    with clients_lock:
        target_ids = [c for c, apps in client_downloads.items() if app in apps]
        active_targets = [clients[c] for c in target_ids if c in clients]

    print(f"[PUBLISH] {app} is now v{new_version}", flush=True)
    print(f"[PUBLISH] clients with this app: {target_ids}", flush=True)

    for info in active_targets:
        t = threading.Thread(
            target=push_update,
            args=(info, app, new_version, data),
            daemon=True,
        )
        t.start()

    return True, f"published {app} v{new_version}", new_version


def push_update(info: ClientInfo, app: str, version: int, data: bytes) -> None:
    header = {"type": "UPDATE", "app": app, "version": version}
    ok = send_locked(info, header, data)
    if ok:
        print(f"[PUSH] sent {app} v{version} to {info.client_id}", flush=True)
    else:
        print(f"[PUSH] failed for {info.client_id}", flush=True)


def handle_check(info: ClientInfo, client_versions: dict) -> None:
    client_id = info.client_id
    with clients_lock:
        for app in client_versions:
            if app in versions:
                client_downloads.setdefault(client_id, set()).add(app)
        save_downloads()

    for app, local_version in client_versions.items():
        try:
            local_version = int(local_version)
        except (TypeError, ValueError):
            local_version = 0
        server_version, data = read_app(app)
        if server_version is not None and server_version > local_version:
            header = {"type": "UPDATE", "app": app, "version": server_version}
            send_locked(info, header, data)

    send_locked(info, {"type": "OK", "message": "check done"})


def handle_client(conn: socket.socket, addr: tuple) -> None:
    client_id = None
    info = None
    try:
        while True:
            header = recv_header(conn)
            data = recv_payload_if_any(conn, header)
            msg_type = header.get("type")

            if msg_type == "HELLO":
                client_id = str(header.get("client_id", "")).strip()
                if not client_id:
                    send_msg(conn, {"type": "ERROR", "message": "missing client_id"})
                    break
                info = ClientInfo(client_id, conn, addr)
                with clients_lock:
                    old = clients.get(client_id)
                    if old and old.conn is not conn:
                        try:
                            old.conn.close()
                        except OSError:
                            pass
                    clients[client_id] = info
                    client_downloads.setdefault(client_id, set())
                    save_downloads()
                print(f"[CONNECT] {client_id} from {addr}", flush=True)
                send_locked(info, {"type": "OK", "message": "connected"})

            elif msg_type == "LIST":
                if not info:
                    send_msg(conn, {"type": "ERROR", "message": "send HELLO first"})
                    continue
                send_locked(info, {"type": "APPS", "apps": list_apps()})

            elif msg_type == "DOWNLOAD":
                if not info:
                    send_msg(conn, {"type": "ERROR", "message": "send HELLO first"})
                    continue
                app = str(header.get("app", ""))
                version, file_data = read_app(app)
                if version is None:
                    send_locked(info, {"type": "ERROR", "message": f"app not found: {app}"})
                    continue
                record_download(client_id, app)
                print(f"[DOWNLOAD] {client_id} downloaded {app}", flush=True)
                send_locked(info, {"type": "FILE", "app": app, "version": version}, file_data)

            elif msg_type == "CHECK":
                if not info:
                    send_msg(conn, {"type": "ERROR", "message": "send HELLO first"})
                    continue
                handle_check(info, header.get("versions", {}))

            elif msg_type == "PUBLISH":
                app = str(header.get("app", ""))
                ok, message, version = publish_app(app, data)
                response = {"type": "OK" if ok else "ERROR", "message": message}
                if version is not None:
                    response["version"] = version
                send_msg(conn, response)
                break

            elif msg_type == "QUIT":
                break

            else:
                target = info if info else None
                response = {"type": "ERROR", "message": f"bad request: {msg_type}"}
                if target:
                    send_locked(target, response)
                else:
                    send_msg(conn, response)
    except (ConnectionError, OSError):
        pass
    finally:
        if client_id:
            with clients_lock:
                current = clients.get(client_id)
                if current and current.conn is conn:
                    del clients[client_id]
            print(f"[DISCONNECT] {client_id}", flush=True)
        try:
            conn.close()
        except OSError:
            pass


def start_server(host: str, port: int) -> None:
    prepare_files()
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((host, port))
    server.listen(20)
    print(f"[SERVER] listening on {host}:{port}", flush=True)
    print(f"[SERVER] apps dir: {APPS_DIR}", flush=True)

    while True:
        conn, addr = server.accept()
        thread = threading.Thread(target=handle_client, args=(conn, addr), daemon=True)
        thread.start()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("host", nargs="?", default="0.0.0.0")
    parser.add_argument("port", nargs="?", type=int, default=5000)
    args = parser.parse_args()
    start_server(args.host, args.port)


if __name__ == "__main__":
    main()
