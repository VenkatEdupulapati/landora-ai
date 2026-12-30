"""Online production backup utility (WAL-safe SQLite snapshot + artifact archive)."""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from config import DATA_DIR, DB_PATH  # noqa: E402
from services.storage_service import archive_artifact_if_enabled  # noqa: E402


def create_backup(output_dir: Path, include_outputs: bool = True) -> dict[str, str]:
    """Create a crash-consistent SQLite backup plus zipped outputs snapshot."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snap_dir = output_dir / f"landora_backup_{ts}"
    snap_dir.mkdir(parents=True, exist_ok=True)

    db_dest = snap_dir / "app.db"
    src_conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
    dst_conn = sqlite3.connect(str(db_dest))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    info: dict[str, str] = {"snapshot_dir": str(snap_dir), "db_backup": str(db_dest)}

    if include_outputs and (DATA_DIR / "outputs").is_dir():
        archive_base = snap_dir / "outputs_archive"
        zip_path = Path(shutil.make_archive(str(archive_base), "zip", str(DATA_DIR / "outputs")))
        info["outputs_zip"] = str(zip_path)
        s3_uri = archive_artifact_if_enabled(zip_path, f"backups/{zip_path.name}")
        if s3_uri:
            info["s3_outputs_uri"] = s3_uri

    s3_db = archive_artifact_if_enabled(db_dest, f"backups/{ts}_app.db")
    if s3_db:
        info["s3_db_uri"] = s3_db

    return info


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create Landora Ai online backup.")
    parser.add_argument(
        "--out",
        default=str(BACKEND_DIR / "backups"),
        help="Target backup directory",
    )
    parser.add_argument("--no-outputs", action="store_true", help="Skip zipping outputs folder")
    args = parser.parse_args()
    res = create_backup(Path(args.out), include_outputs=not args.no_outputs)
    print(res)
