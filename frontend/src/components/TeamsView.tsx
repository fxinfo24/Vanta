// Teams (enterprise): create a team, invite by email, and share your own
// analysis runs with members. Shared runs are read-only for members; the
// owner keeps full control of their tasks. Billing/whitelabel are NOT here:
// no payment processor or custom-domain check is configured, so this page
// does not pretend otherwise.
import React, { useCallback, useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { apiService } from '@/services/api';

type Team = { id: number; name: string; description?: string | null; role: string; member_count: number };

export const TeamsView: React.FC = () => {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const [teams, setTeams] = useState<Team[]>([]);
  const [selected, setSelected] = useState<any>(null);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [inviteEmail, setInviteEmail] = useState('');
  const [inviteRole, setInviteRole] = useState('member');
  const [shareTaskId, setShareTaskId] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    const res = await apiService.listTeams();
    if (res.success) setTeams(res.data?.teams || []);
  }, []);

  const open = useCallback(async (teamId: number) => {
    const res = await apiService.getTeam(teamId);
    if (res.success) setSelected(res.data);
    else setError(res.error || 'Could not open team');
  }, []);

  useEffect(() => { load(); }, [load]);

  // Invite links land here: ?accept=<token>
  useEffect(() => {
    const token = params.get('accept');
    if (!token) return;
    setParams({}, { replace: true });
    apiService.acceptTeamInvite(token).then((res) => {
      if (res.success) { setMessage('Invitation accepted. Welcome to the team.'); load(); }
      else setError(res.error || 'This invitation is invalid, expired, or already used');
    });
  }, [params, setParams, load]);

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setError(''); setMessage('');
    const res = await apiService.createTeam(name.trim(), description.trim());
    setBusy(false);
    if (res.success) { setName(''); setDescription(''); setMessage('Team created'); load(); }
    else setError(res.error || 'Could not create team');
  };

  const invite = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setError(''); setMessage('');
    const res = await apiService.inviteToTeam(selected.team.id, inviteEmail.trim(), inviteRole);
    setBusy(false);
    if (res.success) { setInviteEmail(''); setMessage(`Invitation sent to ${inviteEmail.trim()}`); }
    else setError(res.error || 'Could not send invitation');
  };

  const share = async (e: React.FormEvent) => {
    e.preventDefault();
    const id = Number(shareTaskId);
    if (!Number.isInteger(id) || id <= 0) { setError('Enter a task number to share'); return; }
    setBusy(true); setError(''); setMessage('');
    const res = await apiService.shareTaskToTeam(selected.team.id, id);
    setBusy(false);
    if (res.success) { setShareTaskId(''); setMessage(`Task ${id} shared with ${selected.team.name}`); open(selected.team.id); }
    else setError(res.error || 'Could not share task');
  };

  const remove = async (userId: number) => {
    const res = await apiService.removeTeamMember(selected.team.id, userId);
    if (res.success) { setMessage('Member removed'); open(selected.team.id); load(); }
    else setError(res.error || 'Could not remove member');
  };

  const canManage = selected && ['owner', 'admin'].includes(selected.my_role);

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 text-white">
      <h1 className="text-2xl font-semibold">Teams</h1>
      <p className="mt-1 text-sm text-white/60">
        Share your analysis runs with your team. Members can read shared runs; only the owner can retry, cancel, or delete them.
      </p>
      {message && <div className="mt-4 rounded-lg bg-emerald-500/15 px-4 py-2 text-sm text-emerald-200">{message}</div>}
      {error && <div className="mt-4 rounded-lg bg-rose-500/15 px-4 py-2 text-sm text-rose-200">{error}</div>}

      <form onSubmit={create} className="mt-6 rounded-2xl bg-black/30 p-4">
        <h2 className="font-medium">Create a team</h2>
        <div className="mt-3 flex flex-col gap-2 sm:flex-row">
          <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={100}
            placeholder="Team name" className="flex-1 rounded-lg bg-white/5 px-3 py-2 text-sm outline-none" />
          <input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={500}
            placeholder="Description (optional)" className="flex-1 rounded-lg bg-white/5 px-3 py-2 text-sm outline-none" />
          <button disabled={busy} className="rounded-lg bg-primary-500 px-4 py-2 text-sm font-medium disabled:opacity-50">Create</button>
        </div>
      </form>

      <div className="mt-6 grid gap-4 md:grid-cols-[280px_1fr]">
        <div className="rounded-2xl bg-black/30 p-4">
          <h2 className="font-medium">Your teams</h2>
          {teams.length === 0 && <p className="mt-2 text-sm text-white/50">No teams yet.</p>}
          {teams.map((t) => (
            <button key={t.id} onClick={() => open(t.id)}
              className={`mt-2 w-full rounded-lg px-3 py-2 text-left text-sm ${selected?.team?.id === t.id ? 'bg-white/10' : 'bg-white/5 hover:bg-white/10'}`}>
              <span className="font-medium">{t.name}</span>
              <span className="block text-xs text-white/50">{t.role} · {t.member_count} member{t.member_count === 1 ? '' : 's'}</span>
            </button>
          ))}
        </div>

        <div className="rounded-2xl bg-black/30 p-4">
          {!selected && <p className="text-sm text-white/50">Pick a team to see members and shared runs.</p>}
          {selected && (
            <>
              <h2 className="font-medium">{selected.team.name} <span className="text-xs text-white/50">({selected.my_role})</span></h2>
              {selected.team.description && <p className="mt-1 text-sm text-white/60">{selected.team.description}</p>}

              <h3 className="mt-5 text-sm font-medium text-white/80">Members</h3>
              {(selected.members || []).map((m: any) => (
                <div key={m.user_id} className="mt-1 flex items-center justify-between rounded-lg bg-white/5 px-3 py-2 text-sm">
                  <span>{m.email || `User ${m.user_id}`} <span className="text-xs text-white/50">· {m.role}</span></span>
                  {canManage && m.role !== 'owner' && (
                    <button onClick={() => remove(m.user_id)} className="text-xs text-rose-300 hover:text-rose-200">Remove</button>
                  )}
                </div>
              ))}

              {canManage && (
                <form onSubmit={invite} className="mt-4 flex flex-col gap-2 sm:flex-row">
                  <input type="email" value={inviteEmail} onChange={(e) => setInviteEmail(e.target.value)} required
                    placeholder="Invite by email" className="flex-1 rounded-lg bg-white/5 px-3 py-2 text-sm outline-none" />
                  <select value={inviteRole} onChange={(e) => setInviteRole(e.target.value)}
                    className="rounded-lg bg-white/5 px-3 py-2 text-sm outline-none">
                    <option value="member">Member</option>
                    <option value="admin">Admin</option>
                  </select>
                  <button disabled={busy} className="rounded-lg bg-primary-500 px-4 py-2 text-sm font-medium disabled:opacity-50">Invite</button>
                </form>
              )}

              <h3 className="mt-5 text-sm font-medium text-white/80">Shared runs</h3>
              {(selected.tasks || []).length === 0 && <p className="mt-1 text-sm text-white/50">Nothing shared yet.</p>}
              {(selected.tasks || []).map((t: any) => (
                <button key={t.id} onClick={() => navigate(`/tasks/${t.id}`)}
                  className="mt-1 flex w-full items-center justify-between rounded-lg bg-white/5 px-3 py-2 text-left text-sm hover:bg-white/10">
                  <span>{t.platform}/{t.profile_id}</span>
                  <span className="text-xs text-white/50">{t.status}</span>
                </button>
              ))}

              <form onSubmit={share} className="mt-4 flex flex-col gap-2 sm:flex-row">
                <input value={shareTaskId} onChange={(e) => setShareTaskId(e.target.value)} inputMode="numeric"
                  placeholder="Your task number to share" className="flex-1 rounded-lg bg-white/5 px-3 py-2 text-sm outline-none" />
                <button disabled={busy} className="rounded-lg bg-primary-500 px-4 py-2 text-sm font-medium disabled:opacity-50">Share task</button>
              </form>
              <p className="mt-2 text-xs text-white/40">Find task numbers on the Tasks page. Only your own runs can be shared.</p>
            </>
          )}
        </div>
      </div>
    </div>
  );
};

export default TeamsView;
