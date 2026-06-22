import json
import shutil
import stat
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SERVER_APPS = BASE_DIR / "server_apps"
CLIENT_DATA = BASE_DIR / "client_data"
NEW_VERSIONS = BASE_DIR / "new_versions"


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


def write_app(path: Path, name: str, version: int) -> None:
    path.write_text(app_code(name, version), encoding="utf-8")
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def main() -> None:
    shutil.rmtree(SERVER_APPS, ignore_errors=True)
    shutil.rmtree(CLIENT_DATA, ignore_errors=True)
    SERVER_APPS.mkdir(exist_ok=True)
    NEW_VERSIONS.mkdir(exist_ok=True)

    write_app(SERVER_APPS / "app1.py", "app1.py", 1)
    write_app(SERVER_APPS / "app2.py", "app2.py", 1)
    write_app(NEW_VERSIONS / "app1_v2.py", "app1.py", 2)
    write_app(NEW_VERSIONS / "app1_v3.py", "app1.py", 3)

    (SERVER_APPS / "versions.json").write_text(
        json.dumps({"app1.py": 1, "app2.py": 1}, indent=2),
        encoding="utf-8",
    )
    (SERVER_APPS / "downloads.json").write_text(json.dumps({}, indent=2), encoding="utf-8")
    print("demo reset done")


if __name__ == "__main__":
    main()
