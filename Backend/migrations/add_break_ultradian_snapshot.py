from migrations.helpers import add_missing_columns


NEW_COLUMNS = {
    "ultradian_elapsed_at_start": "INTEGER NULL",
}


def run(bind=None):
    if bind is None:
        from db_models.base import engine

        bind = engine

    return add_missing_columns(
        bind,
        "breaks",
        NEW_COLUMNS,
    )


if __name__ == "__main__":
    added = run()

    print(
        "Added:",
        added or "Nothing, all columns already exist",
    )
