"""Delete stored audio once it is no longer needed.

    python -m app.prune --days 7 [--dry-run]

Transcripts are small and stay in the database; the audio behind them is not
small and is the part that fills a disk. It is also the part people would
rather was not kept: a recording of somebody's voice is worth deleting as
soon as it has served its purpose.

Only the files go. The jobs stay, so history and the ledger still read
correctly -- a transcription whose audio has been pruned simply has no audio
to play back.
"""

from __future__ import annotations

import argparse
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Job

log = logging.getLogger("ovoza.prune")


def prune(days: int, *, dry_run: bool = False) -> tuple[int, int]:
    """Remove audio for jobs older than ``days``.

    Returns the number of files removed and the bytes recovered.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    removed = 0
    freed = 0

    with SessionLocal() as db:
        jobs = db.scalars(select(Job).where(Job.created_at < cutoff)).all()

        for job in jobs:
            original = Path(job.stored_path)

            # The worker writes a converted copy next to the original; both
            # go, or the directory keeps growing by the larger of the two.
            candidates = [original, original.with_name(f"{original.stem}-16k.wav")]

            for path in candidates:
                if not path.exists():
                    continue

                size = path.stat().st_size

                if dry_run:
                    log.info("would delete %s (%s bytes)", path, size)
                else:
                    try:
                        path.unlink()
                    except OSError as exc:
                        log.warning("could not delete %s: %s", path, exc)
                        continue

                removed += 1
                freed += size

    return removed, freed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="delete audio for jobs older than this many days (default: 7)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would be deleted without deleting it",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    removed, freed = prune(args.days, dry_run=args.dry_run)

    verb = "would free" if args.dry_run else "freed"
    log.info("%s files, %s %.1f MB", removed, verb, freed / (1024 * 1024))


if __name__ == "__main__":
    main()
