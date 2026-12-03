"use client";

import React, { useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { authApi } from "@/lib/api/auth";
import { eventsApi } from "@/lib/api/events";
import { useAppStore } from "@/store";
import { EventItem } from "@/types";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { ArrowLeft, ArrowRight, CircleAlert, LoaderCircle, CheckCircle2, Mail } from "lucide-react";

type Failure = { kind: "not-found" | "unavailable"; message: string };
type VerificationChallenge = { challengeId: string; expiresInSeconds: number };
type PublicRegistrationResult = {
  eventId: string;
  eventName: string;
  registrationId: string;
  status: string;
  emailStatus: "sent" | "pending" | "unavailable" | "existing";
  message: string;
};
type ApiError = Error & {
  status?: number;
  code?: string;
};

function classify(error: unknown): Failure {
  const status = error && typeof error === "object" && "status" in error ? Number((error as {status?: unknown}).status) : undefined;
  const message = error instanceof Error ? error.message : "Unable to load the event.";
  if (status === 404 || /404|not found/i.test(message)) return { kind: "not-found", message: "This event does not exist or is no longer available." };
  return { kind: "unavailable", message: "The event service could not be reached. Check the connection and try again." };
}

function registrationErrorMessage(error: unknown): { message: string; showExistingLogin: boolean } {
  const apiError = (error && typeof error === "object" ? error : {}) as ApiError;
  const messages: Record<string, string> = {
    EVENT_NOT_FOUND: "This event is no longer available. Return to public events and choose another event.",
    EVENT_NOT_PUBLISHED: "This event is not open for participant registration yet. Contact the organizer for the current link.",
    REGISTRATION_DEADLINE_UNAVAILABLE: "Registration is unavailable because the event deadline is not configured. Contact the organizer.",
    REGISTRATION_CLOSED: "The registration deadline has passed. Contact the organizer if you think this is incorrect.",
    PARTICIPANT_ACCOUNT_EXISTS: "An EVENTOPS account already uses these details. Sign in with your existing participant account or contact the organizer for safe account linking. Your account and role were not changed.",
    PARTICIPANT_ALREADY_REGISTERED: "A participant registration for this event already exists. Sign in to your participant account or contact the organizer for help.",
    REGISTRATION_CONFLICT: "We could not complete registration because of a data conflict. Retry once; contact the organizer if it continues.",
    EMAIL_DELIVERY_UNAVAILABLE: "The verification email could not be sent. No account or event membership was changed. Please retry later.",
    VERIFICATION_CODE_INVALID: "That code is incorrect or has already been used. Check the email and try again.",
    VERIFICATION_CODE_EXPIRED: "That code has expired. Request a new verification code.",
    VERIFICATION_CODE_LOCKED: "Too many incorrect codes were entered. Request a new code.",
    ACCOUNT_NOT_ELIGIBLE: "This account cannot be linked through participant registration. Contact the event organizer if you need help.",
  };
  if (apiError.code && messages[apiError.code]) {
    return {
      message: messages[apiError.code],
      showExistingLogin: ["PARTICIPANT_ACCOUNT_EXISTS", "PARTICIPANT_ALREADY_REGISTERED"].includes(apiError.code),
    };
  }
  if (apiError.status === 503) {
    return { message: messages.EMAIL_DELIVERY_UNAVAILABLE, showExistingLogin: false };
  }
  if (apiError.status === 429) {
    return { message: "Too many registration attempts. Please wait before trying again.", showExistingLogin: false };
  }
  return {
    message: "Registration could not be completed. Check the event link and your details, then try again. If the problem continues, contact the event organizer.",
    showExistingLogin: false,
  };
}

export default function EventRegistrationPage() {
  const router = useRouter();
  const params = useSearchParams();
  const eventId = (params.get("eventId") || "").trim();
  const { currentUser, setCurrentEvent } = useAppStore();
  const [event, setEvent] = useState<EventItem | null>(null);
  const [loading, setLoading] = useState(true);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [registrationKind, setRegistrationKind] = useState<"INDIVIDUAL" | "TEAM">("INDIVIDUAL");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [organizationOrSchool, setOrganizationOrSchool] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [showExistingLogin, setShowExistingLogin] = useState(false);
  const [registration, setRegistration] = useState<PublicRegistrationResult | null>(null);
  const [verification, setVerification] = useState<VerificationChallenge | null>(null);
  const [otp, setOtp] = useState("");
  const [verifying, setVerifying] = useState(false);

  useEffect(() => {
    let active = true;
    if (!eventId) {
      setFailure({ kind: "not-found", message: "This registration link is missing its event ID. Return to public events or ask the organizer for the current event link." });
      setLoading(false);
      return () => { active = false; };
    }
    eventsApi.getPublicById(eventId).then((loaded) => {
      if (!active) return;
      setEvent(loaded);
      setRegistrationKind(loaded.registrationMode === "TEAM" ? "TEAM" : "INDIVIDUAL");
      setCurrentEvent(loaded);
    }).catch((error: unknown) => {
      if (active) setFailure(classify(error));
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [eventId, setCurrentEvent]);

  const deadline = event?.registrationDeadline ? Date.parse(event.registrationDeadline) : Number.NaN;
  const isPublished = event?.status?.toUpperCase() === "PUBLISHED";
  const hasValidDeadline = Number.isFinite(deadline);
  const registrationOpen = isPublished && hasValidDeadline && deadline > Date.now();

  const registrationClosedMessage = !isPublished
    ? `This event is currently ${event?.status || "unpublished"}. The organizer must publish it before new registration is available.`
    : !event?.registrationDeadline || !hasValidDeadline
      ? "Registration is unavailable because the event does not have a valid registration deadline. Contact the organizer."
      : "The registration deadline has passed. New registration is closed; contact the organizer if you think this is incorrect.";

  const handleRegister = async (formEvent: React.FormEvent) => {
    formEvent.preventDefault();
    if (!eventId || !registrationOpen || busy) return;
    setBusy(true);
    setNotice("");
    setShowExistingLogin(false);
    setFailure(null);
    try {
      if (currentUser?.role?.toUpperCase() === "PARTICIPANT") {
        const result = await authApi.registerForEvent(eventId);
        setRegistration({
          eventId: result.eventId,
          eventName: result.eventName,
          registrationId: result.registrationId,
          status: result.status,
          emailStatus: "existing",
          message: "Your registration is saved using your existing participant account. Continue using your existing login details.",
        });
      } else {
        const result = await authApi.registerForPublicEvent({
          eventId,
          name,
          email,
          phone,
          organizationOrSchool,
        });
        setVerification({ challengeId: result.challengeId, expiresInSeconds: result.expiresInSeconds });
        setOtp("");
        setNotice(result.message);
      }
    } catch (error) {
      const mapped = registrationErrorMessage(error);
      setNotice(mapped.message);
      setShowExistingLogin(mapped.showExistingLogin);
    } finally {
      setBusy(false);
    }
  };

  const handleVerify = async (formEvent: React.FormEvent) => {
    formEvent.preventDefault();
    if (!verification || !eventId || otp.length !== 6 || verifying) return;
    setVerifying(true);
    setNotice("");
    try {
      const result = await authApi.verifyPublicEventRegistration({
        challengeId: verification.challengeId,
        eventId,
        email,
        code: otp,
      });
      setRegistration(result);
      setVerification(null);
      setOtp("");
    } catch (error) {
      const mapped = registrationErrorMessage(error);
      setNotice(mapped.message);
    } finally {
      setVerifying(false);
    }
  };

  const handleResend = async () => {
    if (!eventId || !verification || busy) return;
    setBusy(true);
    setNotice("");
    try {
      const result = await authApi.registerForPublicEvent({ eventId, name, email, phone, organizationOrSchool });
      setVerification({ challengeId: result.challengeId, expiresInSeconds: result.expiresInSeconds });
      setOtp("");
      setNotice("A new six-digit code has been sent if this email is eligible for registration.");
    } catch (error) {
      const mapped = registrationErrorMessage(error);
      setNotice(mapped.message);
    } finally {
      setBusy(false);
    }
  };

  if (loading) return <main className="flex min-h-screen items-center justify-center bg-slate-950 p-6 text-slate-100"><LoaderCircle className="mr-3 h-5 w-5 animate-spin text-indigo-300" />Loading event registration…</main>;

  return (
    <main className="min-h-screen bg-slate-950 px-4 py-10 text-slate-100">
      <div className="mx-auto max-w-xl space-y-6">
        <header className="rounded-3xl border border-slate-800 bg-slate-900/80 p-6">
          <p className="text-xs font-mono uppercase tracking-widest text-indigo-300">EVENTOPS 2026 · Participant registration</p>
          <h1 className="mt-2 text-2xl font-bold text-white">{event?.name || (failure?.kind === "not-found" ? "Event not found" : "Event unavailable")}</h1>
          {event && <p className="mt-2 font-mono text-xs text-slate-500">Event ID: {event.id}</p>}
        </header>

        {failure && <section role="alert" className="rounded-2xl border border-rose-500/30 bg-rose-500/10 p-4"><div className="flex gap-2"><CircleAlert className="h-5 w-5 shrink-0 text-rose-300" /><p className="text-sm text-rose-200">{failure.message}</p></div></section>}
        {notice && <p role="alert" className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-200">{notice}</p>}

        {registration ? (
          <section role="status" className="space-y-4 rounded-3xl border border-emerald-500/30 bg-slate-900/80 p-6">
            <div className="flex items-start gap-3"><CheckCircle2 className="mt-0.5 h-6 w-6 shrink-0 text-emerald-300" /><div><h2 className="text-lg font-semibold text-white">Registration successful</h2><p className="mt-2 text-sm leading-6 text-slate-300">{registration.emailStatus === "existing" ? `Your existing participant account is now linked to ${registration.eventName}.` : `Your participant space for ${registration.eventName} has been created.`}</p></div></div>
            <div className="rounded-xl border border-slate-800 bg-slate-950 p-3"><p className="text-xs text-slate-500">Registration reference</p><p className="mt-1 break-all font-mono text-sm text-slate-200">{registration.registrationId}</p></div>
            <div className="flex gap-3 rounded-xl border border-sky-500/20 bg-sky-500/5 p-3"><Mail className="h-5 w-5 shrink-0 text-sky-300" /><div><p className="text-sm font-semibold text-white">{registration.emailStatus === "existing" ? "Existing participant account" : "Login details"}</p><p className="mt-1 text-sm leading-6 text-slate-300">{registration.message}{registration.emailStatus === "sent" ? " Check your inbox and spam/junk folder for the EVENTOPS email." : ""}</p></div></div>
            {registrationKind === "TEAM" ? (
              <Button type="button" variant="primary" onClick={() => {
                const teamPath = `/events/register/team?eventId=${encodeURIComponent(eventId)}`;
                if (currentUser?.role?.toUpperCase() === "PARTICIPANT") router.push(teamPath);
                else router.push(`/participant/login?eventId=${encodeURIComponent(eventId)}&returnTo=${encodeURIComponent(teamPath)}`);
              }}>Continue to team roster <ArrowRight className="ml-2 h-4 w-4" /></Button>
            ) : (
              <Button type="button" variant="primary" onClick={() => router.push(`/participant/login?eventId=${encodeURIComponent(eventId)}`)}>Go to participant login <ArrowRight className="ml-2 h-4 w-4" /></Button>
            )}
            <Button type="button" variant="outline" onClick={() => router.push(`/events/portal?eventId=${encodeURIComponent(eventId)}`)}><ArrowLeft className="mr-2 h-4 w-4" />Event portal</Button>
          </section>
        ) : (
          <section className="space-y-5 rounded-3xl border border-slate-800 bg-slate-900/80 p-6">
            <div><h2 className="font-semibold text-white">Register for this event</h2><p className="mt-1 text-sm leading-6 text-slate-400">Verify your email with a six-digit code. New participants receive login details after verification; an existing participant account is linked without changing its password or profile.</p></div>
            {event?.registrationMode === "BOTH" && (
              <div className="grid gap-3 sm:grid-cols-2">
                <button type="button" onClick={() => setRegistrationKind("INDIVIDUAL")} className={`rounded-xl border p-3 text-left ${registrationKind === "INDIVIDUAL" ? "border-indigo-400 bg-indigo-500/10" : "border-slate-700"}`}>
                  <span className="block font-semibold text-white">Individual</span><span className="mt-1 block text-xs text-slate-400">Register as one participant</span>
                </button>
                <button type="button" onClick={() => setRegistrationKind("TEAM")} className={`rounded-xl border p-3 text-left ${registrationKind === "TEAM" ? "border-indigo-400 bg-indigo-500/10" : "border-slate-700"}`}>
                  <span className="block font-semibold text-white">Team</span><span className="mt-1 block text-xs text-slate-400">Register as captain and submit a roster</span>
                </button>
              </div>
            )}
            {event?.registrationMode === "TEAM" && <p className="rounded-xl border border-indigo-500/20 bg-indigo-500/5 p-3 text-sm text-indigo-200">Team registration is required. You will submit your roster after verifying your email and signing in.</p>}
            {!registrationOpen && <p className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-200">{registrationClosedMessage}</p>}
            {verification ? (
              <div className="space-y-4">
                <div className="rounded-xl border border-sky-500/20 bg-sky-500/5 p-4">
                  <p className="text-sm font-semibold text-white">Check your email</p>
                  <p className="mt-1 text-sm leading-6 text-slate-300">Enter the six-digit code sent to {email}. It expires in {Math.round(verification.expiresInSeconds / 60)} minutes. No account or event membership is changed until the code is verified.</p>
                </div>
                <form onSubmit={handleVerify} className="space-y-4">
                  <Input label="Six-digit verification code" type="text" inputMode="numeric" pattern="[0-9]{6}" autoComplete="one-time-code" maxLength={6} value={otp} onChange={(event) => setOtp(event.target.value.replace(/\D/g, "").slice(0, 6))} required />
                  <Button type="submit" variant="primary" disabled={verifying || otp.length !== 6} isLoading={verifying}>
                    Verify email and complete registration <ArrowRight className="ml-2 h-4 w-4" />
                  </Button>
                  <Button type="button" variant="outline" disabled={busy} isLoading={busy} onClick={handleResend}>Resend code</Button>
                  <Button type="button" variant="outline" onClick={() => { setVerification(null); setOtp(""); setNotice(""); }}>Change registration details</Button>
                </form>
              </div>
            ) : registrationOpen && (
              <form onSubmit={handleRegister} className="space-y-4">
                <Input label="Full name" type="text" autoComplete="name" value={name} onChange={(event) => setName(event.target.value)} minLength={2} maxLength={255} required />
                <Input label="Participant email" type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} required />
                <Input label="Phone (optional)" type="tel" autoComplete="tel" value={phone} onChange={(event) => setPhone(event.target.value)} maxLength={50} />
                <Input label="College / organization (optional)" type="text" autoComplete="organization" value={organizationOrSchool} onChange={(event) => setOrganizationOrSchool(event.target.value)} maxLength={100} />
                <Button type="submit" variant="primary" disabled={busy} isLoading={busy}>
                  {busy ? "Sending verification code…" : "Register for this event"}
                  <ArrowRight className="ml-2 h-4 w-4" />
                </Button>
              </form>
            )}
            {showExistingLogin && <Button type="button" variant="outline" onClick={() => router.push(`/participant/login?eventId=${encodeURIComponent(eventId)}&email=${encodeURIComponent(email.trim().toLowerCase())}`)}>Sign in to existing participant account <ArrowRight className="ml-2 h-4 w-4" /></Button>}
            <div className="border-t border-slate-800 pt-4"><Button type="button" variant="outline" onClick={() => router.push(`/events/portal?eventId=${encodeURIComponent(eventId)}`)}><ArrowLeft className="mr-2 h-4 w-4" />Event portal</Button></div>
            <p className="text-xs leading-5 text-slate-500">Email ownership is verified before account or membership changes. Existing participant passwords and profiles are preserved; privileged roles cannot be linked through public registration.</p>
          </section>
        )}
      </div>
    </main>
  );
}
