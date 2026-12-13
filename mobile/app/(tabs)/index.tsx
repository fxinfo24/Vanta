import React, { useCallback, useEffect, useState } from 'react';
import { FlatList, Text, TouchableOpacity, View, RefreshControl } from 'react-native';
import { useFocusEffect, useRouter } from 'expo-router';
import { api, storedToken } from '../../services/api';
import { Screen, Title, Dim, Btn, C } from '../../components/ui';

export default function Home() {
  const router = useRouter();
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [tasks, setTasks] = useState<any[]>([]);
  const [error, setError] = useState('');
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async () => {
    try {
      const token = await storedToken();
      setAuthed(!!token);
      if (!token) return;
      const body = await api.listTasks();
      setTasks(body?.tasks || body || []);
      setError('');
    } catch (e: any) { setError(e?.message || 'Could not load tasks'); }
  }, []);

  useFocusEffect(useCallback(() => { load(); }, [load]));

  if (authed === false) {
    return (<Screen>
      <Title>Vanta</Title>
      <Dim>Social profile intelligence. Sign in to run analyses.</Dim>
      <Btn label="Sign in" onPress={() => router.replace('/auth/login' as any)} />
      <Btn ghost label="Create account" onPress={() => router.replace('/auth/register' as any)} />
    </Screen>);
  }
  return (
    <Screen>
      <Title>Recent analyses</Title><ErrMsg msg={error} />
      <FlatList data={tasks} keyExtractor={(t: any) => String(t.id)}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={async () => { setRefreshing(true); await load(); setRefreshing(false); }} />}
        ListEmptyComponent={<Dim>{authed ? 'No analyses yet. Use the Analyze tab.' : 'Loading…'}</Dim>}
        renderItem={({ item }: any) => (
          <TouchableOpacity onPress={() => router.push(`/analysis/${item.id}` as any)}
            style={{ backgroundColor: C.panel, borderColor: C.border, borderWidth: 1, borderRadius: 12, padding: 14, marginBottom: 10 }}>
            <Text style={{ color: C.text, fontWeight: '600', fontSize: 16 }}>{item.platform}/{item.profile_id}</Text>
            <Text style={{ color: C.dim, marginTop: 2 }}>{item.status} · {item.progress ?? 0}%</Text>
            {!!item.error && <Text style={{ color: '#fda4af', marginTop: 4 }}>{item.error}</Text>}
          </TouchableOpacity>
        )} />
    </Screen>
  );
}
function ErrMsg({ msg }: { msg?: string }) { return msg ? <Text style={{ color: '#fda4af' }}>{msg}</Text> : null; }
