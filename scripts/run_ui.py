"""Launch the interactive 2D Floor Plan Generator testing UI."""

from __future__ import annotations

import argparse

from floorplan_gen.web_ui import serve_ui


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the 2D Floor Plan Generator Web UI.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    serve_ui(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
