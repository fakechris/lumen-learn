"""Copy a live learning database or restore a snapshot into a new file."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory


def snapshot(source: Path, destination: Path):
    source = source.resolve(strict=True)
    destination = destination.absolute()
    if any(Path(str(destination) + suffix).exists() for suffix in ("", "-wal", "-shm", "-journal")):
        raise FileExistsError(destination)
    with TemporaryDirectory(dir=destination.parent) as directory:
        temp = Path(directory) / "snapshot.db"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            src.execute("SELECT 1 FROM learner_events_v2 LIMIT 1")
            with closing(sqlite3.connect(temp)) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("snapshot failed integrity check")
        temp.chmod(0o600)
        os.link(temp, destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    snapshot(args.source, args.destination)
