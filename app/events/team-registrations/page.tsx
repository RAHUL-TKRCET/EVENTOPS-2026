"use client";

import React, { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import { eventsApi } from "@/lib/api/events";
import { teamsApi, type EventParticipantTeamRegistration } from "@/lib/api/teams";
import { Button } from "@/components/ui/Button";
import { ArrowLeft, LoaderCircle, RefreshCw, Users } from "lucide-react";
import type { EventItem } from "@/types";

export default function EventTeamRegistrationsPage() {
  const params = useSearchParams();
  const eventId = (params.get("eventId") || "").trim();
  const [event, setEvent] = useState<EventItem | null>(null);
  const [teams, setTeams] = useState<EventParticipantTeamRegistration[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!eventId) {
      setError("The eventId query parameter is required.");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError("");
    try {
      const [eventData, rosterData] = await Promise.all([
        eventsApi.getById(eventId),
        teamsApi.getEventParticipantRegistrations(eventId),
      ]);
      setEvent(eventData);
      setTeams(rosterData);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Team registrations could not be loaded.");
    } finally {
      setLoading(false);
    }
  }, [eventId]);

  useEffect(() => { void load(); }, [load]);

  if (loading) return <main className="flex min-h-[50vh] items-center justify-center gap-3 text-slate-300"><LoaderCircle className="h-5 w-5 animate-spin text-indigo-300" />Loading participant team registrations…</main>;

  return (
    <main className="mx-auto max-w-6xl space-y-6 p-4 sm:p-6">
      <header className="flex flex-col justify-between gap-4 sm:flex-row sm:items-start">
        <div>
          <Link href={`/events/detail?eventId=${encodeURIComponent(eventId)}`} className="inline-flex items-center gap-2 text-sm text-indigo-300 hover:underline"><ArrowLeft className="h-4 w-4" />Back to event</Link>
          <p className="mt-4 text-xs font-mono uppercase tracking-widest text-indigo-300">Event administration</p>
          <h1 className="mt-2 text-2xl font-bold text-white">Participant team registrations</h1>
          <p className="mt-1 text-sm text-slate-400">{event?.name || "Selected event"} · Captain-submitted rosters and independent member verification</p>
        </div>
        <Button variant="outline" onClick={() => void load()} leftIcon={<RefreshCw className="h-4 w-4" />}>Refresh</Button>
      </header>

      {error && <section role="alert" className="rounded-2xl border border-rose-500/30 bg-rose-500/10 p-5 text-sm text-rose-200"><h2 className="font-semibold">Unable to load rosters</h2><p className="mt-2">{error}</p><p className="mt-2 text-xs text-rose-200/80">Access is limited to the event owner, organization administrators for the owning organization, and authorized platform administrators.</p></section>}

      {!error && teams.length === 0 && <section className="rounded-2xl border border-dashed border-slate-700 bg-slate-900/60 p-10 text-center"><Users className="mx-auto h-8 w-8 text-slate-500" /><h2 className="mt-3 font-semibold text-white">No participant team rosters yet</h2><p className="mt-2 text-sm text-slate-400">Captain-submitted teams will appear here after registration.</p></section>}

      {!error && teams.length > 0 && <section className="grid gap-4 lg:grid-cols-2">
        {teams.map((team) => <article key={team.id} className="space-y-4 rounded-2xl border border-slate-800 bg-slate-900/80 p-5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div><h2 className="text-lg font-semibold text-white">{team.name}</h2><p className="mt-1 text-xs text-slate-500">Registration: {team.id}</p></div>
            <span className={`rounded-full border px-2.5 py-1 text-xs font-semibold ${team.status === "ACTIVE" ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300" : "border-amber-500/30 bg-amber-500/10 text-amber-200"}`}>{team.status}</span>
          </div>
          <div className="grid grid-cols-3 gap-2 text-center">
            <div className="rounded-xl bg-slate-950 p-3"><p className="text-xl font-bold text-white">{team.totalMembers}</p><p className="text-[10px] text-slate-500">Total</p></div>
            <div className="rounded-xl bg-slate-950 p-3"><p className="text-xl font-bold text-emerald-300">{team.verifiedMembers}</p><p className="text-[10px] text-slate-500">Verified</p></div>
            <div className="rounded-xl bg-slate-950 p-3"><p className="text-xl font-bold text-amber-200">{team.pendingMembers}</p><p className="text-[10px] text-slate-500">Pending</p></div>
          </div>
          <div className="space-y-2">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Submitted roster</h3>
            {team.roster.map((member) => <div key={member.id} className="flex flex-col justify-between gap-1 rounded-xl border border-slate-800 bg-slate-950/70 p-3 sm:flex-row sm:items-center">
              <div className="min-w-0"><p className="truncate text-sm font-medium text-white">{member.name}</p><p className="truncate text-xs text-slate-500">{member.email}</p></div>
              <span className={member.status === "VERIFIED" ? "text-xs font-semibold text-emerald-300" : "text-xs font-semibold text-amber-200"}>{member.status}</span>
            </div>)}
          </div>
        </article>)}
      </section>}
    </main>
  );
}
