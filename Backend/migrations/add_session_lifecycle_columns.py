# Adds persistent session pause information to existing databases.

from migrations.helpers import add_missing_columns


NEW_COLUMNS = {
    "paused_at": "DATETIME NULL",
    "paused_seconds": "INTEGER NOT NULL DEFAULT 0",
}


def run(bind=None):
    if bind is None:
        from db_models.base import engine

        bind = engine

    return add_missing_columns(
        bind,
        "sessions",
        NEW_COLUMNS,
    )


if __name__ == "__main__":
    added = run()

    print(
        "Added:",
        ", ".join(added)
        if added
        else "Nothing, all columns already exist",
    )
