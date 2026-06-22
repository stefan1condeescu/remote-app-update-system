import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from common import recv_header, recv_payload_if_any, send_msg

BASE_DIR = Path(__file__).resolve().parent
CLIENTS_DIR = BASE_DIR / "client_data"


class ClientApp:
    def __init__(self, client_id: str, host: str, port: int):
        self.client_id = client_id
        self.host = host
        self.port = port
        self.base = CLIENTS_DIR / client_id
        self.apps_dir = self.base / "apps"
        self.pending_dir = self.base / "pending"
        self.state_file = self.base / "state.json"
        self.logs_dir = self.base / "logs"
        self.base.mkdir(parents=True, exist_ok=True)
        self.apps_dir.mkdir(exist_ok=True)
        self.pending_dir.mkdir(exist_ok=True)
        self.logs_dir.mkdir(exist_ok=True)
        self.state = self.load_state()
        self.sock = None
        self.running = {}
        self.stop_event = threading.Event()
        self.send_lock = threading.Lock()

    def load_state(self) -> dict:
        if not self.state_file.exists():
            return {"versions": {}}
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"versions": {}}

    def save_state(self) -> None:
        self.state_file.write_text(json.dumps(self.state, indent=2, sort_keys=True), encoding="utf-8")

    def connect(self) -> None:
        last_error = None
        for _ in range(10):
            try:
                self.sock = socket.create_connection((self.host, self.port))
                break
            except OSError as exc:
                last_error = exc
                time.sleep(1)
        if self.sock is None:
            raise last_error
        threading.Thread(target=self.receiver_loop, daemon=True).start()
        threading.Thread(target=self.retry_loop, daemon=True).start()
        self.send({"type": "HELLO", "client_id": self.client_id})
        self.send({"type": "CHECK", "versions": self.state.get("versions", {})})

    def send(self, msg: dict) -> None:
        with self.send_lock:
            send_msg(self.sock, msg)

    def receiver_loop(self) -> None:
        try:
            while not self.stop_event.is_set():
                header = recv_header(self.sock)
                data = recv_payload_if_any(self.sock, header)
                self.handle_message(header, data)
        except (ConnectionError, OSError):
            if not self.stop_event.is_set():
                print("\n[CLIENT] connection closed")
                self.stop_event.set()

    def handle_message(self, header: dict, data: bytes) -> None:
        msg_type = header.get("type")
        if msg_type == "OK":
            print(f"[OK] {header.get('message', '')}")
        elif msg_type == "ERROR":
            print(f"[ERROR] {header.get('message', '')}")
        elif msg_type == "APPS":
            print("[APPS]")
            for app in header.get("apps", []):
                print(f"  {app['name']}  v{app['version']}  {app['size']} bytes")
        elif msg_type in ("FILE", "UPDATE"):
            self.save_app(header, data, msg_type)
        else:
            print(f"[INFO] {header}")

    def is_running(self, app: str) -> bool:
        item = self.running.get(app)
        if not item:
            return False
        proc, _ = item
        return proc.poll() is None

    def save_app(self, header: dict, data: bytes, msg_type: str) -> None:
        app = header["app"]
        version = int(header["version"])
        if self.is_running(app):
            pending_path = self.pending_dir / app
            pending_path.write_bytes(data)
            (self.pending_dir / f"{app}.version").write_text(str(version))
            print(f"[{msg_type}] {app} v{version} saved pending, app is running")
            return

        target = self.apps_dir / app
        tmp = self.apps_dir / f".{app}.tmp"
        tmp.write_bytes(data)
        os.chmod(tmp, 0o755)
        os.replace(tmp, target)
        self.state.setdefault("versions", {})[app] = version
        self.save_state()
        print(f"[{msg_type}] {app} v{version} saved")

    def retry_loop(self) -> None:
        while not self.stop_event.is_set():
            for path in list(self.pending_dir.iterdir()):
                if path.name.endswith(".version"):
                    continue
                app = path.name
                if self.is_running(app):
                    continue
                version_path = self.pending_dir / f"{app}.version"
                try:
                    version = int(version_path.read_text())
                except (OSError, ValueError):
                    version = 0
                target = self.apps_dir / app
                os.replace(path, target)
                os.chmod(target, 0o755)
                try:
                    version_path.unlink()
                except OSError:
                    pass
                self.state.setdefault("versions", {})[app] = version
                self.save_state()
                print(f"[RETRY] pending update applied for {app} v{version}")
            time.sleep(2)

    def cmd_list(self, args: list) -> None:
        self.send({"type": "LIST"})

    def cmd_download(self, args: list) -> None:
        if not args:
            print("usage: download app1.py")
            return
        self.send({"type": "DOWNLOAD", "app": args[0]})

    def cmd_check(self, args: list) -> None:
        self.send({"type": "CHECK", "versions": self.state.get("versions", {})})

    def cmd_run(self, args: list) -> None:
        if not args:
            print("usage: run app1.py")
            return
        app = args[0]
        path = self.apps_dir / app
        if not path.exists():
            print(f"[RUN] missing local app: {app}")
            return
        if self.is_running(app):
            print(f"[RUN] already running: {app}")
            return
        log_path = self.logs_dir / f"{app}.log"
        log_file = open(log_path, "ab")
        cmd = [sys.executable, str(path)] if app.endswith(".py") else [str(path)]
        proc = subprocess.Popen(cmd, stdout=log_file, stderr=log_file)
        self.running[app] = (proc, log_file)
        print(f"[RUN] {app} pid={proc.pid}, log={log_path}")

    def cmd_stop(self, args: list) -> None:
        if not args:
            print("usage: stop app1.py")
            return
        app = args[0]
        item = self.running.get(app)
        if not item:
            print(f"[STOP] not running: {app}")
            return
        proc, log_file = item
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        log_file.close()
        self.running.pop(app, None)
        print(f"[STOP] stopped {app}")

    def cmd_status(self, args: list) -> None:
        print("[STATUS] local versions:")
        for app, version in sorted(self.state.get("versions", {}).items()):
            flag = "running" if self.is_running(app) else "stopped"
            print(f"  {app} v{version} {flag}")
        pending = [p.name for p in self.pending_dir.iterdir() if not p.name.endswith(".version")]
        if pending:
            print(f"[STATUS] pending: {pending}")

    def cmd_logs(self, args: list) -> None:
        if not args:
            print("usage: logs app1.py")
            return
        log_path = self.logs_dir / f"{args[0]}.log"
        if not log_path.exists():
            print("no log yet")
            return
        print(log_path.read_text(encoding="utf-8", errors="replace")[-1000:])

    def cmd_help(self, args: list) -> None:
        print("commands: list, download <app>, run <app>, stop <app>, status, check, logs <app>, quit")

    def cleanup(self) -> None:
        self.stop_event.set()
        for app in list(self.running):
            self.cmd_stop([app])
        if self.sock:
            try:
                self.send({"type": "QUIT"})
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass

    def interactive(self) -> None:
        commands = {
            "list": self.cmd_list,
            "download": self.cmd_download,
            "check": self.cmd_check,
            "run": self.cmd_run,
            "stop": self.cmd_stop,
            "status": self.cmd_status,
            "logs": self.cmd_logs,
            "help": self.cmd_help,
        }
        self.cmd_help([])
        while not self.stop_event.is_set():
            try:
                line = input(f"{self.client_id}> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not line:
                continue
            parts = line.split()
            cmd, args = parts[0], parts[1:]
            if cmd in ("quit", "exit"):
                break
            action = commands.get(cmd)
            if action:
                action(args)
            else:
                print("unknown command, type help")
        self.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("client_id")
    parser.add_argument("host", nargs="?", default="127.0.0.1")
    parser.add_argument("port", nargs="?", type=int, default=5000)
    args = parser.parse_args()
    client = ClientApp(args.client_id, args.host, args.port)
    client.connect()
    client.interactive()


if __name__ == "__main__":
    main()
