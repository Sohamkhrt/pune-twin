"""Serve an already written preview page on 127.0.0.1 and open it.

    python -m scripts.preview --area pilot [--page 00_stage.html]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import config  # noqa: E402
from pune_twin.preview import serve  # noqa: E402


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=config.AREAS, default="pilot")
    ap.add_argument("--page", default=None, help="file name in data/<area>/preview/ (default: newest)")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    folder = config.area_dir(args.area) / "preview"
    pages = sorted(folder.glob("*.html"), key=lambda p: p.stat().st_mtime)
    if not pages:
        sys.exit(f"No preview pages in {folder}. Run a stage with --preview first.")
    page = folder / args.page if args.page else pages[-1]
    if page.parent != folder or not page.exists():
        sys.exit(f"{args.page} is not a page in {folder}")
    serve(page, args.port)


if __name__ == "__main__":
    main()
