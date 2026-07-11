import os
import shutil
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.resolve()
DATA_DIR = PROJECT_ROOT / "data"
BACKUP_BASE_DIR = Path.home() / "Documents" / "ma-gap-finder-backup"
MAX_BACKUPS = 10


def backup_data() -> str | None:
    """Copy the entire data/ folder to a timestamped backup under Documents.

    Returns the path to the new backup folder, or None if there is no data to back up.
    """
    if not DATA_DIR.exists():
        return None

    BACKUP_BASE_DIR.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    backup_dir = BACKUP_BASE_DIR / timestamp
    backup_dir.mkdir(parents=True, exist_ok=True)

    shutil.copytree(
        DATA_DIR,
        backup_dir / "data",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("*.tmp"),
    )

    _prune_old_backups()

    print(f"Backed up data to: {backup_dir}")
    return str(backup_dir)


def _prune_old_backups() -> None:
    """Keep only the most recent MAX_BACKUPS timestamped backup folders."""
    if not BACKUP_BASE_DIR.exists():
        return

    backups = sorted(
        [d for d in BACKUP_BASE_DIR.iterdir() if d.is_dir()],
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )

    for old_backup in backups[MAX_BACKUPS:]:
        try:
            shutil.rmtree(old_backup)
            print(f"Pruned old backup: {old_backup}")
        except Exception as e:
            print(f"Failed to prune old backup {old_backup}: {e}")
