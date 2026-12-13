// Settings screen: profile, preferences, password change and BYOK keys.
// Split out of App.tsx; behaviour is unchanged.
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiService } from '@/services/api';

interface ByokStatus {
  label: string;
  configured: boolean;
  source: 'user' | 'server' | 'none';
  hint: string;
}

const sourceText = (s: ByokStatus) =>
  s.source === 'user' ? `Your key ${s.hint}` : s.source === 'server' ? 'Using server key' : 'Not set';

export const SettingsView: React.FC = () => {
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  const [profile, setProfile] = useState({ email: '', username: '', first_name: '', last_name: '' });
  const [prefs, setPrefs] = useState({ default_mode: 'deep', preferred_model: '' });
  const [models, setModels] = useState<{ label: string; id: string }[]>([]);
  const [byok, setByok] = useState<Record<string, ByokStatus>>({});
  const [byokInputs, setByokInputs] = useState<Record<string, string>>({});

  const [pw, setPw] = useState({ current: '', next: '', confirm: '' });
  const [pwMsg, setPwMsg] = useState('');
  const [pwErr, setPwErr] = useState('');

  const load = async () => {
    const res = await apiService.getSettings();
    if (!res.success) {
      setErr(res.error || 'Failed to load settings');
      setLoading(false);
      return;
    }
    const d = res.data;
    setProfile({
      email: d.profile?.email || '',
      username: d.profile?.username || '',
      first_name: d.profile?.first_name || '',
      last_name: d.profile?.last_name || '',
    });
    setPrefs({
      default_mode: d.preferences?.default_mode || 'deep',
      preferred_model: d.preferences?.preferred_model || '',
    });
    setModels(d.available_models || []);
    setByok(d.byok || {});
    setLoading(false);
  };

  useEffect(() => { load(); }, []);

  const save = async () => {
    setSaving(true);
    setMsg('');
    setErr('');
    const byokPayload: Record<string, string> = {};
    for (const [provider, value] of Object.entries(byokInputs)) {
      if (value !== '') byokPayload[provider] = value;
    }
    const res = await apiService.saveSettings({
      first_name: profile.first_name || null,
      last_name: profile.last_name || null,
      username: profile.username || null,
      default_mode: prefs.default_mode,
      preferred_model: prefs.preferred_model || null,
      ...(Object.keys(byokPayload).length ? { byok: byokPayload } : {}),
    });
    setSaving(false);
    if (!res.success) {
      setErr(res.error || 'Save failed');
      return;
    }
    const d = res.data;
    setByok(d.byok || {});
    setByokInputs({});
    setMsg('Settings saved.');
  };

  const clearKey = async (provider: string) => {
    setErr('');
    setMsg('');
    const res = await apiService.saveSettings({ byok: { [provider]: '' } });
    if (!res.success) {
      setErr(res.error || 'Failed to remove key');
      return;
    }
    setByok(res.data.byok || {});
    setMsg('Key removed.');
  };

  const changePassword = async () => {
    setPwMsg('');
    setPwErr('');
    if (pw.next !== pw.confirm) {
      setPwErr('New passwords do not match');
      return;
    }
    const res = await apiService.changePassword(pw.current, pw.next);
    if (!res.success) {
      setPwErr(res.error || 'Password change failed');
      return;
    }
    setPw({ current: '', next: '', confirm: '' });
    setPwMsg('Password updated.');
  };

  if (loading) return <div className="text-white/60">Loading settings…</div>;

  const inputCls =
    'w-full rounded-xl bg-black/30 border border-white/10 px-4 py-2.5 text-sm text-white placeholder-white/40 outline-none focus:border-primary-500/60 focus:ring-1 focus:ring-primary-500/40';
  const labelCls = 'block text-xs font-medium text-white/60 mb-1.5 uppercase tracking-wide';
  const sectionCls = 'glass-panel rounded-2xl p-6 space-y-4';
  const h2Cls = 'text-lg font-semibold text-white';

  return (
    <div className="max-w-3xl mx-auto space-y-6">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-bold font-display tracking-tight">Settings</h1>
        <Link to="/dashboard" className="text-sm text-primary-300 hover:text-primary-200">Back to Dashboard</Link>
      </div>

      {err && <div className="rounded-xl bg-red-500/10 border border-red-500/30 text-red-200 text-sm px-4 py-2.5">{err}</div>}
      {msg && <div className="rounded-xl bg-green-500/10 border border-green-500/30 text-green-200 text-sm px-4 py-2.5">{msg}</div>}

      {/* Profile */}
      <section className={sectionCls}>
        <h2 className={h2Cls}>Profile</h2>
        <div>
          <label className={labelCls}>Email</label>
          <input type="email" value={profile.email} disabled className={`${inputCls} opacity-50`} />
        </div>
        <div className="grid sm:grid-cols-2 gap-4">
          <div>
            <label className={labelCls}>First name</label>
            <input value={profile.first_name} onChange={(e) => setProfile({ ...profile, first_name: e.target.value })} className={inputCls} />
          </div>
          <div>
            <label className={labelCls}>Last name</label>
            <input value={profile.last_name} onChange={(e) => setProfile({ ...profile, last_name: e.target.value })} className={inputCls} />
          </div>
        </div>
        <div>
          <label className={labelCls}>Username</label>
          <input value={profile.username} onChange={(e) => setProfile({ ...profile, username: e.target.value })} className={inputCls} />
        </div>
      </section>

      {/* Preferences */}
      <section className={sectionCls}>
        <h2 className={h2Cls}>Preferences</h2>
        <div className="grid sm:grid-cols-2 gap-4">
          <div>
            <label className={labelCls}>Default analysis mode</label>
            <select
              value={prefs.default_mode}
              onChange={(e) => setPrefs({ ...prefs, default_mode: e.target.value })}
              className={inputCls}
            >
              <option value="quick">Quick scan</option>
              <option value="deep">Deep dossier</option>
            </select>
          </div>
          <div>
            <label className={labelCls}>Preferred LLM model</label>
            <select
              value={prefs.preferred_model}
              onChange={(e) => setPrefs({ ...prefs, preferred_model: e.target.value })}
              className={inputCls}
            >
              <option value="">Server default</option>
              {models.map((m) => (
                <option key={m.id} value={m.id}>{m.label} — {m.id}</option>
              ))}
            </select>
          </div>
        </div>
      </section>

      {/* BYOK */}
      <section className={sectionCls}>
        <h2 className={h2Cls}>API Keys (BYOK)</h2>
        <p className="text-sm text-white/50 -mt-2">
          Use your own API keys for your analyses. Keys are stored encrypted and are never shown again —
          only a masked hint. Leave a field blank to keep the current key. When no key of yours is set,
          the server key is used.
        </p>
        <div className="space-y-4">
          {Object.entries(byok).map(([provider, status]) => (
            <div key={provider} className="flex flex-col sm:flex-row sm:items-center gap-2">
              <div className="sm:w-56 shrink-0">
                <div className="text-sm text-white/85">{status.label}</div>
                <div className={`text-xs ${status.source === 'user' ? 'text-green-300' : status.source === 'server' ? 'text-primary-200' : 'text-amber-300'}`}>
                  {sourceText(status)}
                </div>
              </div>
              <input
                type="password"
                placeholder={status.source === 'user' ? 'Enter a new key to replace' : 'Enter your API key'}
                value={byokInputs[provider] || ''}
                onChange={(e) => setByokInputs({ ...byokInputs, [provider]: e.target.value })}
                className={inputCls}
                autoComplete="off"
              />
              {status.source === 'user' && (
                <button
                  onClick={() => clearKey(provider)}
                  className="shrink-0 rounded-xl border border-red-500/30 text-red-300 px-3 py-2 text-xs hover:bg-red-500/10 transition-colors"
                >
                  Remove
                </button>
              )}
            </div>
          ))}
        </div>
      </section>

      <button
        onClick={save}
        disabled={saving}
        className="w-full rounded-xl bg-gradient-to-r from-primary-500 to-secondary-500 py-3 text-sm font-semibold text-white hover:opacity-90 disabled:opacity-50 transition-opacity"
      >
        {saving ? 'Saving…' : 'Save settings'}
      </button>

      {/* Security */}
      <section className={sectionCls}>
        <h2 className={h2Cls}>Change password</h2>
        {pwErr && <div className="rounded-xl bg-red-500/10 border border-red-500/30 text-red-200 text-sm px-4 py-2.5">{pwErr}</div>}
        {pwMsg && <div className="rounded-xl bg-green-500/10 border border-green-500/30 text-green-200 text-sm px-4 py-2.5">{pwMsg}</div>}
        <div>
          <label className={labelCls}>Current password</label>
          <input type="password" value={pw.current} onChange={(e) => setPw({ ...pw, current: e.target.value })} className={inputCls} autoComplete="current-password" />
        </div>
        <div className="grid sm:grid-cols-2 gap-4">
          <div>
            <label className={labelCls}>New password</label>
            <input type="password" value={pw.next} onChange={(e) => setPw({ ...pw, next: e.target.value })} className={inputCls} autoComplete="new-password" />
          </div>
          <div>
            <label className={labelCls}>Confirm new password</label>
            <input type="password" value={pw.confirm} onChange={(e) => setPw({ ...pw, confirm: e.target.value })} className={inputCls} autoComplete="new-password" />
          </div>
        </div>
        <button
          onClick={changePassword}
          className="rounded-xl border border-white/15 px-5 py-2.5 text-sm font-semibold text-white hover:bg-white/10 transition-colors"
        >
          Update password
        </button>
      </section>
    </div>
  );
};

// ---------------------------------------------------------------------------
