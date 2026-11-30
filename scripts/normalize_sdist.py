from __future__ import annotations

import argparse
import copy
import gzip
import os
import tarfile
import tempfile
from pathlib import Path


def normalize_sdist(archive: Path, epoch: int) -> None:
    archive = archive.resolve()
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{archive.name}.",
        suffix=".tmp",
        dir=archive.parent,
    )
    os.close(fd)
    temporary = Path(temporary_name)

    try:
        with tarfile.open(archive, "r:gz") as source:
            with temporary.open("wb") as raw:
                with gzip.GzipFile(
                    filename="",
                    fileobj=raw,
                    mode="wb",
                    compresslevel=9,
                    mtime=epoch,
                ) as compressed:
                    with tarfile.open(
                        fileobj=compressed,
                        mode="w",
                        format=tarfile.PAX_FORMAT,
                    ) as target:
                        for original in source:
                            member = copy.copy(original)
                            member.mtime = epoch
                            member.uid = 0
                            member.gid = 0
                            member.uname = ""
                            member.gname = ""
                            member.pax_headers = {
                                key: value
                                for key, value in member.pax_headers.items()
                                if key not in {"atime", "ctime", "mtime"}
                            }

                            if member.isfile():
                                extracted = source.extractfile(original)
                                if extracted is None:
                                    raise RuntimeError(
                                        f"Cannot read archive member: {member.name}"
                                    )
                                with extracted:
                                    target.addfile(member, extracted)
                            else:
                                target.addfile(member)

        os.replace(temporary, archive)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "--epoch",
        type=int,
        default=int(os.environ.get("SOURCE_DATE_EPOCH", "0")),
    )
    args = parser.parse_args()

    if not args.archive.is_file():
        parser.error(f"Archive does not exist: {args.archive}")
    if args.epoch < 0:
        parser.error("SOURCE_DATE_EPOCH must be non-negative")

    normalize_sdist(args.archive, args.epoch)
    print(f"Normalized source archive: {args.archive}")
    print(f"SOURCE_DATE_EPOCH: {args.epoch}")


if __name__ == "__main__":
    main()
