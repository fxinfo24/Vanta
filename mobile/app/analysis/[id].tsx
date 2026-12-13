import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ScrollView, Text, View } from 'react-native';
import { useLocalSearchParams } from 'expo-router';
import { api } from '../../services/api';
import { Screen, Title, Dim, Err, Btn, C } from '../../components/ui';

export default function AnalysisDetail() {
  const { id: rawId } = useLocalSearchParams<{ id: string }>();
  const id = rawId || '';
  const [task, setTask] = useState<any>(null);
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const timer = useRef<any>(null);

  const load = useCallback(async () => {
    try {
      const t = await api.getTask(id);
      setTask(t);
      if ((t.status || '').toLowerCase() === 'completed') {
        try { setResult(await api.getResults(id)); } catch { setResult(null); }
      }
      setError('');
    } catch (e: any) { setError(e?.message || 'Could not load this analysis'); }
  }, [id]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    const running = task && ['pending', 'processing'].includes(String(task.status).toLowerCase());
    if (running) timer.current = setInterval(load, 5000);
    return () => { if (timer.current) clearInterval(timer.current); };
  }, [task?.status, load]);

  const act = async (fn: () => Promise<any>) => {
    setBusy(true);
    try { await fn(); await load(); } catch (e: any) { setError(e?.message || 'Action failed'); }
    finally { setBusy(false); }
  };

  const profile = result?.profile || result?.profile_info || {};
  const lines: string[] = [];
  if (profile.username) lines.push(`@${profile.username}`);
  if (profile.display_name) lines.push(profile.display_name);
  if (profile.follower_count != null) lines.push(`${profile.follower_count} followers`);
  if (profile.posts_count != null) lines.push(`${profile.posts_count} posts`);

  return (<Screen><ScrollView contentContainerStyle={{ gap: 10 }}>
    <Title>{task ? `${task.platform}/${task.profile_id}` : 'Analysis'}</Title>
    <Err msg={error} />
    {!task && <Dim>Loading…</Dim>}
    {!!task && <>
      <Text style={{ color: C.text }}>Status: {task.status}</Text>
      <Text style={{ color: C.dim }}>Progress: {task.progress ?? 0}%{task.message ? ` · ${task.message}` : ''}</Text>
      {!!task.error && <Text style={{ color: '#fda4af' }}>{task.error}</Text>}
      {!!result && <View style={{ backgroundColor: C.panel, borderColor: C.border, borderWidth: 1, borderRadius: 12, padding: 14, gap: 6 }}>
        <Text style={{ color: C.text, fontWeight: '700' }}>Report</Text>
        {lines.map((l, i) => <Text key={i} style={{ color: C.dim }}>{l}</Text>)}
        <Text style={{ color: C.dim }}>Full detail is available in the web app. This screen shows the subject summary only.</Text>
      </View>}
      {['failed', 'cancelled'].includes(String(task.status).toLowerCase()) && (
        <Btn label={busy ? 'Working…' : 'Retry'} disabled={busy} onPress={() => act(() => api.retry(id))} />)}
      {['pending', 'processing'].includes(String(task.status).toLowerCase()) && (
        <Btn ghost label={busy ? 'Working…' : 'Cancel run'} disabled={busy} onPress={() => act(() => api.cancel(id))} />)}
    </>}
  </ScrollView></Screen>);
}
