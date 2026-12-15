# migrations/add_session_pause_columns.py
# Columns for pausing a session (POST /session/{id}/pause). Safe to run twice.
# Run from Backend:   python -m migrations.add_session_pause_columns

from migrations.helpers import add_missing_columns

NEW_COLUMNS = {
    "paused_at":      "DATETIME NULL",
    "paused_seconds": "INTEGER NOT NULL DEFAULT 0",
}


def run(bind=None):
    if bind is None:
        from db_models.base import engine as bind
    return add_missing_columns(bind, "sessions", NEW_COLUMNS)


if __name__ == "__main__":
    added = run()
    print("added:", ", ".join(added) if added else "nothing, all columns already exist")
