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
