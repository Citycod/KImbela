"""Preview birthday scheduling never starts production jobs or external delivery."""

from datetime import date, datetime
from threading import Event
from unittest.mock import Mock
import uuid

import pytest
import pytz

from models import BirthdayNotification, Notification, User


def _birthday_person(db):
    person = User(
        first_name="Preview", last_name="Birthday",
        email=f"preview-birthday-{uuid.uuid4().hex}@example.test",
        phone_number=f"+2348{uuid.uuid4().int % 10**9:09d}",
        dob=date(1990, 1, 2), gender="Female", city="Lagos",
        state="Lagos", country="Nigeria", marital_status="Single",
        is_active=True,
    )
    person.set_password("StrongPassw0rd!")
    db.session.add(person)
    db.session.commit()
    return person


def test_preview_initializer_requires_explicit_environment_flag(app, monkeypatch):
    import scheduler as scheduler_module

    monkeypatch.delenv("KIMBELA_PREVIEW", raising=False)
    monkeypatch.setattr(scheduler_module, "preview_notification_scheduler", None)
    constructor = Mock(side_effect=AssertionError("scheduler must not start"))
    monkeypatch.setattr(scheduler_module, "BackgroundScheduler", constructor)

    with pytest.raises(RuntimeError, match="KIMBELA_PREVIEW=1"):
        scheduler_module.init_preview_notification_scheduler(app)
    constructor.assert_not_called()


def test_preview_registers_only_one_hourly_job_and_prevents_duplicate_startup(
    app, monkeypatch
):
    import scheduler as scheduler_module

    monkeypatch.setenv("KIMBELA_PREVIEW", "1")
    monkeypatch.setattr(scheduler_module, "scheduler", None)
    monkeypatch.setattr(scheduler_module, "preview_notification_scheduler", None)
    instance = scheduler_module.init_preview_notification_scheduler(app)
    try:
        jobs = instance.get_jobs()
        assert [job.id for job in jobs] == ["preview_birthday_in_app_notifications"]
        assert "minute='10'" in str(jobs[0].trigger)
        assert jobs[0].max_instances == 1
        assert jobs[0].coalesce is True
        assert scheduler_module.init_preview_notification_scheduler(app) is instance
        assert len(instance.get_jobs()) == 1
    finally:
        instance.shutdown(wait=True)
        scheduler_module.preview_notification_scheduler = None


def test_preview_job_runs_in_app_context_with_push_explicitly_disabled(
    app, monkeypatch
):
    import scheduler as scheduler_module
    from flask import current_app

    monkeypatch.setenv("KIMBELA_PREVIEW", "1")
    monkeypatch.setattr(scheduler_module, "scheduler", None)
    monkeypatch.setattr(scheduler_module, "preview_notification_scheduler", None)
    calls = []

    def capture(*, send_push):
        calls.append((current_app._get_current_object(), send_push))

    monkeypatch.setattr(scheduler_module, "check_and_create_birthday_notifications", capture)
    instance = scheduler_module.init_preview_notification_scheduler(app)
    try:
        instance.get_job("preview_birthday_in_app_notifications").func()
        assert calls == [(app, False)]
    finally:
        instance.shutdown(wait=True)
        scheduler_module.preview_notification_scheduler = None


def test_preview_initializer_refuses_active_production_scheduler(app, monkeypatch):
    import scheduler as scheduler_module

    monkeypatch.setenv("KIMBELA_PREVIEW", "1")
    monkeypatch.setattr(scheduler_module, "scheduler", Mock(running=True))
    monkeypatch.setattr(scheduler_module, "preview_notification_scheduler", None)
    with pytest.raises(RuntimeError, match="production scheduler process"):
        scheduler_module.init_preview_notification_scheduler(app)


def test_preview_process_uses_existing_clean_shutdown(app, monkeypatch):
    import scheduler as scheduler_module

    monkeypatch.setenv("KIMBELA_PREVIEW", "1")
    monkeypatch.setattr(scheduler_module, "scheduler", None)
    monkeypatch.setattr(scheduler_module, "preview_notification_scheduler", None)
    stop = Event()
    stop.set()
    scheduler_module.run_scheduler_process(
        app, stop_event=stop,
        scheduler_initializer=scheduler_module.init_preview_notification_scheduler,
    )
    assert scheduler_module.preview_notification_scheduler.running is False
    scheduler_module.preview_notification_scheduler = None


def test_preview_birthday_records_are_idempotent_without_email_or_push(
    db, user, monkeypatch
):
    import scheduler as scheduler_module

    person = _birthday_person(db)
    user.timezone = "UTC"
    user.dob = date(1980, 1, 2)
    db.session.commit()
    no_push = Mock(side_effect=AssertionError("push must not run"))
    no_email = Mock(side_effect=AssertionError("email must not run"))
    monkeypatch.setattr(scheduler_module, "send_birthday_reminder_push", no_push)
    monkeypatch.setattr("utils.push_service.send_push_notification", no_push)
    monkeypatch.setattr("email_service.EmailService.send_birthday_email", no_email)

    due = datetime(2030, 1, 2, 10, tzinfo=pytz.UTC)
    scheduler_module.check_and_create_birthday_notifications(due, send_push=False)
    scheduler_module.check_and_create_birthday_notifications(due, send_push=False)

    notification = Notification.query.filter_by(
        user_id=user.id, entity_type="birthday:2030-01-02"
    ).one()
    assert notification.type == "birthday_greeting"
    assert "Happy birthday" in notification.message
    assert person.first_name in notification.message
    assert notification.is_read is False
    assert BirthdayNotification.query.filter_by(
        user_id=user.id, birthday_date=date(2030, 1, 2)
    ).count() == 2
    assert all(row.notification_id == notification.id for row in
               BirthdayNotification.query.filter_by(
                   user_id=user.id, birthday_date=date(2030, 1, 2)
               ).all())
    no_push.assert_not_called()
    no_email.assert_not_called()
