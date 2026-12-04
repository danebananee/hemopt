"""Startar hemopt: python -m hemopt [--port 8099]."""

import argparse
import logging
import os

import uvicorn

from .web import create_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="hemopt")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()
    logging.basicConfig(
        level=os.environ.get("HEMOPT_LOG_LEVEL", "info").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
