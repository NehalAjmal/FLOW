import pytest
from ml_models.fatigue_window import FatigueWindow

@pytest.mark.parametrize("fps", [10, 25, 60])
def test_short_blinks(fps):
    w = FatigueWindow()
    for i in range(fps * 30):
        t = i / fps
        score = w.update(.5 if t % 2 < .15 else 1., t)
    assert score == 0

@pytest.mark.parametrize("fps", [10, 25, 60])
def test_microsleep_survives_sampling(fps):
    w = FatigueWindow()
    for i in range(fps * 30 + 1):
        t = i / fps
        score = w.update(.5 if 10 <= t < 13 else 1., t)
    assert score >= .9

def test_reset_and_gap():
    w = FatigueWindow()
    for i in range(31):
        w.update(.5, i / 10)
    assert w.score >= .9
    assert w.update(1., 10.) == 0
    w.reset()
    assert w.update(1., 11.) == 0

def test_peak_expires():
    w = FatigueWindow()
    for i in range(31):
        w.update(.5, i / 10)
    for i in range(31, 701):
        score = w.update(1., i / 10)
    assert score < .5
