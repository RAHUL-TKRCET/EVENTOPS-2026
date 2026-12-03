-- Event-specific participant registration policy and pending team roster identity.
-- Safe defaults preserve current behavior for all existing events.
ALTER TABLE public.events
  ADD COLUMN IF NOT EXISTS registration_mode varchar(16) NOT NULL DEFAULT 'INDIVIDUAL',
  ADD COLUMN IF NOT EXISTS min_team_size integer NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS max_team_size integer NOT NULL DEFAULT 5;

-- PostgreSQL does not support ADD CONSTRAINT IF NOT EXISTS. Guard each
-- constraint explicitly so a partially retried deployment remains safe.
DO $migration$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conrelid = 'public.events'::regclass
      AND conname = 'events_registration_mode_check'
  ) THEN
    ALTER TABLE public.events
      ADD CONSTRAINT events_registration_mode_check
      CHECK (registration_mode IN ('INDIVIDUAL', 'TEAM', 'BOTH'));
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conrelid = 'public.events'::regclass
      AND conname = 'events_team_size_bounds_check'
  ) THEN
    ALTER TABLE public.events
      ADD CONSTRAINT events_team_size_bounds_check
      CHECK (
        min_team_size >= 1
        AND max_team_size >= min_team_size
        AND max_team_size <= 100
      );
  END IF;
END;
$migration$;

ALTER TABLE public.team_members
  ADD COLUMN IF NOT EXISTS user_id varchar(64) NULL
    REFERENCES public.users(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS status varchar(32) NOT NULL DEFAULT 'PENDING';

CREATE INDEX IF NOT EXISTS ix_team_members_user_id
  ON public.team_members(user_id);
CREATE INDEX IF NOT EXISTS ix_team_members_status
  ON public.team_members(status);

-- Existing team roster rows are not proof of account ownership. Keep them pending
-- until their own email-claim/verification flow is implemented and completed.
UPDATE public.team_members
SET status = 'PENDING'
WHERE user_id IS NULL;

-- Persist proof of email ownership after the participant OTP succeeds.
ALTER TABLE public.users
  ADD COLUMN IF NOT EXISTS email_verified_at timestamptz NULL;

-- Participant team signup is intentionally separate from the operational
-- teams/team_members tables, which require project and check-in data.
CREATE TABLE IF NOT EXISTS public.participant_team_registrations (
    id varchar(64) PRIMARY KEY,
    event_id varchar(64) NOT NULL REFERENCES public.events(id) ON DELETE CASCADE,
    captain_user_id varchar(64) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    name varchar(255) NOT NULL,
    status varchar(32) NOT NULL DEFAULT 'PENDING',
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT participant_team_reg_event_captain_unique UNIQUE (event_id, captain_user_id),
    CONSTRAINT participant_team_reg_status_check CHECK (status IN ('PENDING', 'ACTIVE', 'CANCELLED'))
);

CREATE TABLE IF NOT EXISTS public.participant_team_roster_entries (
    id varchar(64) PRIMARY KEY,
    team_registration_id varchar(64) NOT NULL REFERENCES public.participant_team_registrations(id) ON DELETE CASCADE,
    user_id varchar(64) NULL REFERENCES public.users(id) ON DELETE SET NULL,
    name varchar(255) NOT NULL,
    email varchar(255) NOT NULL,
    status varchar(32) NOT NULL DEFAULT 'PENDING',
    claimed_at timestamptz NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT participant_team_roster_status_check CHECK (status IN ('PENDING', 'VERIFIED', 'REJECTED')),
    CONSTRAINT participant_team_roster_email_unique UNIQUE (team_registration_id, email)
);

CREATE INDEX IF NOT EXISTS participant_team_reg_event_idx
  ON public.participant_team_registrations(event_id);
CREATE INDEX IF NOT EXISTS participant_team_reg_captain_idx
  ON public.participant_team_registrations(captain_user_id);
CREATE INDEX IF NOT EXISTS participant_team_roster_email_idx
  ON public.participant_team_roster_entries(email);
CREATE INDEX IF NOT EXISTS participant_team_roster_user_idx
  ON public.participant_team_roster_entries(user_id);

ALTER TABLE public.participant_team_registrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.participant_team_roster_entries ENABLE ROW LEVEL SECURITY;
REVOKE ALL PRIVILEGES ON TABLE public.participant_team_registrations FROM anon, authenticated;
REVOKE ALL PRIVILEGES ON TABLE public.participant_team_roster_entries FROM anon, authenticated;

-- Reuse the OTP challenge store for member claims, with a distinct purpose and
-- a direct reference to the exact pending roster slot being claimed.
ALTER TABLE public.participant_registration_challenges
  ADD COLUMN IF NOT EXISTS purpose varchar(32) NOT NULL DEFAULT 'REGISTRATION',
  ADD COLUMN IF NOT EXISTS roster_entry_id varchar(64) NULL
    REFERENCES public.participant_team_roster_entries(id) ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS participant_reg_claim_lookup_idx
  ON public.participant_registration_challenges(purpose, roster_entry_id, created_at DESC);
