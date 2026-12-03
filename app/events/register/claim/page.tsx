"use client";

import React, { useState } from "react";
import { useSearchParams } from "next/navigation";
import { teamsApi } from "@/lib/api/teams";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { ArrowRight, CheckCircle2, LoaderCircle, Mail } from "lucide-react";

export default function TeamRosterClaimPage() {
  const params = useSearchParams();
  const rosterEntryId = (params.get("rosterEntryId") || "").trim();
  const [email, setEmail] = useState("");
  const [challengeId, setChallengeId] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [verified, setVerified] = useState(false);

  const requestCode = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!rosterEntryId || busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await teamsApi.startRosterClaim({ rosterEntryId, email });
      setChallengeId(result.challengeId);
      setNotice(result.message);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to request a verification code.");
    } finally { setBusy(false); }
  };

  const verify = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!challengeId || code.length !== 6 || busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await teamsApi.verifyRosterClaim({ challengeId, rosterEntryId, email, code });
      setVerified(true);
      setNotice(result.emailStatus === "sent" ? "Your participant login details have been sent to your email." : result.message);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The verification code could not be accepted.");
    } finally { setBusy(false); }
  };

  return (
    <main className="min-h-screen bg-slate-950 px-4 py-10 text-slate-100 flex items-center justify-center">
      <section className="w-full max-w-lg space-y-5 rounded-3xl border border-slate-800 bg-slate-900 p-6">
        <header>
          <p className="text-xs font-mono uppercase tracking-widest text-indigo-300">EVENTOPS · Team member claim</p>
          <h1 className="mt-2 text-2xl font-bold">Claim your team entry</h1>
          <p className="mt-2 text-sm leading-6 text-slate-400">Enter the email address your captain used for your roster entry. You must verify it yourself before an account or event membership is created.</p>
        </header>
        {!rosterEntryId && <p role="alert" className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-sm text-rose-200">This claim link is missing its roster reference. Ask your captain for a new link.</p>}
        {error && <p role="alert" className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-sm text-rose-200">{error}</p>}
        {notice && <p role="status" className="rounded-xl border border-sky-500/20 bg-sky-500/5 p-3 text-sm text-sky-200">{notice}</p>}
        {verified ? (
          <div className="space-y-3"><CheckCircle2 className="h-8 w-8 text-emerald-300" /><p className="font-semibold">Your roster entry is verified.</p><p className="text-sm text-slate-400">Use the login details sent to your email to open your participant space.</p></div>
        ) : (
          <>
            <form onSubmit={requestCode} className="space-y-4">
              <Input label="Your roster email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required disabled={!!challengeId} />
              {!challengeId && <Button type="submit" variant="primary" disabled={busy || !rosterEntryId} isLoading={busy} rightIcon={<Mail className="h-4 w-4" />}>Send verification code</Button>}
            </form>
            {challengeId && <form onSubmit={verify} className="space-y-4">
              <Input label="Six-digit code" inputMode="numeric" autoComplete="one-time-code" maxLength={6} pattern="[0-9]{6}" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))} required />
              <Button type="submit" variant="primary" disabled={busy || code.length !== 6} isLoading={busy} rightIcon={<ArrowRight className="h-4 w-4" />}>Verify and claim entry</Button>
            </form>}
          </>
        )}
      </section>
    </main>
  );
}
