"""``pixcut-studio`` command line: run the studio server or talk to the printer directly."""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import List, Optional


def _serve(argv: List[str]) -> None:
    import uvicorn

    from .config import ServerConfig, dump_default_config
    from .server.app import create_app

    ap = argparse.ArgumentParser(prog="pixcut-studio serve", description="Run the PixCut Studio web server")
    ap.add_argument("--config", type=Path, help="JSON config file (see `pixcut-studio serve --print-config`)")
    ap.add_argument("--host", help="bind address (default 127.0.0.1; 0.0.0.0 to allow other devices)")
    ap.add_argument("--port", type=int)
    ap.add_argument("--data-dir", type=Path)
    ap.add_argument("--simulate", action="store_true", help="use the simulated printer (no USB)")
    ap.add_argument("--admin-host", action="append", help="address/CIDR that counts as the kiosk (repeatable)")
    ap.add_argument("--print-config", action="store_true", help="print the default config and exit")
    ap.add_argument("--log-level", default="info")
    args = ap.parse_args(argv)
    if args.print_config:
        print(dump_default_config())
        return
    cfg = ServerConfig.load(args.config)
    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port
    if args.data_dir:
        cfg.data_dir = args.data_dir
    if args.simulate:
        cfg.printer_backend = "simulator"
    if args.admin_host:
        cfg.admin_hosts = args.admin_host
    logging.basicConfig(level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = create_app(cfg)
    # proxy_headers=False: the staff check must see the real TCP peer address.
    # timeout_graceful_shutdown: don't wait for long-polling browsers; the
    # print worker's own wait (shutdown_print_wait_s) is what matters.
    uvicorn.run(app, host=cfg.host, port=cfg.port, proxy_headers=False, log_level=args.log_level,
                timeout_graceful_shutdown=5)


def main(argv: Optional[List[str]] = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "usage: pixcut-studio <command> [options]\n\n"
            "commands:\n"
            "  serve     run the PixCut Studio web server (kiosk UI + API)\n"
            "  printer   low-level printer tools: send, query, scan, job, printer, convert, probe\n"
            "            (run `pixcut-studio printer -h` for details)\n"
        )
        return
    cmd, rest = argv[0], argv[1:]
    if cmd == "serve":
        _serve(rest)
    elif cmd == "printer":
        from .printer.cli import main as printer_main

        printer_main(rest)
    else:
        print(f"unknown command {cmd!r}; try `pixcut-studio --help`", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
