import os
import sys
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from app.api.v1 import events as events_api
from app.schemas.entities import EventUpdate


def _event():
    return SimpleNamespace(
        id="evt-date-update-test",
        name="Date Update Test",
        type="Hackathon",
        description="Regression test event",
        location="Test venue",
        start_date=datetime(2031, 5, 10, 3, 30, tzinfo=timezone.utc),
        end_date=datetime(2031, 5, 12, 12, 30, tzinfo=timezone.utc),
        registration_deadline=datetime(2031, 5, 9, 18, 29, tzinfo=timezone.utc),
        expected_participants=100,
        current_round=1,
        total_rounds=2,
        registration_mode="INDIVIDUAL",
        min_team_size=1,
        max_team_size=5,
        status="DRAFT",
    )


def _call_update(monkeypatch, event, payload):
    db = Mock()
    db.query.return_value.filter.return_value.first.return_value = event
    monkeypatch.setattr(events_api, "require_event_scope", lambda *_args: None)
    monkeypatch.setattr(events_api, "map_event_to_response", lambda saved_event, _db: saved_event)

    result = events_api.update_event(
        event_id=event.id,
        payload=payload,
        db=db,
        current_user=object(),
    )
    return result, db


def test_event_update_accepts_and_normalizes_timezone_aware_dates(monkeypatch):
    event = _event()
    result, db = _call_update(
        monkeypatch,
        event,
        EventUpdate(
            startDate="2031-05-11T09:00:00+05:30",
            endDate="2031-05-13T18:00:00+05:30",
            registrationDeadline="2031-05-10T23:59:00+05:30",
        ),
    )

    assert result is event
    assert event.start_date == datetime(2031, 5, 11, 3, 30, tzinfo=timezone.utc)
    assert event.end_date == datetime(2031, 5, 13, 12, 30, tzinfo=timezone.utc)
    assert event.registration_deadline == datetime(2031, 5, 10, 18, 29, tzinfo=timezone.utc)
    db.commit.assert_called_once()


def test_event_update_rejects_end_date_before_start(monkeypatch):
    event = _event()
    with pytest.raises(HTTPException) as error:
        _call_update(
            monkeypatch,
            event,
            EventUpdate(endDate="2031-05-09T10:00:00Z"),
        )

    assert error.value.status_code == 422
    assert "end date" in error.value.detail.lower()
    assert event.end_date == datetime(2031, 5, 12, 12, 30, tzinfo=timezone.utc)


def test_event_update_rejects_registration_deadline_after_start(monkeypatch):
    event = _event()
    with pytest.raises(HTTPException) as error:
        _call_update(
            monkeypatch,
            event,
            EventUpdate(registrationDeadline="2031-05-10T03:31:00Z"),
        )

    assert error.value.status_code == 422
    assert "registration deadline" in error.value.detail.lower()


def test_event_update_rejects_invalid_date_timestamps():
    with pytest.raises(ValidationError):
        EventUpdate(startDate="not-a-date")


def test_event_status_still_requires_lifecycle_endpoint(monkeypatch):
    event = _event()
    with pytest.raises(HTTPException) as error:
        _call_update(monkeypatch, event, EventUpdate(status="PUBLISHED"))

    assert error.value.status_code == 400
