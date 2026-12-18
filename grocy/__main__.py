"""Run the server: ``python -m grocy [--host 0.0.0.0] [--port 8080]``."""

from __future__ import annotations

import argparse

import uvicorn

from .app import create_app
from .config import load_config


def main():
    parser = argparse.ArgumentParser(description="Grocy server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--data-path", default=None, help="Directory for the database and uploaded files")
    args = parser.parse_args()
    cfg = load_config(**({"data_path": args.data_path} if args.data_path else {}))
    uvicorn.run(create_app(cfg), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
