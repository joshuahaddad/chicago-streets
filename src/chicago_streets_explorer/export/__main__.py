"""`python -m chicago_streets_explorer.export 2026-12-17 [more days | --all]`: export finished service days."""

import argparse
import sys
from datetime import date

from chicago_streets.database.connection import DATABASE_URL_VARIABLE
from chicago_streets_explorer.export.day import export_day, finished_days
from chicago_streets_explorer.settings import Settings


def main() -> int:
    """Export each day in turn. The exit code is 1 when any day fails a check."""
    parser = argparse.ArgumentParser(prog="python -m chicago_streets_explorer.export", description=__doc__)
    parser.add_argument("days", nargs="*", type=date.fromisoformat, help="service days, as 2026-12-17")
    parser.add_argument("--all", action="store_true", help="every service day that has labels")
    parser.add_argument("--workers", type=int, default=3, help="processes that judge pings (default: 3)")
    args = parser.parse_args()
    if bool(args.days) == args.all:
        parser.error("name the days, or give --all")
    settings = Settings.from_environment()
    if settings.database_url is None:
        raise SystemExit(f"{DATABASE_URL_VARIABLE} isn't set.")
    url, data_dir, timeout_s = settings.database_url, settings.data_dir, settings.export_timeout_s
    ok = True
    for day in args.days or finished_days(url, timeout_s=timeout_s):
        manifest = export_day(url, day, data_dir=data_dir, workers=args.workers, timeout_s=timeout_s)
        ok &= manifest["checks_ok"] is True
        failed = [f"{c['name']} {c['counts']} {c['examples']}" for c in manifest["checks"] if not c["ok"]]
        print(day, manifest["rows"], f"{manifest['seconds']} s, {manifest['peak_memory_mb']} MB", failed or "checks ok")
        sys.stdout.flush()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
