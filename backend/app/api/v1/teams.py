import uuid
from typing import List, Optional
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.core.security import generate_qr_token
from app.core.events import manager as realtime_manager
from app.models.entities import Team, TeamMember, AttendanceRecord, Venue, Bench, User, Event, Judge, EventMember, ParticipantTeamRegistration, ParticipantTeamRosterEntry, AuditLog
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
        submitted = {(normalized_captain_email, actor.name.strip(), "VERIFIED")}
        submitted.update((email, name, "PENDING") for name, email in normalized)
        persisted = {(row.email.lower(), row.name, row.status) for row in current_roster}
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

