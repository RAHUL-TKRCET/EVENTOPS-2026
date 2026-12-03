"use client";

import React, { useEffect, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { eventsApi } from "@/lib/api/events";
import { teamsApi } from "@/lib/api/teams";
import { authApi } from "@/lib/api/auth";
import { EventItem, User } from "@/types";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { ArrowLeft, ArrowRight, LoaderCircle, Users, Copy, CheckCircle2 } from "lucide-react";

type RosterRow = { name: string; email: string };

export default function ParticipantTeamRegistrationPage() {
  const router = useRouter();
  const params = useSearchParams();
  const eventId = (params.get("eventId") || "").trim();
  const [event, setEvent] = useState<EventItem | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [teamName, setTeamName] = useState("");
  const [members, setMembers] = useState<RosterRow[]>([{ name: "", email: "" }]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<Awaited<ReturnType<typeof teamsApi.createParticipantRegistration>> | null>(null);
  const [copiedId, setCopiedId] = useState("");

  useEffect(() => {
    let active = true;
    if (!eventId) {
      setError("The event link is missing its event ID.");
      setLoading(false);
      return () => { active = false; };
    }
    Promise.all([eventsApi.getPublicById(eventId), authApi.getMe()])
      .then(([loadedEvent, current]) => {
        if (!active) return;
        if (current.role !== "PARTICIPANT") {
          router.replace(`/participant/login?eventId=${encodeURIComponent(eventId)}&returnTo=${encodeURIComponent(`/events/register/team?eventId=${eventId}`)}`);
          return;
        }
        setEvent(loadedEvent);
        setUser(current);
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : "Unable to load team registration.");
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [eventId, router]);

  const minMembers = Math.max(0, (event?.minTeamSize || 1) - 1);
  const maxMembers = Math.max(0, (event?.maxTeamSize || 5) - 1);
  const canAdd = members.length < maxMembers;

  const updateMember = (index: number, key: keyof RosterRow, value: string) => {
    setMembers((current) => current.map((row, i) => i === index ? { ...row, [key]: value } : row));
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!eventId || !event || !user || busy) return;
    setBusy(true);
    setError("");
    try {
      const cleanMembers = members
        .filter((row) => row.name.trim() || row.email.trim())
        .map((row) => ({ name: row.name.trim(), email: row.email.trim().toLowerCase() }));
      if (cleanMembers.length < minMembers || cleanMembers.length > maxMembers) {
        throw new Error(`Add between ${minMembers} and ${maxMembers} other member(s). Team size includes you as captain.`);
      }
      if (cleanMembers.some((row) => !row.name || !row.email)) {
        throw new Error("Complete both name and email for every roster member.");
      }
      setResult(await teamsApi.createParticipantRegistration({ eventId, name: teamName.trim(), members: cleanMembers }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Team registration could not be submitted.");
    } finally {
      setBusy(false);
    }
  };

  if (loading) return <main className="min-h-screen flex items-center justify-center bg-slate-950 text-slate-100"><LoaderCircle className="mr-2 h-5 w-5 animate-spin" />Loading team registration…</main>;

  return (
    <main className="min-h-screen bg-slate-950 px-4 py-10 text-slate-100">
      <section className="mx-auto max-w-2xl space-y-6">
        <header className="rounded-3xl border border-slate-800 bg-slate-900 p-6">
          <p className="text-xs font-mono uppercase tracking-widest text-indigo-300">EVENTOPS · Team registration</p>
          <h1 className="mt-2 text-2xl font-bold">{event?.name || "Team registration"}</h1>
          <p className="mt-2 text-sm text-slate-400">The captain is already verified. Other members remain pending until they claim their own entry and verify their email.</p>
        </header>

        {error && <p role="alert" className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-sm text-rose-200">{error}</p>}

        {result ? (
          <section className="space-y-4 rounded-3xl border border-emerald-500/30 bg-slate-900 p-6">
            <CheckCircle2 className="h-7 w-7 text-emerald-300" />
            <h2 className="text-xl font-semibold">Team roster submitted</h2>
            <p className="text-sm text-slate-300">Your team is {result.status.toLowerCase()}. Each pending member must use their own claim link and verify their email before receiving participant access.</p>
            <p className="font-mono text-xs text-slate-500">Team reference: {result.id}</p>
            <div className="space-y-3">
              {result.roster.map((row) => {
                const claimUrl = `${window.location.origin}/events/register/claim?rosterEntryId=${encodeURIComponent(row.id)}`;
                return (
                  <div key={row.id} className="flex flex-col gap-2 rounded-xl border border-slate-800 p-3 sm:flex-row sm:items-center sm:justify-between">
                    <div className="min-w-0">
                      <p className="font-medium">{row.name}</p>
                      <p className="break-all text-xs text-slate-400">{row.email}</p>
                      <p className={row.status === "VERIFIED" ? "text-xs text-emerald-300" : "text-xs text-amber-300"}>{row.status}</p>
                    </div>
                    {row.status === "PENDING" && (
                      <Button type="button" variant="outline" onClick={async () => {
                        await navigator.clipboard.writeText(claimUrl);
                        setCopiedId(row.id);
                      }}>
                        {copiedId === row.id ? <CheckCircle2 className="mr-2 h-4 w-4" /> : <Copy className="mr-2 h-4 w-4" />}
                        {copiedId === row.id ? "Copied" : "Copy claim link"}
                      </Button>
                    )}
                  </div>
                );
              })}
            </div>
            <p className="text-xs leading-5 text-slate-500">Share each claim link only with the named member. The member must enter the same email address listed on the roster.</p>
            <Button type="button" variant="outline" onClick={() => router.push(`/participant?eventId=${encodeURIComponent(eventId)}`)}>Back to participant space</Button>
          </section>
        ) : (
          <form onSubmit={submit} className="space-y-5 rounded-3xl border border-slate-800 bg-slate-900 p-6">
            <div className="rounded-xl border border-slate-800 bg-slate-950 p-4">
              <p className="text-xs uppercase tracking-wide text-slate-500">Verified captain</p>
              <p className="mt-1 font-semibold">{user?.name}</p>
              <p className="text-sm text-slate-400">{user?.email}</p>
            </div>
            <Input label="Team name" required minLength={2} maxLength={255} value={teamName} onChange={(e) => setTeamName(e.target.value)} />
            <div className="flex items-center justify-between">
              <div><h2 className="font-semibold">Team members</h2><p className="text-xs text-slate-400">Team size: {event?.minTeamSize}–{event?.maxTeamSize}, including captain</p></div>
              <Users className="h-5 w-5 text-indigo-300" />
            </div>
            {members.map((row, index) => (
              <div key={index} className="grid gap-3 rounded-xl border border-slate-800 p-3 sm:grid-cols-2">
                <Input label={`Member ${index + 1} name`} value={row.name} onChange={(e) => updateMember(index, "name", e.target.value)} />
                <Input label="Member email" type="email" value={row.email} onChange={(e) => updateMember(index, "email", e.target.value)} />
                {members.length > 1 && <button type="button" className="text-left text-xs text-rose-300 sm:col-span-2" onClick={() => setMembers((current) => current.filter((_, i) => i !== index))}>Remove member</button>}
              </div>
            ))}
            <div className="flex flex-wrap gap-3">
              <Button type="button" variant="outline" disabled={!canAdd} onClick={() => setMembers((current) => [...current, { name: "", email: "" }])}>Add member</Button>
              <Button type="submit" variant="primary" isLoading={busy} disabled={busy || !teamName.trim() || members.length < minMembers}>
                {busy ? "Submitting…" : "Submit team roster"} <ArrowRight className="ml-2 h-4 w-4" />
              </Button>
            </div>
            <p className="text-xs leading-5 text-slate-500">No accounts are created for the other roster members at this stage. They gain access only after claiming their entry and verifying their own email.</p>
            <Button type="button" variant="ghost" onClick={() => router.push(`/events/register?eventId=${encodeURIComponent(eventId)}`)}><ArrowLeft className="mr-2 h-4 w-4" />Back to event registration</Button>
          </form>
        )}
      </section>
    </main>
  );
}
