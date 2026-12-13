import React, { useCallback, useState } from 'react';
import { FlatList, RefreshControl, Text, TouchableOpacity } from 'react-native';
import { useFocusEffect, useRouter } from 'expo-router';
import { api } from '../../services/api';
import { Screen, Title, Dim, Err, C } from '../../components/ui';

export default function Tasks() {
  const router = useRouter();
  const [tasks, setTasks] = useState<any[]>([]);
  const [error, setError] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const load = useCallback(async () => {
    try { const b = await api.listTasks(); setTasks(b?.tasks || b || []); setError(''); }
    catch (e: any) { setError(e?.message || 'Could not load tasks'); }
  }, []);
  useFocusEffect(useCallback(() => { load(); }, [load]));
  return (<Screen>
    <Title>All analyses</Title><Err msg={error} />
    <FlatList data={tasks} keyExtractor={(t: any) => String(t.id)}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={async () => { setRefreshing(true); await load(); setRefreshing(false); }} />}
      ListEmptyComponent={<Dim>No analyses yet.</Dim>}
      renderItem={({ item }: any) => (
        <TouchableOpacity onPress={() => router.push(`/analysis/${item.id}` as any)}
          style={{ backgroundColor: C.panel, borderColor: C.border, borderWidth: 1, borderRadius: 12, padding: 14, marginBottom: 10 }}>
          <Text style={{ color: C.text, fontWeight: '600' }}>{item.platform}/{item.profile_id}</Text>
          <Text style={{ color: C.dim }}>{item.status} · {item.progress ?? 0}%{item.message ? ` · ${item.message}` : ''}</Text>
          {!!item.error && <Text style={{ color: '#fda4af', marginTop: 4 }}>{item.error}</Text>}
        </TouchableOpacity>)} />
  </Screen>);
}
