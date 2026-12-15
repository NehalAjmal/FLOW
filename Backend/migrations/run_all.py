# migrations/run_all.py
# Brings any database up to date in one go: creates missing tables, then adds
# missing columns to old ones. Safe to run every time (run_all.bat does).
# Run from Backend:   python -m migrations.run_all

import importlib

STEPS = [
    "migrations.add_break_columns",
    "migrations.add_settings_columns",
    "migrations.add_user_mfa_columns",
    "migrations.add_session_pause_columns",
]


def run(bind=None):
    import db_models  # noqa: registers every table
    from db_models.base import Base, engine
    bind = bind or engine
    Base.metadata.create_all(bind)          # new tables only; never touches existing ones
    added = {}
    for name in STEPS:
        cols = importlib.import_module(name).run(bind)
        if cols:
            added[name.split(".")[-1]] = cols
    return added


if __name__ == "__main__":
    added = run()
    if added:
        for step, cols in added.items():
            print(f"   {step}: added {', '.join(cols)}")
    else:
        print("   database is up to date")
