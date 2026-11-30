-- Short-lived six-digit email verification challenges for public participant registration.
-- The raw OTP is never stored. FastAPI stores an HMAC-SHA256 digest and consumes each
-- challenge once after successful verification. This migration is not applied here.

CREATE TABLE IF NOT EXISTS public.participant_registration_challenges (
    id varchar(64) PRIMARY KEY,
    event_id varchar(64) NOT NULL REFERENCES public.events(id) ON DELETE CASCADE,
    email varchar(255) NOT NULL,
    code_hash varchar(64) NOT NULL,
    name varchar(255) NOT NULL,
    phone varchar(50),
    organization_or_school varchar(100),
    request_ip varchar(45),
    attempts integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_sent_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    consumed_at timestamptz
);

CREATE INDEX IF NOT EXISTS participant_reg_challenge_lookup_idx
    ON public.participant_registration_challenges (event_id, email, created_at DESC);

CREATE INDEX IF NOT EXISTS participant_reg_challenge_expiry_idx
    ON public.participant_registration_challenges (expires_at);

ALTER TABLE public.participant_registration_challenges ENABLE ROW LEVEL SECURITY;
REVOKE ALL PRIVILEGES ON TABLE public.participant_registration_challenges FROM anon, authenticated;
