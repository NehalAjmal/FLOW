# Beta feedback (Dec 2026): no prompt when the tester watched a film or did nothing,
# and the "focus dip" prompt came in the middle of good work.
# These run the real engines (no mocks), with no camera and no heart rate, as testers had.
from test_session_explainability import db, NOW, SESSION_ID, stored_prompts  # noqa: F401  (db is a fixture)
from sessions import service


def tick(db, *, keys=0, switches=0, idle=30, window="browser"):
    return service.ingest_signal(
        db=db, session_id=SESSION_ID, keystroke_count=keys, window_switches=switches,
        idle_seconds=idle, mouse_distance_px=0, active_window=window,
        timestamp=NOW.isoformat(), camera=None,
    )


def ticks(db, minutes, **kw):
    live = None
    for _ in range(int(minutes * 2)):          # one tick every 30 seconds
        live = tick(db, **kw)
    return live


def test_doing_nothing_prompts_after_about_four_minutes(db):
    live = ticks(db, 3.5)                       # no key, no mouse, no switch
    assert live["state"] == "passive"
    assert stored_prompts(db) == []             # not yet
    live = ticks(db, 1)
    assert live["intervention"] and live["intervention"]["kind"] == "passive"
    assert len(stored_prompts(db)) == 1
    ticks(db, 5)
    assert len(stored_prompts(db)) == 1         # once per idle spell, not every tick


def test_video_app_in_front_counts_as_passive(db):
    live = ticks(db, 5, keys=0, idle=30, window="entertainment")
    assert live["state"] == "passive"
    assert [p.kind for p in stored_prompts(db)] == ["passive"]


def test_typing_or_scrolling_is_not_idle(db):
    ticks(db, 10, keys=25, switches=1, idle=2, window="development")   # working
    ticks(db, 10, keys=0, switches=0, idle=3, window="browser")        # reading, mouse moving
    assert stored_prompts(db) == []


def test_short_pause_does_not_prompt(db):
    ticks(db, 10, keys=25, switches=1, idle=2, window="development")
    live = ticks(db, 0.5)                                              # 30 s thinking
    assert live["state"] != "passive"
    ticks(db, 5, keys=25, switches=1, idle=2, window="development")
    assert stored_prompts(db) == []
