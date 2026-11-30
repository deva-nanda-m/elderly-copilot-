"""
Idempotent migration script to create and backfill `interaction_sessions`
in `backend/eldercare_central.db` from existing `chat_messages` records.

Safe to run multiple times:
- Preserves all existing `chat_messages` rows untouched.
- Groups messages by `(elder_id, session_id)`.
- Never duplicates or overwrites existing `interaction_sessions` rows.
- Marks historical sessions `completed` only when two-way exchange data
  supports it (at least one user message and one assistant/system response),
  otherwise `incomplete`.
"""

import argparse
from pathlib import Path
import sys

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
for path in (str(BACKEND_DIR), str(PROJECT_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from backend.database.mongodb import CentralDatabase, DEFAULT_SQLITE_CENTRAL_PATH


def run_migration(db_path: Path = DEFAULT_SQLITE_CENTRAL_PATH) -> dict:
    """Runs schema creation and idempotent backfill on the target SQLite DB."""
    db = CentralDatabase(sqlite_path=db_path, auto_backfill=False)
    return db.backfill_interaction_sessions()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Backfill interaction_sessions from chat_messages in eldercare_central.db."
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_SQLITE_CENTRAL_PATH,
        help="Path to eldercare_central.db",
    )
    args = parser.parse_args()
    stats = run_migration(args.db_path)
    print(f"Migration complete for {args.db_path}: {stats}")

