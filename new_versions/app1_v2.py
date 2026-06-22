#!/usr/bin/env python3
import time

APP_NAME = "app1.py"
VERSION = 2

print(f"{APP_NAME} version {VERSION} started", flush=True)
try:
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    print(f"{APP_NAME} stopped", flush=True)
