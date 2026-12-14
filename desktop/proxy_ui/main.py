#!/usr/bin/env python3
"""Codex Spring Console - pywebview cross-platform entry point."""

from __future__ import annotations

import argparse
import os
import pathlib
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import webview  # noqa: E402

from .api import ConsoleService, HostApi  # noqa: E402


def parse_args():
    parser = argparse.ArgumentParser(description="Codex Spring Console")
    parser.add_argument("--port", type=int, default=15721)
    parser.add_argument("--base-dir", default="")
    parser.add_argument("--config", default="", help="optional Codex config.toml override")
    parser.add_argument("--models", default="", help="optional Codex models.json override")
    parser.add_argument("--debug", action="store_true")
    return parser.parse_args()


def main():
    args = parse_args()
    base_dir = args.base_dir or os.path.join(
        os.path.expanduser("~"), ".codex", "agnes-proxy", "proxy_ui")
    os.makedirs(base_dir, exist_ok=True)
    service = ConsoleService(
        base_dir=base_dir,
        port=args.port,
        config_path=args.config,
        models_path=args.models,
    )
    index = pathlib.Path(service.web_dir) / "index.html"
    if not index.exists():
        raise SystemExit("missing web/index.html: %s" % index)

    window = webview.create_window(
        "Codex Spring Console",
        index.as_uri(),
        js_api=HostApi(service),
        width=1440,
        height=900,
        min_size=(1100, 700),
        resizable=True,
        text_select=True,
    )
    webview.start(debug=args.debug)


if __name__ == "__main__":
    main()
