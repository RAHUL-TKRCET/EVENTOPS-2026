import uuid
import hashlib
import hmac
from datetime import datetime, timedelta, timezone
import secrets
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from app.core.config import settings
from app.core.database import get_db
from app.core.email import EmailDeliveryError, send_participant_credentials, send_participant_registration_otp
from app.core.security import verify_password, get_password_hash, create_access_token, create_refresh_token
from app.models.entities import User, OrganizationMembership, Organization, Event, EventMember, AuditLog, ParticipantRegistrationChallenge
from app.schemas.auth import LoginRequest, EventLoginRequest, RegisterRequest, TokenResponse, UserResponse, RoleSwitchRequest, RoleSwitchResponse, VerifyInviteRequest, VerifyInviteResponse, EventRegistrationRequest, EventRegistrationStatusResponse, EventRegistrationResult, EventRegistrationSummary, ProfileUpdateRequest, PublicEventRegistrationRequest, PublicEventRegistrationResponse, PublicEventRegistrationStartResponse, PublicEventRegistrationVerifyRequest
from app.schemas.errors import PUBLIC_REGISTRATION_ERROR_CODES
from app.api.deps import get_current_user, require_roles

router = APIRouter()


def _public_registration_error(code: str) -> dict[str, str]:
    """Return a stable machine-readable code and safe user-facing message."""
    return {"code": code, "message": PUBLIC_REGISTRATION_ERROR_CODES[code]}


def _token_response(user: User, role: str, organization_id: str | None, event_id: str | None = None) -> TokenResponse:
    claims = {"email": user.email, "role": role, "organizationId": organization_id, "name": user.name}
    if event_id:
        claims["eventId"] = event_id
    access_token = create_access_token(subject=user.id, claims=claims)
    refresh_token = create_refresh_token(subject=user.id)
    return TokenResponse(
        user=UserResponse(id=user.id, name=user.name, email=user.email, role=role, organizationId=organization_id, createdAt=user.created_at.isoformat() if user.created_at else None),
        token=access_token, accessToken=access_token, refreshToken=refresh_token,
        expiresIn=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    """Authenticate the persisted account role; event roles require an event assignment."""
    email = str(payload.email).strip().lower()
    user = db.query(User).filter(User.email.ilike(email)).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Authentication failed: Invalid email or password.")
    if payload.role and payload.role != user.role:
        raise HTTPException(status_code=403, detail="Requested role does not match this account. Use the event portal for event-scoped access.")
    if user.role == "ORGANIZATION_ADMIN":
        membership = db.query(OrganizationMembership).filter(
            OrganizationMembership.user_id == user.id,
            OrganizationMembership.organization_id == user.organization_id,
            OrganizationMembership.role == "ORGANIZATION_ADMIN",
            OrganizationMembership.status == "ACTIVE",
        ).first()
        if not membership:
            raise HTTPException(status_code=403, detail="No active organization-owner membership is associated with this account.")
    return _token_response(user, user.role, user.organization_id)


@router.post("/event-login", response_model=TokenResponse)
def event_login(payload: EventLoginRequest, db: Session = Depends(get_db)):
    """Authenticate only an existing account with an active matching event assignment."""
    email = str(payload.email).strip().lower()
    user = db.query(User).filter(User.email.ilike(email)).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Authentication failed: Invalid email or password.")
    member = db.query(EventMember).filter(
        EventMember.event_id == payload.eventId,
        EventMember.email.ilike(email),
        EventMember.role == payload.role,
        EventMember.status == "ACTIVE",
        EventMember.user_id == user.id,
    ).first()
    if not member:
        raise HTTPException(status_code=403, detail="No active event assignment linked to this account was found for the requested role.")
    event = db.query(Event).filter(Event.id == payload.eventId).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    # Participant identity is platform-wide; event membership is checked by each event API.
    # Keep staff sessions event-scoped, but let participant dashboards load every own enrollment.
    if member.role == "PARTICIPANT":
        return _token_response(user, member.role, event.organization_id)
    return _token_response(user, member.role, event.organization_id, event.id)


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    """Register a participant or atomically create a new organization and its owner."""
    email = str(payload.email).strip().lower()
    if db.query(User).filter(User.email.ilike(email)).first():
        raise HTTPException(status_code=400, detail="An account with this email address already exists.")
    role = payload.role or "PARTICIPANT"
    if role not in {"PARTICIPANT", "ORGANIZATION_ADMIN"}:
        raise HTTPException(status_code=403, detail="This role cannot be self-assigned during public registration.")
    organization_name = (payload.organizationName or "").strip()
    if role == "ORGANIZATION_ADMIN":
        if len(organization_name) < 2:
            raise HTTPException(status_code=422, detail="organizationName is required when creating an organization administrator account.")
        if payload.organizationId:
            raise HTTPException(status_code=400, detail="Public organization registration must create a new organization; an existing organization cannot be selected.")
    elif payload.organizationId:
        raise HTTPException(status_code=400, detail="An organization cannot be selected directly during public participant registration.")

    user_id = f"usr-{uuid.uuid4().hex[:12]}"
    organization_id = None
    user = User(id=user_id, name=payload.name.strip(), email=email, password_hash=get_password_hash(payload.password), role=role, organization_id=None)
    try:
        if role == "ORGANIZATION_ADMIN":
            organization = Organization(
                id=f"org-{uuid.uuid4().hex[:12]}", name=organization_name, type="Organization",
                country="Not specified", city="Not specified", owner_id=user_id,
                contact_email=email, plan="Starter",
            )
            db.add(organization)
            db.flush()
            organization_id = organization.id
            user.organization_id = organization_id
        db.add(user)
        db.flush()
        if organization_id:
            db.add(OrganizationMembership(user_id=user.id, organization_id=organization_id, role="ORGANIZATION_ADMIN", status="ACTIVE"))
        response = _token_response(user, role, organization_id)
        db.commit()
        db.refresh(user)
    except IntegrityError as exc:
        db.rollback()
        if db.query(User).filter(User.email.ilike(email)).first():
            raise HTTPException(status_code=400, detail="An account with this email address already exists.") from exc
        raise HTTPException(status_code=409, detail="Registration could not be completed because of a data conflict. Please try again.") from exc
    except Exception:
        db.rollback()
        raise
    response.user.createdAt = user.created_at.isoformat() if user.created_at else None
    return response


def _require_participant_scope(user: User, requested_event_id: str | None = None) -> None:
    """Only a participant account may use self-service enrollment.

    An event-scoped token is bound to one event; it cannot be used to query or
    register for another event by editing a query string or request body.
    """
    active_role = getattr(user, "active_role", user.role)
    if active_role != "PARTICIPANT" or user.role != "PARTICIPANT":
        raise HTTPException(status_code=403, detail="Participant registration requires a participant account.")
    active_event_id = getattr(user, "active_event_id", None)
    if active_event_id and requested_event_id and active_event_id != requested_event_id:
        raise HTTPException(status_code=403, detail="This session is scoped to a different event.")


def _registration_member(db: Session, event_id: str, user: User) -> EventMember | None:
    return (
        db.query(EventMember)
        .filter(
            EventMember.event_id == event_id,
            EventMember.user_id == user.id,
            EventMember.role == "PARTICIPANT",
        )
        .order_by(EventMember.created_at.asc())
        .first()
    )


def _registration_summary(member: EventMember, event: Event) -> EventRegistrationSummary:
    return EventRegistrationSummary(
        eventId=event.id,
        eventName=event.name,
        status=member.status or "ACTIVE",
        createdAt=member.created_at.isoformat() if member.created_at else None,
    )


def _participant_registration_otp_hash(challenge_id: str, email: str, event_id: str, code: str) -> str:
    message = f"{challenge_id}:{email}:{event_id}:{code}".encode("utf-8")
    return hmac.new(settings.JWT_SECRET.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _registration_deadline(event: Event, now: datetime) -> None:
    if (event.status or "").strip().upper() != "PUBLISHED":
        raise HTTPException(status_code=409, detail=_public_registration_error("EVENT_NOT_PUBLISHED"))
    deadline = event.registration_deadline
    if deadline and deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    if not deadline or deadline <= now:
        code = "REGISTRATION_DEADLINE_UNAVAILABLE" if not deadline else "REGISTRATION_CLOSED"
        raise HTTPException(status_code=409, detail=_public_registration_error(code))


@router.post("/public-event-registration", response_model=PublicEventRegistrationStartResponse, status_code=status.HTTP_202_ACCEPTED)
def public_event_registration(payload: PublicEventRegistrationRequest, request: Request, db: Session = Depends(get_db)):
    """Start uniform email verification; no account or membership changes before OTP proof."""
    email = str(payload.email).strip().lower()
    event = db.query(Event).filter(Event.id == payload.eventId).with_for_update().first()
    if not event:
        raise HTTPException(status_code=404, detail=_public_registration_error("EVENT_NOT_FOUND"))

    client_ip = request.client.host if request.client else "unknown"
    email_digest = hashlib.sha256(email.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    ip_window = max(1, settings.PUBLIC_REGISTRATION_IP_WINDOW_MINUTES)
    email_window = max(1, settings.PUBLIC_REGISTRATION_EMAIL_WINDOW_MINUTES)
    ip_attempts = db.query(AuditLog).filter(
        AuditLog.action == "PUBLIC_REGISTRATION_ATTEMPT",
        AuditLog.ip_address == client_ip,
        AuditLog.created_at >= now - timedelta(minutes=ip_window),
    ).count()
    if ip_attempts >= max(1, settings.PUBLIC_REGISTRATION_IP_LIMIT):
        raise HTTPException(status_code=429, detail="Too many registration attempts from this connection. Wait before trying again.",
                            headers={"Retry-After": str(ip_window * 60)})
    email_attempts = db.query(AuditLog).filter(
        AuditLog.action == "PUBLIC_REGISTRATION_ATTEMPT",
        AuditLog.resource_id == email_digest,
        AuditLog.created_at >= now - timedelta(minutes=email_window),
    ).count()
    if email_attempts >= max(1, settings.PUBLIC_REGISTRATION_EMAIL_LIMIT):
        raise HTTPException(status_code=429, detail="Too many registration attempts were made for these details. Wait before trying again.",
                            headers={"Retry-After": str(email_window * 60)})

    db.add(AuditLog(
        organization_id=event.organization_id, event_id=event.id, user_id=None, user_role="ANONYMOUS",
        action="PUBLIC_REGISTRATION_ATTEMPT", resource_type="PublicEventRegistration",
        resource_id=email_digest, ip_address=client_ip,
        metadata_json={"source": "public-event-registration", "emailHash": email_digest},
    ))
    db.commit()
    _registration_deadline(event, now)

    recent_challenges = db.query(ParticipantRegistrationChallenge).filter(
        ParticipantRegistrationChallenge.email == email,
        ParticipantRegistrationChallenge.created_at >= now - timedelta(minutes=email_window),
    ).count()
    if recent_challenges >= max(1, settings.PUBLIC_REGISTRATION_EMAIL_LIMIT):
        raise HTTPException(status_code=429, detail="Too many verification messages were requested. Wait before trying again.",
                            headers={"Retry-After": str(email_window * 60)})

    latest = db.query(ParticipantRegistrationChallenge).filter(
        ParticipantRegistrationChallenge.event_id == event.id,
        ParticipantRegistrationChallenge.email == email,
        ParticipantRegistrationChallenge.consumed_at.is_(None),
    ).order_by(ParticipantRegistrationChallenge.created_at.desc()).with_for_update().first()
    cooldown = max(1, settings.PARTICIPANT_REGISTRATION_OTP_RESEND_SECONDS)
    if latest and latest.last_sent_at:
        last_sent = latest.last_sent_at
        if last_sent.tzinfo is None:
            last_sent = last_sent.replace(tzinfo=timezone.utc)
        elapsed = (now - last_sent).total_seconds()
        if elapsed < cooldown:
            raise HTTPException(status_code=429, detail="A verification code was sent recently. Wait before requesting another.",
                                headers={"Retry-After": str(max(1, int(cooldown - elapsed)))})
        latest.consumed_at = now

    challenge_id = f"otp-{uuid.uuid4().hex}"
    code = f"{secrets.randbelow(1_000_000):06d}"
    ttl_minutes = max(1, settings.PARTICIPANT_REGISTRATION_OTP_TTL_MINUTES)
    challenge = ParticipantRegistrationChallenge(
        id=challenge_id, event_id=event.id, email=email,
        code_hash=_participant_registration_otp_hash(challenge_id, email, event.id, code),
        name=payload.name.strip(), phone=payload.phone.strip() if payload.phone else None,
        organization_or_school=payload.organizationOrSchool.strip() if payload.organizationOrSchool else None,
        request_ip=client_ip, attempts=0, created_at=now, last_sent_at=now,
        expires_at=now + timedelta(minutes=ttl_minutes),
    )
    db.add(challenge)
    try:
        db.flush()
        send_participant_registration_otp(email, payload.name.strip(), code, event.name, event.id, ttl_minutes)
        db.add(AuditLog(
            organization_id=event.organization_id, event_id=event.id, user_id=None, user_role="ANONYMOUS",
            action="PUBLIC_REGISTRATION_OTP_SENT", resource_type="ParticipantRegistrationChallenge",
            resource_id=challenge.id, ip_address=client_ip,
            metadata_json={"emailHash": email_digest, "delivery": "accepted"},
        ))
        db.commit()
    except EmailDeliveryError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail=_public_registration_error("EMAIL_DELIVERY_UNAVAILABLE")) from exc
    except Exception:
        db.rollback()
        raise

    return PublicEventRegistrationStartResponse(
        challengeId=challenge.id, expiresInSeconds=ttl_minutes * 60,
        message="If this email can be used for event registration, a six-digit verification code has been sent.",
    )


@router.post("/public-event-registration/verify", response_model=PublicEventRegistrationResponse)
def verify_public_event_registration(payload: PublicEventRegistrationVerifyRequest, db: Session = Depends(get_db)):
    """Consume one OTP and create or link one event membership to the verified identity."""
    email = str(payload.email).strip().lower()
    now = datetime.now(timezone.utc)
    challenge = db.query(ParticipantRegistrationChallenge).filter(
        ParticipantRegistrationChallenge.id == payload.challengeId,
        ParticipantRegistrationChallenge.event_id == payload.eventId,
        ParticipantRegistrationChallenge.email == email,
    ).with_for_update().first()
    if not challenge or challenge.consumed_at is not None:
        raise HTTPException(status_code=400, detail=_public_registration_error("VERIFICATION_CODE_INVALID"))

    expires_at = challenge.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=400, detail=_public_registration_error("VERIFICATION_CODE_EXPIRED"))

    max_attempts = max(1, settings.PARTICIPANT_REGISTRATION_OTP_MAX_ATTEMPTS)
    if challenge.attempts >= max_attempts:
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=429, detail=_public_registration_error("VERIFICATION_CODE_LOCKED"))
    expected = _participant_registration_otp_hash(challenge.id, email, challenge.event_id, payload.code)
    if not hmac.compare_digest(challenge.code_hash, expected):
        challenge.attempts += 1
        locked = challenge.attempts >= max_attempts
        if locked:
            challenge.consumed_at = now
        db.commit()
        if locked:
            raise HTTPException(status_code=429, detail=_public_registration_error("VERIFICATION_CODE_LOCKED"))
        raise HTTPException(status_code=400, detail=_public_registration_error("VERIFICATION_CODE_INVALID"))

    event = db.query(Event).filter(Event.id == challenge.event_id).with_for_update().first()
    if not event:
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=404, detail=_public_registration_error("EVENT_NOT_FOUND"))
    try:
        _registration_deadline(event, now)
    except HTTPException:
        challenge.consumed_at = now
        db.commit()
        raise

    existing_user = db.query(User).filter(User.email.ilike(email)).with_for_update().first()
    if existing_user and existing_user.role != "PARTICIPANT":
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=409, detail=_public_registration_error("ACCOUNT_NOT_ELIGIBLE"))

    member = None
    if existing_user:
        existing_user.email_verified_at = now
        member = db.query(EventMember).filter(
            EventMember.event_id == event.id, EventMember.user_id == existing_user.id,
            EventMember.role == "PARTICIPANT",
        ).with_for_update().first()
    if member is None:
        member = db.query(EventMember).filter(
            EventMember.event_id == event.id, EventMember.email.ilike(email),
        ).with_for_update().first()

    if member and (member.role != "PARTICIPANT" or (member.status or "").upper() != "ACTIVE"):
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=409, detail=_public_registration_error("REGISTRATION_CONFLICT"))
    if member and member.user_id and (not existing_user or member.user_id != existing_user.id):
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=409, detail=_public_registration_error("REGISTRATION_CONFLICT"))

    is_new_user = existing_user is None
    user = existing_user
    temporary_password = None
    if is_new_user:
        temporary_password = secrets.token_urlsafe(18)
        user = User(
            id=f"usr-{uuid.uuid4().hex[:12]}", name=challenge.name, email=email,
            password_hash=get_password_hash(temporary_password), phone=challenge.phone,
            role="PARTICIPANT", organization_id=None, email_verified_at=now,
        )
        db.add(user)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail=_public_registration_error("REGISTRATION_CONFLICT")) from exc

    if member:
        if member.user_id is None:
            member.user_id = user.id
    else:
        member = EventMember(
            id=f"mem-{uuid.uuid4().hex[:12]}", event_id=event.id, user_id=user.id,
            name=challenge.name, email=email, role="PARTICIPANT", phone=challenge.phone,
            zone_or_dept=challenge.organization_or_school, status="ACTIVE", added_by=None,
        )
        db.add(member)

    try:
        db.flush()
        if is_new_user:
            send_participant_credentials(email, challenge.name, email, temporary_password, event.name, event.id)
        challenge.consumed_at = now
        db.add(AuditLog(
            organization_id=event.organization_id, event_id=event.id, user_id=user.id, user_role="PARTICIPANT",
            action="PUBLIC_PARTICIPANT_REGISTERED" if is_new_user else "PUBLIC_PARTICIPANT_LINKED",
            resource_type="EventMember", resource_id=member.id,
            metadata_json={"source": "public-event-registration-otp", "emailVerification": "accepted",
                           "emailDelivery": "accepted" if is_new_user else "not-required"},
        ))
        db.commit()
        db.refresh(member)
    except EmailDeliveryError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail=_public_registration_error("EMAIL_DELIVERY_UNAVAILABLE")) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=_public_registration_error("REGISTRATION_CONFLICT")) from exc
    except Exception:
        db.rollback()
        raise

    return PublicEventRegistrationResponse(
        eventId=event.id, eventName=event.name, registrationId=member.id,
        status=member.status or "ACTIVE", createdAt=member.created_at.isoformat() if member.created_at else None,
        emailStatus="sent" if is_new_user else "existing",
        message=("Registration completed. Login details were accepted by the configured email provider."
                 if is_new_user else
                 "Your existing participant account was linked to this event. Your password and account details were not changed."),
    )


@router.get("/event-registrations", response_model=List[EventRegistrationSummary])
def list_my_event_registrations(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List only this participant's own event registrations."""
    _require_participant_scope(current_user)
    query = (
        db.query(EventMember, Event)
        .join(Event, Event.id == EventMember.event_id)
        .filter(EventMember.user_id == current_user.id, EventMember.role == "PARTICIPANT")
    )
    active_event_id = getattr(current_user, "active_event_id", None)
    if active_event_id:
        query = query.filter(Event.id == active_event_id)
    rows = query.order_by(EventMember.created_at.desc()).all()
    return [_registration_summary(member, event) for member, event in rows]


@router.get("/event-registration/{event_id}", response_model=EventRegistrationStatusResponse)
def get_my_event_registration(
    event_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return only the current user's registration status for one event."""
    _require_participant_scope(current_user, event_id)
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    member = _registration_member(db, event_id, current_user)
    active_member = member is not None and (member.status or "").upper() == "ACTIVE"
    return EventRegistrationStatusResponse(
        eventId=event.id,
        eventName=event.name,
        registered=bool(active_member),
        registrationId=member.id if member else None,
        status=member.status if member else None,
        createdAt=member.created_at.isoformat() if member and member.created_at else None,
    )


@router.post("/event-registration", response_model=EventRegistrationResult, status_code=status.HTTP_201_CREATED)
def register_for_event(
    payload: EventRegistrationRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Persist one participant enrollment using the existing event_members model.

    The event row is locked before checking existing enrollment so retries are
    idempotent in PostgreSQL. A future uniqueness constraint should be added
    only through the separately reviewed migration/security gate.
    """
    _require_participant_scope(current_user, payload.eventId)
    event = (
        db.query(Event)
        .filter(Event.id == payload.eventId)
        .with_for_update()
        .first()
    )
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")

    member = _registration_member(db, event.id, current_user)
    if member:
        if (member.status or "").upper() != "ACTIVE":
            raise HTTPException(status_code=403, detail="This event registration is not active. Contact the event organizer.")
        # Retries and repeated clicks return the existing persisted registration.
        session = _token_response(current_user, "PARTICIPANT", event.organization_id)
        return EventRegistrationResult(
            eventId=event.id,
            eventName=event.name,
            registrationId=member.id,
            status=member.status or "ACTIVE",
            createdAt=member.created_at.isoformat() if member.created_at else None,
            session=session,
        )

    # Do not silently claim or link an organizer-created roster row by matching
    # email alone. A staff-managed record must be explicitly reconciled.
    unlinked = db.query(EventMember).filter(
        EventMember.event_id == event.id,
        EventMember.user_id.is_(None),
        EventMember.role == "PARTICIPANT",
        EventMember.email.ilike(current_user.email),
    ).first()
    if unlinked:
        raise HTTPException(status_code=409, detail="An unlinked participant record already exists for this event. Contact the organizer to verify and link it.")

    now = datetime.now(timezone.utc)
    deadline = event.registration_deadline
    if deadline and deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    if (event.status or "").upper() != "PUBLISHED":
        raise HTTPException(status_code=409, detail="This event is not published for participant registration.")
    if not deadline or deadline <= now:
        raise HTTPException(status_code=409, detail="The participant registration deadline has passed or is not configured.")

    member = EventMember(
        id=f"mem-{uuid.uuid4().hex[:12]}",
        event_id=event.id,
        user_id=current_user.id,
        name=current_user.name,
        email=current_user.email,
        role="PARTICIPANT",
        status="ACTIVE",
        added_by=current_user.id,
    )
    db.add(member)
    try:
        db.flush()
        db.add(AuditLog(
            organization_id=event.organization_id,
            event_id=event.id,
            user_id=current_user.id,
            user_role="PARTICIPANT",
            action="PARTICIPANT_REGISTERED",
            resource_type="EventMember",
            resource_id=member.id,
            metadata_json={"source": "self-service"},
        ))
        db.commit()
        db.refresh(member)
    except IntegrityError as exc:
        db.rollback()
        # Retry after a concurrent creation: return only the caller's own
        # active enrollment, never a registration from another account.
        existing = _registration_member(db, event.id, current_user)
        if existing and (existing.status or "").upper() == "ACTIVE":
            session = _token_response(current_user, "PARTICIPANT", event.organization_id)
            return EventRegistrationResult(
                eventId=event.id,
                eventName=event.name,
                registrationId=existing.id,
                status=existing.status or "ACTIVE",
                createdAt=existing.created_at.isoformat() if existing.created_at else None,
                session=session,
            )
        raise HTTPException(status_code=409, detail="Event registration could not be completed due to a data conflict. Please retry.") from exc

    session = _token_response(current_user, "PARTICIPANT", event.organization_id)
    return EventRegistrationResult(
        eventId=event.id,
        eventName=event.name,
        registrationId=member.id,
        status=member.status or "ACTIVE",
        createdAt=member.created_at.isoformat() if member.created_at else None,
        session=session,
    )


@router.get("/me", response_model=UserResponse)
def get_current_user_profile(current_user: User = Depends(get_current_user)):
    # get_current_user verifies the role and event scope from the access JWT.
    # Return that verified context, not only the account's persisted default role.
    active_role = getattr(current_user, "active_role", None) or current_user.role
    active_org = getattr(current_user, "active_organization_id", None) or current_user.organization_id
    return UserResponse(
        id=current_user.id,
        name=current_user.name,
        email=current_user.email,
        phone=current_user.phone,
        role=active_role,
        organizationId=active_org,
        createdAt=current_user.created_at.isoformat() if current_user.created_at else None,
    )


@router.patch("/me", response_model=UserResponse)
def update_current_user_profile(
    payload: ProfileUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Persist safe self-service profile fields without allowing role/org changes."""
    email = str(payload.email).strip().lower()
    duplicate = db.query(User).filter(
        User.email.ilike(email),
        User.id != current_user.id,
    ).first()
    if duplicate:
        raise HTTPException(status_code=409, detail="An account with this email address already exists.")

    current_user.name = payload.name.strip()
    current_user.email = email
    current_user.phone = payload.phone.strip() if payload.phone else None
    try:
        db.add(AuditLog(
            id=f"audit-{uuid.uuid4().hex[:12]}",
            event_id=getattr(current_user, "active_event_id", None),
            user_id=current_user.id,
            user_role=getattr(current_user, "active_role", None) or current_user.role,
            action="PROFILE_UPDATED",
            resource_type="User",
            resource_id=current_user.id,
        ))
        db.commit()
        db.refresh(current_user)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Profile could not be updated because the email address is already in use.") from exc

    active_role = getattr(current_user, "active_role", None) or current_user.role
    active_org = getattr(current_user, "active_organization_id", None) or current_user.organization_id
    return UserResponse(
        id=current_user.id,
        name=current_user.name,
        email=current_user.email,
        phone=current_user.phone,
        role=active_role,
        organizationId=active_org,
        createdAt=current_user.created_at.isoformat() if current_user.created_at else None,
    )


@router.post("/switch-role", response_model=RoleSwitchResponse)
def switch_active_role(payload: RoleSwitchRequest, current_user: User = Depends(get_current_user)):
    if current_user.role != "SUPER_ADMIN":
        raise HTTPException(status_code=403, detail="Only SUPER_ADMIN platform accounts may use this endpoint.")
    if payload.targetRole != "SUPER_ADMIN":
        raise HTTPException(status_code=403, detail="Role switching cannot create an event or organization assignment. Use the relevant scoped access workflow.")
    result = _token_response(current_user, "SUPER_ADMIN", None)
    return RoleSwitchResponse(message="Platform administrator session renewed.", role="SUPER_ADMIN", token=result.token, accessToken=result.accessToken, refreshToken=result.refreshToken, expiresIn=result.expiresIn)


@router.post("/verify-invite", response_model=VerifyInviteResponse)
def verify_invite(payload: VerifyInviteRequest, db: Session = Depends(get_db)):
    # Legacy shared codes do not prove assignment or possession by a specific user.
    return VerifyInviteResponse(valid=False, message="Legacy invitation codes are disabled. Ask an event administrator for a secure event invitation.")


@router.get("/users", response_model=List[UserResponse])
def list_users(db: Session = Depends(get_db), _super: User = Depends(require_roles(["SUPER_ADMIN"]))):
    users = db.query(User).order_by(User.created_at.desc()).limit(100).all()
    return [UserResponse(id=u.id, name=u.name, email=u.email, role=u.role, organizationId=u.organization_id, createdAt=u.created_at.isoformat() if u.created_at else None) for u in users]
