# Beta feedback (Dec 2026): "the camera is not working". The agent answered
# set_camera before the camera had its first frame, so it reported camera_on=false;
# the app took that as a rejected command and dropped the whole sensor connection,
# then reconnected and tried again, forever.
import threading
import time

from agent import server
from agent.server import Sensors


class SlowCamera:
    """Like FatigueService: the first frame comes `delay` seconds after start()."""
    def __init__(self, delay=0.3, error=None):
        self.delay, self.fail_with = delay, error
        self.error, self._ready, self.running = None, threading.Event(), False

    def start(self):
        self.running = True
        def work():
            time.sleep(self.delay)
            self.error = self.fail_with
            self._ready.set()
        threading.Thread(target=work, daemon=True).start()

    def wait_ready(self, timeout):
        self._ready.wait(timeout)
        return self.error is None

    def is_ok(self):
        return self.running and self.error is None

    def stop(self):
        self.running = False
        return True


def test_camera_on_while_still_starting():
    s = Sensors()
    s.camera = SlowCamera(delay=0.3)
    s.set_camera(True)
    assert s.camera_active() and s.camera_error is None


def test_camera_failure_is_reported_not_raised():
    s = Sensors()
    s.camera = SlowCamera(delay=0.05, error="no camera could be opened")
    s.set_camera(True)                       # must not raise
    assert not s.camera_active()
    assert s.camera_error == "no camera could be opened"


def test_camera_start_exception_is_reported(monkeypatch):
    class Broken(SlowCamera):
        def start(self):
            raise RuntimeError("Previous camera worker is still stopping")
    s = Sensors()
    s.camera = Broken()
    s.set_camera(True)                       # must not raise (it used to close the socket)
    assert "still stopping" in s.camera_error
    assert not s.camera_active()


def test_reply_comes_before_the_app_gives_up():
    # real_agent.dart waits 30 s for the set_camera reply. Loading OpenCV and
    # MediaPipe the first time can take ~10 s on top of the wait for a picture.
    assert server.CAMERA_WAIT + 12 < 30


def test_slow_first_load_still_turns_the_camera_on(monkeypatch):
    def slow_load():
        time.sleep(0.5)                      # stands in for importing OpenCV + MediaPipe
        return lambda: SlowCamera(delay=0.2)
    monkeypatch.setattr(server, "_load_camera", slow_load)
    s = Sensors()
    s.set_camera(True)
    assert s.camera_active() and s.camera_error is None
