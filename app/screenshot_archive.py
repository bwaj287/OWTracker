from __future__ import annotations

import argparse
import re
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parents[1]
SCREENSHOTS_DIR = BASE_DIR / "screenshots"
ARCHIVE_DIR = BASE_DIR / "archives" / "screenshots"
CACHE_DIR = BASE_DIR / "cache" / "screenshots"

SCREENSHOT_NAME_PATTERN = re.compile(r"ow_(\d{4})(\d{2})(\d{2})_.*\.(png|jpg|jpeg|bmp)$", re.IGNORECASE)


@dataclass(frozen=True)
class ArchiveSummary:
    scanned: int
    eligible: int
    archived: int
    deleted: int
    skipped: int
    bytes_archived: int
    dry_run: bool


def screenshot_partition_key(path: str | Path) -> str | None:
    match = SCREENSHOT_NAME_PATTERN.match(Path(path).name)
    if not match:
        return None
    captured_date = datetime(
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
    )
    iso_year, iso_week, _weekday = captured_date.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def screenshot_archive_path(path: str | Path) -> Path | None:
    partition = screenshot_partition_key(path)
    if not partition:
        return None
    return ARCHIVE_DIR / f"screenshots_{partition}.zip"


def zip_member_name(path: str | Path) -> str:
    return Path(path).name


def resolve_screenshot_path(path: str | Path | None) -> Path | None:
    if not path:
        return None

    original_path = Path(path)
    if original_path.exists():
        return original_path

    archive_path = screenshot_archive_path(original_path)
    if archive_path is None or not archive_path.exists():
        return original_path

    member_name = zip_member_name(original_path)
    partition = screenshot_partition_key(original_path) or "unknown"
    restored_path = CACHE_DIR / partition / member_name
    if restored_path.exists():
        return restored_path

    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            if member_name not in archive.namelist():
                return original_path
            restored_path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member_name, "r") as source, restored_path.open("wb") as target:
                target.write(source.read())
        return restored_path
    except (OSError, zipfile.BadZipFile):
        return original_path


def archive_screenshots(
    *,
    keep_days: int = 7,
    dry_run: bool = False,
    screenshots_dir: Path = SCREENSHOTS_DIR,
    archive_dir: Path = ARCHIVE_DIR,
) -> ArchiveSummary:
    cutoff = datetime.now() - timedelta(days=max(0, keep_days))
    files = [
        path
        for path in screenshots_dir.iterdir()
        if path.is_file() and SCREENSHOT_NAME_PATTERN.match(path.name)
    ]

    scanned = len(files)
    eligible_files: list[Path] = []
    for path in files:
        match = SCREENSHOT_NAME_PATTERN.match(path.name)
        if match is None:
            continue
        captured_at = datetime(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if captured_at < cutoff:
            eligible_files.append(path)

    archived = 0
    deleted = 0
    skipped = 0
    bytes_archived = 0
    by_archive: dict[Path, list[Path]] = {}
    for path in eligible_files:
        archive_path = screenshot_archive_path(path)
        if archive_path is None:
            skipped += 1
            continue
        archive_path = archive_dir / archive_path.name
        by_archive.setdefault(archive_path, []).append(path)

    for archive_path, paths in sorted(by_archive.items()):
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        existing_members: set[str] = set()
        if archive_path.exists():
            try:
                with zipfile.ZipFile(archive_path, "r") as archive:
                    existing_members = set(archive.namelist())
            except zipfile.BadZipFile:
                skipped += len(paths)
                continue

        if dry_run:
            for path in paths:
                if zip_member_name(path) in existing_members:
                    skipped += 1
                else:
                    archived += 1
                    bytes_archived += path.stat().st_size
            continue

        written_paths: list[Path] = []
        with zipfile.ZipFile(archive_path, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for path in paths:
                member_name = zip_member_name(path)
                if member_name in existing_members:
                    skipped += 1
                    written_paths.append(path)
                    continue
                archive.write(path, member_name)
                existing_members.add(member_name)
                written_paths.append(path)
                archived += 1
                bytes_archived += path.stat().st_size

        try:
            with zipfile.ZipFile(archive_path, "r") as archive:
                bad_member = archive.testzip()
        except zipfile.BadZipFile:
            bad_member = "archive"
        if bad_member is not None:
            skipped += len(written_paths)
            continue

        for path in written_paths:
            try:
                path.unlink()
                deleted += 1
            except OSError:
                skipped += 1

    return ArchiveSummary(
        scanned=scanned,
        eligible=len(eligible_files),
        archived=archived,
        deleted=deleted,
        skipped=skipped,
        bytes_archived=bytes_archived,
        dry_run=dry_run,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Archive old OWTracker screenshots into weekly zip partitions.")
    parser.add_argument("--keep-days", type=int, default=7, help="Keep this many recent days unarchived.")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be archived without deleting files.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    summary = archive_screenshots(keep_days=args.keep_days, dry_run=args.dry_run)
    print(asdict(summary))
    if summary.bytes_archived:
        print(f"candidate bytes: {summary.bytes_archived:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
