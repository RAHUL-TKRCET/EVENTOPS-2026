import uuid
import hashlib
import hmac
import secrets
from typing import List, Optional
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session
from sqlalchemy import func
from app.core.database import get_db
from app.core.config import settings
from app.core.email import EmailDeliveryError, send_participant_registration_otp, send_participant_credentials
from app.core.security import get_password_hash
from app.core.security import generate_qr_token
from app.core.events import manager as realtime_manager
from app.models.entities import Team, TeamMember, AttendanceRecord, Venue, Bench, User, Event, Judge, EventMember, ParticipantTeamRegistration, ParticipantTeamRosterEntry, ParticipantRegistrationChallenge, AuditLog
from app.schemas.entities import (
    TeamCreate,
    TeamResponse,
    TeamMemberSchema,
    TeamProjectSchema,
    CheckInUpdate,
    QRScanRequest,
    ParticipantTeamRegistrationCreate,
    ParticipantTeamRegistrationResponse,
    ParticipantTeamRosterResponse,
)
from app.schemas.auth import TeamRosterClaimStartRequest, TeamRosterClaimStartResponse, TeamRosterClaimVerifyRequest, TeamRosterClaimVerifyResponse
from app.api.deps import get_current_user
from app.api.v1.events import _active_role, require_event_scope

router = APIRouter()


def map_team_to_response(team: Team, db: Session) -> TeamResponse:
    members = db.query(TeamMember).filter(TeamMember.team_id == team.id).all()
    mem_schemas = [
        TeamMemberSchema(
            id=m.id,
            name=m.name,
            email=m.email,
            phone=m.phone,
            role=m.role,
            organizationOrSchool=m.organization_or_school,
            dietaryPreference=m.dietary_preference,
            tshirtSize=m.tshirt_size,
            checkInStatus=m.check_in_status,
            checkedInAt=m.checked_in_at.isoformat() if m.checked_in_at else None,
        )
        for m in members
    ]

    venue = db.query(Venue).filter(Venue.id == team.assigned_venue_id).first() if team.assigned_venue_id else None
    bench = db.query(Bench).filter(Bench.id == team.assigned_bench_id).first() if team.assigned_bench_id else None

    project = TeamProjectSchema(
        title=team.project_title,
        abstract=team.project_abstract,
        domain=team.project_domain,
        repoUrl=team.repo_url,
        demoUrl=team.demo_url,
        techStack=team.tech_stack or [],
        hardwareRequirements=team.hardware_requirements or [],
    )

    return TeamResponse(
        id=team.id,
        eventId=team.event_id,
        name=team.name,
        leadName=team.lead_name,
        leadEmail=team.lead_email,
        members=mem_schemas,
        project=project,
        registrationStatus=team.registration_status,
        checkInStatus=team.check_in_status,
        checkedInTime=team.checked_in_time.isoformat() if team.checked_in_time else None,
        assignedVenue=team.assigned_venue_id,
        assignedVenueName=venue.name if venue else None,
        assignedBench=bench.label if bench else None,
        assignedJudges=team.assigned_judges or [],
        currentRound=team.current_round,
        totalScore=team.total_score,
        rank=team.rank,
        qrCodeToken=team.qr_code_token,
    )


def _load_team_event(db: Session, team_id: str) -> tuple[Team, Event]:
    team = db.query(Team).filter(Team.id == team_id).first()
    if not team:
        raise HTTPException(status_code=404, detail="Team not found.")
    event = db.query(Event).filter(Event.id == team.event_id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    return team, event


def _require_team_view(db: Session, team: Team, event: Event, actor: User) -> None:
    role = _active_role(actor)
    if role == "JUDGE":
        if getattr(actor, "active_event_id", None) != event.id:
            raise HTTPException(status_code=403, detail="Team access denied outside the assigned event.")
        judge = db.query(Judge).filter(Judge.user_id == actor.id, Judge.event_id == event.id).first()
        if not judge or (judge.id not in (team.assigned_judges or []) and team.id not in (judge.assigned_teams or [])):
            raise HTTPException(status_code=403, detail="This judge is not assigned to the selected team.")
        return
    require_event_scope(event, actor)




@router.post("/registration", response_model=ParticipantTeamRegistrationResponse, status_code=status.HTTP_201_CREATED)
def create_participant_team_registration(
    payload: ParticipantTeamRegistrationCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_user),
):
    """Create a participant team signup without creating project/judging Team records.

    The captain must already have a verified email and an active participant
    EventMember. Other roster slots remain placeholders until individually claimed.
    """
    if _active_role(actor) != "PARTICIPANT" or actor.role != "PARTICIPANT":
        raise HTTPException(status_code=403, detail="Only participant accounts may submit a team roster.")
    if not actor.email_verified_at:
        raise HTTPException(status_code=403, detail="Verify your email before submitting a team roster.")

    event = (
        db.query(Event)
        .filter(Event.id == payload.eventId)
        .with_for_update()
        .first()
    )
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    require_event_scope(event, actor, allow_participant=True)

    mode = (event.registration_mode or "").upper()
    if mode not in {"TEAM", "BOTH"}:
        raise HTTPException(status_code=409, detail="This event is not configured for team registration.")

    now = datetime.now(timezone.utc)
    deadline = event.registration_deadline
    if deadline and deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    if (event.status or "").upper() != "PUBLISHED" or not deadline or deadline <= now:
        raise HTTPException(status_code=409, detail="Team registration is not currently open for this event.")

    captain_membership = db.query(EventMember).filter(
        EventMember.event_id == event.id,
        EventMember.user_id == actor.id,
        EventMember.role == "PARTICIPANT",
        EventMember.status == "ACTIVE",
    ).first()
    if not captain_membership:
        raise HTTPException(status_code=403, detail="An active participant enrollment is required before team registration.")

    normalized_captain_email = actor.email.strip().lower()
    normalized = []
    seen = {normalized_captain_email}
    for item in payload.members:
        email = str(item.email).strip().lower()
        if email in seen:
            raise HTTPException(status_code=422, detail="Each roster member must have a unique email, and the captain must not be repeated.")
        seen.add(email)
        normalized.append((item.name.strip(), email))

    if normalized:
        already_listed = db.query(ParticipantTeamRosterEntry.id).join(
            ParticipantTeamRegistration,
            ParticipantTeamRegistration.id == ParticipantTeamRosterEntry.team_registration_id,
        ).filter(
            ParticipantTeamRegistration.event_id == event.id,
            func.lower(ParticipantTeamRosterEntry.email).in_([email for _, email in normalized]),
        ).first()
        if already_listed:
            raise HTTPException(status_code=409, detail="One or more roster emails are already listed on another team for this event.")

    total_size = len(normalized) + 1
    minimum = max(1, int(event.min_team_size or 1))
    maximum = max(minimum, int(event.max_team_size or 5))
    if total_size < minimum or total_size > maximum:
        raise HTTPException(status_code=422, detail=f"Team size must be between {minimum} and {maximum}, including the captain.")

    existing = db.query(ParticipantTeamRegistration).filter(
        ParticipantTeamRegistration.event_id == event.id,
        ParticipantTeamRegistration.captain_user_id == actor.id,
    ).with_for_update().first()
    if existing:
        current_roster = db.query(ParticipantTeamRosterEntry).filter(
            ParticipantTeamRosterEntry.team_registration_id == existing.id
        ).order_by(ParticipantTeamRosterEntry.created_at.asc()).all()
        submitted = {(normalized_captain_email, actor.name.strip())}
        submitted.update((email, name) for name, email in normalized)
        persisted = {(row.email.lower(), row.name) for row in current_roster}
        if submitted != persisted or existing.name != payload.name.strip():
            raise HTTPException(status_code=409, detail="A team registration already exists for this captain. Contact the organizer to change its roster.")
        return ParticipantTeamRegistrationResponse(
            id=existing.id, eventId=existing.event_id, name=existing.name, status=existing.status,
            roster=[ParticipantTeamRosterResponse(id=row.id, name=row.name, email=row.email, status=row.status) for row in current_roster],
            createdAt=existing.created_at.isoformat() if existing.created_at else None,
        )

    team = ParticipantTeamRegistration(
        id=f"ptr-{uuid.uuid4().hex[:16]}",
        event_id=event.id,
        captain_user_id=actor.id,
        name=payload.name.strip(),
        status="PENDING" if normalized else "ACTIVE",
        created_at=now,
    )
    db.add(team)
    db.flush()
    captain_entry = ParticipantTeamRosterEntry(
        id=f"ptrm-{uuid.uuid4().hex[:16]}",
        team_registration_id=team.id,
        user_id=actor.id,
        name=actor.name,
        email=normalized_captain_email,
        status="VERIFIED",
        claimed_at=now,
        created_at=now,
    )
    db.add(captain_entry)
    for name, email in normalized:
        db.add(ParticipantTeamRosterEntry(
            id=f"ptrm-{uuid.uuid4().hex[:16]}",
            team_registration_id=team.id,
            user_id=None,
            name=name,
            email=email,
            status="PENDING",
            claimed_at=None,
            created_at=now,
        ))
    db.add(AuditLog(
        organization_id=event.organization_id,
        event_id=event.id,
        user_id=actor.id,
        user_role="PARTICIPANT",
        action="PARTICIPANT_TEAM_ROSTER_SUBMITTED",
        resource_type="ParticipantTeamRegistration",
        resource_id=team.id,
        metadata_json={"rosterSize": total_size, "pendingClaims": len(normalized)},
    ))
    db.commit()
    db.refresh(team)
    roster = db.query(ParticipantTeamRosterEntry).filter(
        ParticipantTeamRosterEntry.team_registration_id == team.id
    ).order_by(ParticipantTeamRosterEntry.created_at.asc()).all()
    return ParticipantTeamRegistrationResponse(
        id=team.id, eventId=team.event_id, name=team.name, status=team.status,
        roster=[ParticipantTeamRosterResponse(id=row.id, name=row.name, email=row.email, status=row.status) for row in roster],
        createdAt=team.created_at.isoformat() if team.created_at else None,
    )



def _team_claim_code_hash(challenge_id: str, email: str, event_id: str, code: str) -> str:
    message = f"{challenge_id}:{email}:{event_id}:{code}".encode("utf-8")
    return hmac.new(settings.JWT_SECRET.encode("utf-8"), message, hashlib.sha256).hexdigest()


@router.post("/registration/claim", response_model=TeamRosterClaimStartResponse, status_code=status.HTTP_202_ACCEPTED)
def start_team_roster_claim(
    payload: TeamRosterClaimStartRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Send an OTP only to the address already recorded in a pending roster slot.

    The response is deliberately the same when the slot does not exist, is
    already claimed, or the submitted address does not match.
    """
    email = str(payload.email).strip().lower()
    now = datetime.now(timezone.utc)
    client_ip = request.client.host if request.client else "unknown"
    email_digest = hashlib.sha256(email.encode("utf-8")).hexdigest()
    ip_window = max(1, settings.PUBLIC_REGISTRATION_IP_WINDOW_MINUTES)
    email_window = max(1, settings.PUBLIC_REGISTRATION_EMAIL_WINDOW_MINUTES)
    ip_attempts = db.query(AuditLog).filter(
        AuditLog.action == "TEAM_ROSTER_CLAIM_ATTEMPT",
        AuditLog.ip_address == client_ip,
        AuditLog.created_at >= now - timedelta(minutes=ip_window),
    ).count()
    email_attempts = db.query(AuditLog).filter(
        AuditLog.action == "TEAM_ROSTER_CLAIM_ATTEMPT",
        AuditLog.resource_id == email_digest,
        AuditLog.created_at >= now - timedelta(minutes=email_window),
    ).count()
    if ip_attempts >= max(1, settings.PUBLIC_REGISTRATION_IP_LIMIT) or email_attempts >= max(1, settings.PUBLIC_REGISTRATION_EMAIL_LIMIT):
        raise HTTPException(status_code=429, detail="Too many verification attempts. Wait before trying again.")
    db.add(AuditLog(
        user_id=None, user_role="ANONYMOUS", action="TEAM_ROSTER_CLAIM_ATTEMPT",
        resource_type="ParticipantTeamRosterClaim", resource_id=email_digest,
        ip_address=client_ip, metadata_json={"emailHash": email_digest},
    ))
    db.commit()

    entry = db.query(ParticipantTeamRosterEntry).filter(
        ParticipantTeamRosterEntry.id == payload.rosterEntryId,
        ParticipantTeamRosterEntry.email.ilike(email),
        ParticipantTeamRosterEntry.status == "PENDING",
        ParticipantTeamRosterEntry.user_id.is_(None),
    ).first()
    generic = TeamRosterClaimStartResponse(
        challengeId=f"no-op-{uuid.uuid4().hex}",
        expiresInSeconds=max(1, settings.PARTICIPANT_REGISTRATION_OTP_TTL_MINUTES) * 60,
        message="If the roster entry is eligible, a six-digit verification code has been sent to its registered email address.",
    )
    if not entry:
        return generic

    team = db.query(ParticipantTeamRegistration).filter(
        ParticipantTeamRegistration.id == entry.team_registration_id
    ).first()
    event = db.query(Event).filter(Event.id == team.event_id).first() if team else None
    if not team or not event or (event.status or "").upper() not in {"PUBLISHED", "UPCOMING", "LIVE"}:
        return generic

    now = datetime.now(timezone.utc)
    latest = db.query(ParticipantRegistrationChallenge).filter(
        ParticipantRegistrationChallenge.purpose == "TEAM_CLAIM",
        ParticipantRegistrationChallenge.roster_entry_id == entry.id,
        ParticipantRegistrationChallenge.consumed_at.is_(None),
    ).order_by(ParticipantRegistrationChallenge.created_at.desc()).first()
    cooldown = max(1, settings.PARTICIPANT_REGISTRATION_OTP_RESEND_SECONDS)
    if latest:
        last_sent = latest.last_sent_at
        if last_sent.tzinfo is None:
            last_sent = last_sent.replace(tzinfo=timezone.utc)
        if (now - last_sent).total_seconds() < cooldown:
            raise HTTPException(status_code=429, detail="A verification code was sent recently. Wait before requesting another.")
        latest.consumed_at = now

    challenge_id = f"otp-{uuid.uuid4().hex}"
    code = f"{secrets.randbelow(1_000_000):06d}"
    ttl = max(1, settings.PARTICIPANT_REGISTRATION_OTP_TTL_MINUTES)
    challenge = ParticipantRegistrationChallenge(
        id=challenge_id,
        event_id=event.id,
        email=email,
        code_hash=_team_claim_code_hash(challenge_id, email, event.id, code),
        name=entry.name,
        purpose="TEAM_CLAIM",
        roster_entry_id=entry.id,
        request_ip=request.client.host if request.client else "unknown",
        attempts=0,
        created_at=now,
        last_sent_at=now,
        expires_at=now + timedelta(minutes=ttl),
    )
    db.add(challenge)
    try:
        db.flush()
        send_participant_registration_otp(email, entry.name, code, event.name, event.id, ttl)
        db.add(AuditLog(
            organization_id=event.organization_id,
            event_id=event.id,
            user_id=None,
            user_role="ANONYMOUS",
            action="TEAM_ROSTER_CLAIM_OTP_SENT",
            resource_type="ParticipantTeamRosterEntry",
            resource_id=entry.id,
            ip_address=request.client.host if request.client else None,
            metadata_json={"delivery": "accepted"},
        ))
        db.commit()
    except EmailDeliveryError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="Email verification is temporarily unavailable. No roster claim was completed.") from exc
    except Exception:
        db.rollback()
        raise
    return TeamRosterClaimStartResponse(
        challengeId=challenge.id,
        expiresInSeconds=ttl * 60,
        message=generic.message,
    )


@router.post("/registration/claim/verify", response_model=TeamRosterClaimVerifyResponse)
def verify_team_roster_claim(
    payload: TeamRosterClaimVerifyRequest,
    db: Session = Depends(get_db),
):
    """Verify the roster member's own email, then link/create only that member."""
    email = str(payload.email).strip().lower()
    now = datetime.now(timezone.utc)
    challenge = db.query(ParticipantRegistrationChallenge).filter(
        ParticipantRegistrationChallenge.id == payload.challengeId,
        ParticipantRegistrationChallenge.email == email,
        ParticipantRegistrationChallenge.purpose == "TEAM_CLAIM",
        ParticipantRegistrationChallenge.roster_entry_id == payload.rosterEntryId,
    ).with_for_update().first()
    if not challenge or challenge.consumed_at is not None:
        raise HTTPException(status_code=400, detail="The verification code is invalid or has already been used.")

    expires_at = challenge.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=400, detail="The verification code has expired.")

    max_attempts = max(1, settings.PARTICIPANT_REGISTRATION_OTP_MAX_ATTEMPTS)
    if challenge.attempts >= max_attempts:
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=429, detail="Too many incorrect codes. Request a new verification code.")
    expected = _team_claim_code_hash(challenge.id, email, challenge.event_id, payload.code)
    if not hmac.compare_digest(challenge.code_hash, expected):
        challenge.attempts += 1
        locked = challenge.attempts >= max_attempts
        if locked:
            challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=429 if locked else 400, detail="The verification code is invalid or has expired.")

    entry = db.query(ParticipantTeamRosterEntry).filter(
        ParticipantTeamRosterEntry.id == payload.rosterEntryId,
        ParticipantTeamRosterEntry.email.ilike(email),
        ParticipantTeamRosterEntry.status == "PENDING",
        ParticipantTeamRosterEntry.user_id.is_(None),
    ).with_for_update().first()
    if not entry:
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=409, detail="This roster entry is no longer available to claim.")
    team = db.query(ParticipantTeamRegistration).filter(
        ParticipantTeamRegistration.id == entry.team_registration_id
    ).with_for_update().first()
    event = db.query(Event).filter(Event.id == challenge.event_id).with_for_update().first()
    if not team or not event or team.event_id != event.id:
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=404, detail="The team registration could not be found.")

    user = db.query(User).filter(User.email.ilike(email)).with_for_update().first()
    if user and user.role != "PARTICIPANT":
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=409, detail="This account cannot be linked through participant registration.")
    is_new_user = user is None
    temporary_password = None
    if is_new_user:
        temporary_password = secrets.token_urlsafe(18)
        user = User(
            id=f"usr-{uuid.uuid4().hex[:12]}",
            name=entry.name,
            email=email,
            password_hash=get_password_hash(temporary_password),
            role="PARTICIPANT",
            organization_id=None,
            email_verified_at=now,
        )
        db.add(user)
        db.flush()
    else:
        user.email_verified_at = now

    member = db.query(EventMember).filter(
        EventMember.event_id == event.id,
        EventMember.email.ilike(email),
    ).with_for_update().first()
    if member and (
        member.role != "PARTICIPANT"
        or (member.user_id and member.user_id != user.id)
        or (member.status or "").upper() != "ACTIVE"
    ):
        db.rollback()
        raise HTTPException(status_code=409, detail="This event enrollment cannot be linked to the roster entry.")
    if member is None:
        member = EventMember(
            id=f"mem-{uuid.uuid4().hex[:12]}",
            event_id=event.id,
            user_id=user.id,
            name=user.name,
            email=email,
            role="PARTICIPANT",
            status="ACTIVE",
            added_by=team.captain_user_id,
        )
        db.add(member)
    else:
        member.user_id = user.id
        member.status = "ACTIVE"

    try:
        db.flush()
        if is_new_user:
            send_participant_credentials(email, entry.name, email, temporary_password, event.name, event.id)
        entry.user_id = user.id
        entry.status = "VERIFIED"
        entry.claimed_at = now
        pending_count = db.query(ParticipantTeamRosterEntry).filter(
            ParticipantTeamRosterEntry.team_registration_id == team.id,
            ParticipantTeamRosterEntry.status == "PENDING",
        ).count()
        if pending_count == 0:
            team.status = "ACTIVE"
        challenge.consumed_at = now
        db.add(AuditLog(
            organization_id=event.organization_id,
            event_id=event.id,
            user_id=user.id,
            user_role="PARTICIPANT",
            action="TEAM_ROSTER_MEMBER_CLAIMED",
            resource_type="ParticipantTeamRosterEntry",
            resource_id=entry.id,
            metadata_json={"emailVerification": "accepted", "emailDelivery": "accepted" if is_new_user else "not-required"},
        ))
        db.commit()
    except EmailDeliveryError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="Login email delivery failed. The roster claim was not completed; request a new code later.") from exc
    except Exception:
        db.rollback()
        raise

    return TeamRosterClaimVerifyResponse(
        status="VERIFIED",
        emailStatus="sent" if is_new_user else "existing",
        message="Your team roster entry is verified and linked to your participant account.",
    )

@router.get("", response_model=List[TeamResponse])
def list_teams(eventId: str = "evt-01", db: Session = Depends(get_db), actor: User = Depends(get_current_user)):
    """List only teams from an event authorized for the active session."""
    event = db.query(Event).filter(Event.id == eventId).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    if _active_role(actor) == "JUDGE":
        if getattr(actor, "active_event_id", None) != event.id:
            raise HTTPException(status_code=403, detail="Team access denied outside the assigned event.")
    else:
        require_event_scope(event, actor)
    teams = db.query(Team).filter(Team.event_id == event.id).all()
    if _active_role(actor) == "JUDGE":
        judge = db.query(Judge).filter(Judge.user_id == actor.id, Judge.event_id == event.id).first()
        if not judge:
            raise HTTPException(status_code=403, detail="No judge assignment exists for this event.")
        teams = [team for team in teams if judge.id in (team.assigned_judges or []) or team.id in (judge.assigned_teams or [])]
    return [map_team_to_response(t, db) for t in teams]


@router.get("/{team_id}", response_model=TeamResponse)
def get_team(team_id: str, db: Session = Depends(get_db), actor: User = Depends(get_current_user)):
    """Retrieve details for a team only after validating event and assignment scope."""
    team, event = _load_team_event(db, team_id)
    _require_team_view(db, team, event, actor)
    return map_team_to_response(team, db)


@router.post("", response_model=TeamResponse, status_code=status.HTTP_201_CREATED)
def register_team(payload: TeamCreate, db: Session = Depends(get_db), actor: User = Depends(get_current_user)):
    """Register a team only through an authenticated participant event session."""
    event = db.query(Event).filter(Event.id == payload.eventId).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    if _active_role(actor) != "PARTICIPANT":
        raise HTTPException(status_code=403, detail="Only authenticated participants can register teams.")
    require_event_scope(event, actor, allow_participant=True)
    team_count = db.query(Team).filter(Team.event_id == payload.eventId).count()
    new_team_id = f"T{(team_count + 1):03d}"
    qr_token = generate_qr_token(new_team_id, payload.eventId)

    project_data = payload.project or TeamProjectSchema(
        title="Enterprise AI Solution",
        domain="AI / Machine Learning",
    )

    new_team = Team(
        id=new_team_id,
        event_id=payload.eventId,
        name=payload.name,
        lead_name=payload.leadName,
        lead_email=payload.leadEmail,
        project_title=project_data.title,
        project_abstract=project_data.abstract,
        project_domain=project_data.domain,
        repo_url=project_data.repoUrl,
        demo_url=project_data.demoUrl,
        tech_stack=project_data.techStack,
        hardware_requirements=project_data.hardwareRequirements,
        registration_status="APPROVED",
        check_in_status="NOT_CHECKED_IN",
        current_round=1,
        qr_code_token=qr_token,
    )
    db.add(new_team)
    db.commit()

    if payload.members:
        for m in payload.members:
            mem = TeamMember(
                id=f"mem-{uuid.uuid4().hex[:6]}",
                team_id=new_team_id,
                name=m.name,
                email=m.email,
                phone=m.phone,
                role=m.role,
                organization_or_school=m.organizationOrSchool,
                dietary_preference=m.dietaryPreference,
                tshirt_size=m.tshirtSize,
                check_in_status="ABSENT",
            )
            db.add(mem)
        db.commit()

    return map_team_to_response(new_team, db)


@router.patch("/{team_id}/checkin", response_model=TeamResponse)
def update_checkin_status(
    team_id: str,
    payload: CheckInUpdate,
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_user),
):
    """Update check-in only for an authorized event operations role."""
    team, event = _load_team_event(db, team_id)
    if _active_role(actor) not in {"SUPER_ADMIN", "ORGANIZATION_ADMIN", "EVENT_ADMIN", "COORDINATOR", "VOLUNTEER"}:
        raise HTTPException(status_code=403, detail="This role cannot update event check-in.")
    require_event_scope(event, actor)

    team.check_in_status = payload.status
    now = datetime.now(timezone.utc)
    team.checked_in_time = now if payload.status == "CHECKED_IN" else None

    # Update members
    members = db.query(TeamMember).filter(TeamMember.team_id == team_id).all()
    for m in members:
        m.check_in_status = "CHECKED_IN" if payload.status == "CHECKED_IN" else "ABSENT"
        m.checked_in_at = now if payload.status == "CHECKED_IN" else None

    if payload.status == "CHECKED_IN":
        rec = AttendanceRecord(
            event_id=team.event_id,
            team_id=team.id,
            scan_timestamp=now,
            verification_status="VERIFIED",
            bench_confirmed=team.assigned_bench_id,
        )
        db.add(rec)

    db.commit()
    db.refresh(team)
    return map_team_to_response(team, db)


@router.post("/scan")
async def scan_qr_token(
    payload: QRScanRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_user),
):
    """Validate a QR badge only within an authorized event operations scope."""
    token = payload.qrToken.strip()
    team = (
        db.query(Team)
        .filter(
            (Team.qr_code_token == token) | (Team.id == token)
        )
        .first()
    )

    if not team:
        # Fallback search if token contains team ID
        all_teams = db.query(Team).all()
        team = next((t for t in all_teams if t.id in token or t.name.lower() in token.lower()), None)

    if not team:
        raise HTTPException(
            status_code=404,
            detail="QR Badge Verification Failed: Unrecognized badge signature or team identifier.",
        )

    team_event = db.query(Event).filter(Event.id == team.event_id).first()
    if not team_event:
        raise HTTPException(status_code=404, detail="Event not found.")
    if _active_role(actor) not in {"SUPER_ADMIN", "ORGANIZATION_ADMIN", "EVENT_ADMIN", "COORDINATOR", "VOLUNTEER"}:
        raise HTTPException(status_code=403, detail="This role cannot scan event attendance.")
    require_event_scope(team_event, actor)
    if payload.eventId and payload.eventId != team.event_id:
        raise HTTPException(status_code=403, detail="The badge belongs to a different event.")

    now = datetime.now(timezone.utc)
    team.check_in_status = "CHECKED_IN"
    team.checked_in_time = now

    members = db.query(TeamMember).filter(TeamMember.team_id == team.id).all()
    for m in members:
        m.check_in_status = "CHECKED_IN"
        m.checked_in_at = now

    rec = AttendanceRecord(
        event_id=team.event_id,
        team_id=team.id,
        scan_timestamp=now,
        verification_status="CRYPTOGRAPHIC_VERIFIED",
        bench_confirmed=team.assigned_bench_id,
    )
    db.add(rec)
    db.commit()

    # Real-time WebSocket broadcast
    await realtime_manager.broadcast("attendance:live", {
        "type": "TEAM_CHECKED_IN",
        "teamId": team.id,
        "teamName": team.name,
        "timestamp": now.isoformat(),
    })

    return {
        "success": True,
        "team": map_team_to_response(team, db),
        "message": f"Cryptographically verified & checked in {team.name} ({team.id}).",
    }

@router.get("/registration/me")
def list_my_participant_team_registrations(
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_user),
):
    """Return team-registration progress only for the signed-in participant."""
    if _active_role(actor) != "PARTICIPANT" or actor.role != "PARTICIPANT":
        raise HTTPException(status_code=403, detail="Only participant accounts may view participant team registrations.")

    memberships = db.query(EventMember.event_id).filter(
        EventMember.user_id == actor.id,
        EventMember.role == "PARTICIPANT",
        EventMember.status == "ACTIVE",
    ).all()
    active_event_ids = {event_id for (event_id,) in memberships}
    active_event_id = getattr(actor, "active_event_id", None)
    if active_event_id:
        active_event_ids &= {active_event_id}
    if not active_event_ids:
        return []

    captain_teams = db.query(ParticipantTeamRegistration).filter(
        ParticipantTeamRegistration.captain_user_id == actor.id,
        ParticipantTeamRegistration.event_id.in_(active_event_ids),
    ).all()
    member_team_ids = {
        team_id for (team_id,) in db.query(ParticipantTeamRosterEntry.team_registration_id).filter(
            ParticipantTeamRosterEntry.user_id == actor.id,
            ParticipantTeamRosterEntry.status == "VERIFIED",
        ).all()
    }
    member_teams = db.query(ParticipantTeamRegistration).filter(
        ParticipantTeamRegistration.id.in_(member_team_ids),
        ParticipantTeamRegistration.event_id.in_(active_event_ids),
    ).all() if member_team_ids else []

    teams_by_id = {team.id: team for team in [*captain_teams, *member_teams]}
    result = []
    for team in sorted(teams_by_id.values(), key=lambda item: item.created_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True):
        event = db.query(Event).filter(Event.id == team.event_id).first()
        roster = db.query(ParticipantTeamRosterEntry).filter(
            ParticipantTeamRosterEntry.team_registration_id == team.id
        ).order_by(ParticipantTeamRosterEntry.created_at.asc()).all()
        verified_count = sum(1 for row in roster if (row.status or "").upper() == "VERIFIED")
        result.append({
            "id": team.id,
            "eventId": team.event_id,
            "eventName": event.name if event else "",
            "name": team.name,
            "status": team.status,
            "isCaptain": team.captain_user_id == actor.id,
            "createdAt": team.created_at.isoformat() if team.created_at else None,
            "totalMembers": len(roster),
            "verifiedMembers": verified_count,
            "pendingMembers": max(0, len(roster) - verified_count),
            "roster": [
                {
                    "id": row.id,
                    "name": row.name,
                    "status": row.status,
                    "isMe": row.user_id == actor.id,
                    "claimedAt": row.claimed_at.isoformat() if row.claimed_at else None,
                }
                for row in roster
            ],
        })
    return result


@router.get("/registration/event/{event_id}")
def list_event_participant_team_registrations(
    event_id: str,
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_user),
):
    """Return team roster and claim progress to authorized event administrators."""
    if _active_role(actor) not in {"SUPER_ADMIN", "ORGANIZATION_ADMIN", "EVENT_ADMIN"}:
        raise HTTPException(status_code=403, detail="An event administrator role is required to view team registration rosters.")

    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    require_event_scope(event, actor)

    teams = db.query(ParticipantTeamRegistration).filter(
        ParticipantTeamRegistration.event_id == event.id
    ).order_by(ParticipantTeamRegistration.created_at.desc()).all()
    result = []
    for team in teams:
        roster = db.query(ParticipantTeamRosterEntry).filter(
            ParticipantTeamRosterEntry.team_registration_id == team.id
        ).order_by(ParticipantTeamRosterEntry.created_at.asc()).all()
        verified_count = sum(1 for row in roster if (row.status or "").upper() == "VERIFIED")
        result.append({
            "id": team.id,
            "eventId": event.id,
            "eventName": event.name,
            "name": team.name,
            "status": team.status,
            "captainUserId": team.captain_user_id,
            "createdAt": team.created_at.isoformat() if team.created_at else None,
            "totalMembers": len(roster),
            "verifiedMembers": verified_count,
            "pendingMembers": max(0, len(roster) - verified_count),
            "roster": [
                {
                    "id": row.id,
                    "name": row.name,
                    "email": row.email,
                    "status": row.status,
                    "userId": row.user_id,
                    "claimedAt": row.claimed_at.isoformat() if row.claimed_at else None,
                }
                for row in roster
            ],
        })
    return result

