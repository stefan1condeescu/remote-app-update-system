import argparse
import socket
from pathlib import Path

from common import recv_header, send_bytes


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("app")
    parser.add_argument("file")
    parser.add_argument("host", nargs="?", default="127.0.0.1")
    parser.add_argument("port", nargs="?", type=int, default=5000)
    args = parser.parse_args()

    data = Path(args.file).read_bytes()
    with socket.create_connection((args.host, args.port)) as sock:
        send_bytes(sock, {"type": "PUBLISH", "app": args.app}, data)
        response = recv_header(sock)
        print(response)


if __name__ == "__main__":
    main()
