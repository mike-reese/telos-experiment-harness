"""`telos-experiment observe [--port 8765] [--config observer.yaml]`."""

import argparse
import sys
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

from .app import Observer
from .config import ConfigError, load_config

HOST = "127.0.0.1"


class Server(ThreadingMixIn, WSGIServer):
    """One thread for each request, so that a slow git log blocks no other page."""

    daemon_threads = True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="telos-experiment observe")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--config", default="observer.yaml")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    app = Observer(config)
    with make_server(HOST, args.port, app, server_class=Server) as server:
        print(f"http://{HOST}:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
