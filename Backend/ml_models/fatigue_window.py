"""Time-based EAR heuristic; not a clinically validated fatigue measure."""
import math

class FatigueWindow:
    def __init__(self):
        self.reset()

    def reset(self):
        self.last = None
        self.closed_since = None
        self.score = 0.0
        self.peak = 0.0
        self.peak_at = None

    def update(self, ratio, now):
        if self.last is not None and (now < self.last or now - self.last > 2):
            self.reset()
        dt = 0 if self.last is None else now - self.last
        self.last = now
        self.score *= math.exp(-math.log(2) * dt / 30)
        if ratio < .75:
            if self.closed_since is None:
                self.closed_since = now
            duration = now - self.closed_since
            self.score = max(self.score, min(1., max(0., duration - .4) / 2.6))
        else:
            self.closed_since = None
        if self.peak_at is None or now - self.peak_at >= 35 or self.score >= self.peak:
            self.peak = self.score
            self.peak_at = now
        return max(self.score, self.peak)
