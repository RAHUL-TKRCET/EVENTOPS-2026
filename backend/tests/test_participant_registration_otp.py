import os
import sys
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from app.main import app
from app.core.database import Base, get_db
from app.core.security import get_password_hash
from app.models.entities import Event, EventMember, Organization, ParticipantRegistrationChallenge, ParticipantTeamRegistration, ParticipantTeamRosterEntry, Team, User
import app.api.v1.auth as auth_module
import app.api.v1.teams as teams_module


@pytest.fixture
def registration_env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    sent = {"codes": [], "credentials": []}
    monkeypatch.setattr(auth_module, "send_participant_registration_otp",
                        lambda email, name, code, event_name, event_id, expires: sent["codes"].append(code))
    monkeypatch.setattr(teams_module, "send_participant_registration_otp",
                        lambda email, name, code, event_name, event_id, expires: sent["codes"].append(code))
    monkeypatch.setattr(auth_module, "send_participant_credentials",
                        lambda *args: sent["credentials"].append(args))
    monkeypatch.setattr(teams_module, "send_participant_credentials",
                        lambda *args: sent["credentials"].append(args))
    client = TestClient(app)
    yield client, Session, engine, sent
    app.dependency_overrides.clear()
    engine.dispose()


def seed_event(Session, event_id="evt-otp", status="PUBLISHED"):
    now = datetime.now(timezone.utc)
    db = Session()
    db.add(Organization(id="org-otp", name="OTP Test Org", type="Organization", country="India", city="Hyderabad"))
    db.add(Event(
        id=event_id, organization_id="org-otp", name="OTP Test Event", type="Hackathon",
        description="OTP test", location="Hyderabad", start_date=now + timedelta(days=1),
        end_date=now + timedelta(days=2), registration_deadline=now + timedelta(days=1),
        status=status, expected_participants=10, current_round=1, total_rounds=1,
    ))
    db.commit()
    db.close()


def start(client, email, event_id="evt-otp"):
    response = client.post("/api/v1/auth/public-event-registration", json={
        "eventId": event_id, "name": "Submitted Name", "email": email,
        "phone": "9999999999", "organizationOrSchool": "Test College",
    })
    assert response.status_code == 202, response.text
    assert "code" not in response.json()
    return response.json()


def verify(client, challenge, email, code, event_id="evt-otp"):
    return client.post("/api/v1/auth/public-event-registration/verify", json={
        "challengeId": challenge["challengeId"], "eventId": event_id, "email": email, "code": code,
    })


def test_new_participant_is_created_only_after_correct_otp(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    email = "new.participant@example.com"
    challenge = start(client, email)
    db = Session()
    try:
        assert db.query(User).filter(User.email == email).count() == 0
        record = db.query(ParticipantRegistrationChallenge).filter_by(id=challenge["challengeId"]).one()
        assert len(record.code_hash) == 64
        assert sent["codes"] and sent["codes"][0].isdigit() and len(sent["codes"][0]) == 6
    finally:
        db.close()
    wrong = "000000" if sent["codes"][0] != "000000" else "000001"
    assert verify(client, challenge, email, wrong).status_code == 400
    completed = verify(client, challenge, email, sent["codes"][0])
    assert completed.status_code == 200, completed.text
    assert completed.json()["emailStatus"] == "sent"
    assert verify(client, challenge, email, sent["codes"][0]).status_code == 400
    assert len(sent["credentials"]) == 1
    db = Session()
    try:
        user = db.query(User).filter(User.email == email).one()
        member = db.query(EventMember).filter_by(event_id="evt-otp", user_id=user.id).one()
        record = db.query(ParticipantRegistrationChallenge).filter_by(id=challenge["challengeId"]).one()
        assert user.role == "PARTICIPANT" and member.status == "ACTIVE"
        assert record.consumed_at is not None
    finally:
        db.close()


def test_existing_participant_is_linked_without_changing_account(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    email = "existing.participant@example.com"
    password_hash = get_password_hash("Keep-this-password-123!")
    db = Session()
    try:
        db.add(User(id="usr-existing-otp", name="Original Profile Name", email=email,
                    password_hash=password_hash, role="PARTICIPANT", organization_id=None))
        db.commit()
    finally:
        db.close()
    challenge = start(client, email)
    completed = verify(client, challenge, email, sent["codes"][-1])
    assert completed.status_code == 200, completed.text
    assert completed.json()["emailStatus"] == "existing"
    assert sent["credentials"] == []
    db = Session()
    try:
        user = db.query(User).filter(User.email == email).one()
        member = db.query(EventMember).filter_by(event_id="evt-otp", user_id=user.id).one()
        assert user.id == "usr-existing-otp" and user.name == "Original Profile Name"
        assert user.password_hash == password_hash and user.role == "PARTICIPANT"
        assert member.email == email
    finally:
        db.close()


def test_code_is_single_use_and_attempt_limited(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    email = "attempt.limit@example.com"
    challenge = start(client, email)
    wrong = "999999" if sent["codes"][-1] != "999999" else "999998"
    for attempt in range(5):
        response = verify(client, challenge, email, wrong)
        assert response.status_code == (429 if attempt == 4 else 400)
    assert verify(client, challenge, email, sent["codes"][-1]).status_code == 400


def test_expired_code_cannot_be_used(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    email = "expired.code@example.com"
    challenge = start(client, email)
    db = Session()
    try:
        row = db.query(ParticipantRegistrationChallenge).filter_by(id=challenge["challengeId"]).one()
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    finally:
        db.close()
    assert verify(client, challenge, email, sent["codes"][-1]).status_code == 400


def test_resend_is_throttled(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    email = "resend@example.com"
    start(client, email)
    second = client.post("/api/v1/auth/public-event-registration", json={
        "eventId": "evt-otp", "name": "Submitted Name", "email": email,
    })
    assert second.status_code == 429 and len(sent["codes"]) == 1


def test_privileged_account_is_never_downgraded_or_linked(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    email = "admin.account@example.com"
    password_hash = get_password_hash("Admin-password-123!")
    db = Session()
    try:
        db.add(User(id="usr-admin-otp", name="Admin", email=email, password_hash=password_hash,
                    role="ORGANIZATION_ADMIN", organization_id=None))
        db.commit()
    finally:
        db.close()
    challenge = start(client, email)
    response = verify(client, challenge, email, sent["codes"][-1])
    assert response.status_code == 409
    db = Session()
    try:
        user = db.query(User).filter(User.email == email).one()
        assert user.role == "ORGANIZATION_ADMIN" and user.password_hash == password_hash
        assert db.query(EventMember).filter_by(event_id="evt-otp", email=email).count() == 0
    finally:
        db.close()


def test_credential_email_failure_rolls_back_new_identity_and_keeps_code_retryable(registration_env, monkeypatch):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    email = "credential.failure@example.com"
    challenge = start(client, email)

    def fail_credentials(*_args, **_kwargs):
        from app.core.email import EmailDeliveryError
        raise EmailDeliveryError("credential delivery unavailable")

    monkeypatch.setattr(auth_module, "send_participant_credentials", fail_credentials)
    response = verify(client, challenge, email, sent["codes"][-1])
    assert response.status_code == 503

    db = Session()
    try:
        assert db.query(User).filter(User.email == email).count() == 0
        assert db.query(EventMember).filter_by(event_id="evt-otp", email=email).count() == 0
        record = db.query(ParticipantRegistrationChallenge).filter_by(id=challenge["challengeId"]).one()
        assert record.consumed_at is None
    finally:
        db.close()


def test_otp_email_uses_readable_line_breaks(monkeypatch):
    import app.core.email as email_module
    from app.core.config import settings

    captured = {}

    class FakeSMTP:
        def __init__(self, *_args, **_kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def ehlo(self):
            pass
        def starttls(self, **_kwargs):
            pass
        def login(self, *_args):
            pass
        def send_message(self, message):
            captured["body"] = message.get_content()
            return {}

    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "smtp")
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(settings, "SMTP_FROM_EMAIL", "noreply@example.test")
    monkeypatch.setattr(settings, "SMTP_USERNAME", "test-user")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "test-password")
    monkeypatch.setattr(settings, "SMTP_USE_TLS", False)
    monkeypatch.setattr(email_module.smtplib, "SMTP", FakeSMTP)

    email_module.send_participant_registration_otp(
        "participant@example.test", "Test Participant", "012345",
        "Test Event", "evt-email-body", 10,
    )
    assert "012345" in captured["body"]
    assert "012345\n\n" in captured["body"]
    assert "\\n" not in captured["body"]


def test_verified_captain_submits_pending_roster_without_creating_member_accounts(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    email = "captain.team@example.com"
    db = Session()
    try:
        event = db.query(Event).filter_by(id="evt-otp").one()
        event.registration_mode = "TEAM"
        event.min_team_size = 2
        event.max_team_size = 3
        db.commit()
    finally:
        db.close()

    challenge = start(client, email)
    verified = verify(client, challenge, email, sent["codes"][-1])
    assert verified.status_code == 200, verified.text
    assert len(sent["credentials"]) == 1
    temporary_password = sent["credentials"][0][3]

    login = client.post("/api/v1/auth/login", json={
        "email": email, "password": temporary_password, "role": "PARTICIPANT",
    })
    assert login.status_code == 200, login.text
    token = login.json()["accessToken"]

    submitted = client.post("/api/v1/teams/registration", headers={
        "Authorization": f"Bearer {token}",
    }, json={
        "eventId": "evt-otp",
        "name": "Verified Captain Team",
        "members": [
            {"name": "Pending Member One", "email": "member.one@example.com"},
            {"name": "Pending Member Two", "email": "member.two@example.com"},
        ],
    })
    assert submitted.status_code == 201, submitted.text
    body = submitted.json()
    assert body["status"] == "PENDING"
    assert len(body["roster"]) == 3
    assert sum(row["status"] == "VERIFIED" for row in body["roster"]) == 1
    assert sum(row["status"] == "PENDING" for row in body["roster"]) == 2

    db = Session()
    try:
        captain = db.query(User).filter(User.email == email).one()
        assert captain.email_verified_at is not None
        team = db.query(ParticipantTeamRegistration).filter_by(id=body["id"]).one()
        assert team.captain_user_id == captain.id
        pending = db.query(ParticipantTeamRosterEntry).filter_by(
            team_registration_id=team.id, status="PENDING"
        ).all()
        assert len(pending) == 2
        assert db.query(User).filter(User.email.in_([
            "member.one@example.com", "member.two@example.com"
        ])).count() == 0
        assert db.query(EventMember).filter(EventMember.email.in_([
            "member.one@example.com", "member.two@example.com"
        ])).count() == 0
        assert db.query(Team).filter(Team.event_id == "evt-otp").count() == 0
    finally:
        db.close()


def test_team_roster_rejects_unverified_captain(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    db = Session()
    try:
        event = db.query(Event).filter_by(id="evt-otp").one()
        event.registration_mode = "TEAM"
        event.min_team_size = 1
        event.max_team_size = 3
        user = User(
            id="usr-unverified-captain", name="Unverified Captain",
            email="unverified.captain@example.com",
            password_hash=get_password_hash("Keep-this-password-123!"),
            role="PARTICIPANT", organization_id=None,
        )
        db.add(user)
        db.flush()
        db.add(EventMember(
            id="mem-unverified-captain", event_id="evt-otp", user_id=user.id,
            name=user.name, email=user.email, role="PARTICIPANT", status="ACTIVE",
        ))
        db.commit()
    finally:
        db.close()

    login = client.post("/api/v1/auth/login", json={
        "email": "unverified.captain@example.com",
        "password": "Keep-this-password-123!", "role": "PARTICIPANT",
    })
    assert login.status_code == 200
    response = client.post("/api/v1/teams/registration", headers={
        "Authorization": f"Bearer {login.json()['accessToken']}",
    }, json={"eventId": "evt-otp", "name": "Blocked Team", "members": []})
    assert response.status_code == 403
    db = Session()
    try:
        assert db.query(ParticipantTeamRegistration).count() == 0
    finally:
        db.close()



def test_pending_team_member_claims_with_own_otp_and_gets_event_enrollment(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    captain_email = "claim.captain@example.com"
    db = Session()
    try:
        event = db.query(Event).filter_by(id="evt-otp").one()
        event.registration_mode = "TEAM"
        event.min_team_size = 2
        event.max_team_size = 3
        db.commit()
    finally:
        db.close()

    captain_challenge = start(client, captain_email)
    captain_verified = verify(client, captain_challenge, captain_email, sent["codes"][-1])
    assert captain_verified.status_code == 200, captain_verified.text
    captain_password = sent["credentials"][-1][3]
    captain_login = client.post("/api/v1/auth/login", json={
        "email": captain_email, "password": captain_password, "role": "PARTICIPANT",
    })
    assert captain_login.status_code == 200
    captain_token = captain_login.json()["accessToken"]
    created = client.post("/api/v1/teams/registration", headers={
        "Authorization": f"Bearer {captain_token}",
    }, json={
        "eventId": "evt-otp",
        "name": "Claim Flow Team",
        "members": [{"name": "Claiming Member", "email": "claim.member@example.com"}],
    })
    assert created.status_code == 201, created.text
    pending = next(row for row in created.json()["roster"] if row["email"] == "claim.member@example.com")
    assert pending["status"] == "PENDING"

    started = client.post("/api/v1/teams/registration/claim", json={
        "rosterEntryId": pending["id"],
        "email": "claim.member@example.com",
    })
    assert started.status_code == 202, started.text
    claim_challenge = started.json()["challengeId"]
    member_code = sent["codes"][-1]
    verified = client.post("/api/v1/teams/registration/claim/verify", json={
        "challengeId": claim_challenge,
        "rosterEntryId": pending["id"],
        "email": "claim.member@example.com",
        "code": member_code,
    })
    assert verified.status_code == 200, verified.text
    assert verified.json()["status"] == "VERIFIED"
    assert verified.json()["emailStatus"] == "sent"

    db = Session()
    try:
        member_user = db.query(User).filter(User.email == "claim.member@example.com").one()
        enrollment = db.query(EventMember).filter_by(
            event_id="evt-otp", user_id=member_user.id, role="PARTICIPANT"
        ).one()
        team = db.query(ParticipantTeamRegistration).filter_by(id=created.json()["id"]).one()
        entry = db.query(ParticipantTeamRosterEntry).filter_by(id=pending["id"]).one()
        assert member_user.email_verified_at is not None
        assert enrollment.status == "ACTIVE"
        assert entry.user_id == member_user.id and entry.status == "VERIFIED"
        assert entry.claimed_at is not None
        assert team.status == "ACTIVE"
    finally:
        db.close()


def test_roster_claim_code_cannot_be_used_for_another_roster_entry(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    captain_email = "claim.scope.captain@example.com"
    db = Session()
    try:
        event = db.query(Event).filter_by(id="evt-otp").one()
        event.registration_mode = "TEAM"
        event.min_team_size = 3
        event.max_team_size = 3
        db.commit()
    finally:
        db.close()
    challenge = start(client, captain_email)
    assert verify(client, challenge, captain_email, sent["codes"][-1]).status_code == 200
    captain_password = sent["credentials"][-1][3]
    login = client.post("/api/v1/auth/login", json={
        "email": captain_email, "password": captain_password, "role": "PARTICIPANT",
    })
    token = login.json()["accessToken"]
    created = client.post("/api/v1/teams/registration", headers={
        "Authorization": f"Bearer {token}",
    }, json={
        "eventId": "evt-otp", "name": "Two Member Team",
        "members": [
            {"name": "Member A", "email": "member.a@example.com"},
            {"name": "Member B", "email": "member.b@example.com"},
        ],
    })
    assert created.status_code == 201, created.text
    entries = {row["email"]: row["id"] for row in created.json()["roster"]}
    started = client.post("/api/v1/teams/registration/claim", json={
        "rosterEntryId": entries["member.a@example.com"], "email": "member.a@example.com",
    })
    code = sent["codes"][-1]
    wrong_entry = client.post("/api/v1/teams/registration/claim/verify", json={
        "challengeId": started.json()["challengeId"],
        "rosterEntryId": entries["member.b@example.com"],
        "email": "member.a@example.com",
        "code": code,
    })
    assert wrong_entry.status_code == 400
    db = Session()
    try:
        assert db.query(User).filter(User.email == "member.a@example.com").count() == 0
        assert db.query(EventMember).filter(EventMember.email == "member.a@example.com").count() == 0
    finally:
        db.close()

def test_participant_team_progress_is_scoped_and_hides_other_member_emails(registration_env):
    client, Session, engine, sent = registration_env
    seed_event(Session)
    db = Session()
    try:
        event = db.query(Event).filter_by(id="evt-otp").one()
        event.registration_mode = "TEAM"
        event.min_team_size = 2
        event.max_team_size = 3
        db.commit()
    finally:
        db.close()

    challenge = start(client, "progress.captain@example.com")
    assert verify(client, challenge, "progress.captain@example.com", sent["codes"][-1]).status_code == 200
    password = sent["credentials"][-1][3]
    login = client.post("/api/v1/auth/login", json={
        "email": "progress.captain@example.com", "password": password, "role": "PARTICIPANT",
    })
    assert login.status_code == 200, login.text
    token = login.json()["accessToken"]

    created = client.post("/api/v1/teams/registration", headers={
        "Authorization": f"Bearer {token}",
    }, json={
        "eventId": "evt-otp",
        "name": "Progress Visibility Team",
        "members": [{"name": "Pending Teammate", "email": "private.member@example.com"}],
    })
    assert created.status_code == 201, created.text

    response = client.get("/api/v1/teams/registration/me", headers={
        "Authorization": f"Bearer {token}",
    })
    assert response.status_code == 200, response.text
    teams = response.json()
    assert len(teams) == 1
    team = teams[0]
    assert team["id"] == created.json()["id"]
    assert team["isCaptain"] is True
    assert team["totalMembers"] == 2
    assert team["verifiedMembers"] == 1
    assert team["pendingMembers"] == 1
    assert [row["status"] for row in team["roster"]] == ["VERIFIED", "PENDING"]
    assert all("email" not in row for row in team["roster"])

    forbidden = client.get("/api/v1/teams/registration/event/evt-otp", headers={
        "Authorization": f"Bearer {token}",
    })
    assert forbidden.status_code == 403

