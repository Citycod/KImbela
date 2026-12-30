"""The preview entry point cannot accidentally launch production scheduler jobs."""

from types import SimpleNamespace
from unittest.mock import Mock
import signal

import pytest


@pytest.mark.parametrize("flag", [None, "", "0", "true", "yes"])
def test_entrypoint_fails_closed_without_exact_preview_flag(monkeypatch, flag):
    import preview_notification_scheduler as entrypoint
    import scheduler

    if flag is None:
        monkeypatch.delenv("KIMBELA_PREVIEW", raising=False)
    else:
        monkeypatch.setenv("KIMBELA_PREVIEW", flag)
    runner = Mock(side_effect=AssertionError("scheduler must not run"))
    monkeypatch.setattr(scheduler, "run_scheduler_process", runner)

    with pytest.raises(SystemExit, match="KIMBELA_PREVIEW=1"):
        entrypoint.main()
    runner.assert_not_called()


def test_entrypoint_selects_only_preview_initializer(app, monkeypatch):
    import app_config
    import preview_notification_scheduler as entrypoint
    import scheduler

    monkeypatch.setenv("KIMBELA_PREVIEW", "1")
    monkeypatch.setattr(app_config, "app", app)
    preview_initializer = Mock()
    production_initializer = Mock(side_effect=AssertionError("production initializer called"))
    runner = Mock()
    monkeypatch.setattr(scheduler, "init_preview_notification_scheduler", preview_initializer)
    monkeypatch.setattr(scheduler, "init_scheduler", production_initializer)
    monkeypatch.setattr(scheduler, "run_scheduler_process", runner)

    assert entrypoint.main() == 0
    runner.assert_called_once_with(app, scheduler_initializer=preview_initializer)
    production_initializer.assert_not_called()


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_entrypoint_uses_existing_signal_shutdown(app, monkeypatch, signum):
    import app_config
    import preview_notification_scheduler as entrypoint
    import scheduler

    monkeypatch.setenv("KIMBELA_PREVIEW", "1")
    monkeypatch.setattr(app_config, "app", app)
    instance = SimpleNamespace(running=True, shutdown=Mock())
    preview_initializer = Mock(return_value=instance)
    production_initializer = Mock(side_effect=AssertionError("production initializer called"))
    actual_runner = scheduler.run_scheduler_process
    monkeypatch.setattr(scheduler, "init_preview_notification_scheduler", preview_initializer)
    monkeypatch.setattr(scheduler, "init_scheduler", production_initializer)

    class SignalStopEvent:
        def __init__(self):
            self.triggered = False

        def set(self):
            self.triggered = True

        def wait(self):
            signal.getsignal(signum)(signum, None)
            assert self.triggered

    stop_event = SignalStopEvent()

    def run_preview(app_arg, *, scheduler_initializer):
        return actual_runner(
            app_arg, stop_event=stop_event,
            scheduler_initializer=scheduler_initializer,
        )

    monkeypatch.setattr(scheduler, "run_scheduler_process", run_preview)
    assert entrypoint.main() == 0
    preview_initializer.assert_called_once_with(app)
    production_initializer.assert_not_called()
    instance.shutdown.assert_called_once_with(wait=True)
