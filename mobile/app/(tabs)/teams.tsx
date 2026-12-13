import React, { useCallback, useState } from 'react';
import { FlatList, Text, TouchableOpacity } from 'react-native';
import { useFocusEffect, useRouter } from 'expo-router';
import { api } from '../../services/api';
import { Screen, Title, Dim, Err, Btn, Field, C } from '../../components/ui';

export default function Teams() {
  const router = useRouter();
  const [teams, setTeams] = useState<any[]>([]);
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const load = useCallback(async () => {
    try { const b = await api.listTeams(); setTeams(b?.teams || []); setError(''); }
    catch (e: any) { setError(e?.message || 'Could not load teams'); }
  }, []);
  useFocusEffect(useCallback(() => { load(); }, [load]));
  const create = async () => {
    try { await api.createTeam(name.trim()); setName(''); setMessage('Team created'); load(); }
    catch (e: any) { setError(e?.message || 'Could not create team'); }
  };
  return (<Screen>
    <Title>Teams</Title>
    <Dim>Share your runs with your team from the web app or here. Members can read shared runs.</Dim>
    <Err msg={error} />{!!message && <Text style={{ color: '#6ee7b7' }}>{message}</Text>}
    <Field placeholder="Team name" value={name} onChangeText={setName} />
    <Btn label="Create team" disabled={!name.trim()} onPress={create} />
    <FlatList data={teams} keyExtractor={(t: any) => String(t.id)}
      ListEmptyComponent={<Dim>No teams yet.</Dim>}
      renderItem={({ item }: any) => (
        <TouchableOpacity onPress={() => setMessage(`${item.name}: ${item.role}. Open the web app to invite or share runs.`)}
          style={{ backgroundColor: C.panel, borderColor: C.border, borderWidth: 1, borderRadius: 12, padding: 14, marginBottom: 10 }}>
          <Text style={{ color: C.text, fontWeight: '600', fontSize: 16 }}>{item.name}</Text>
          <Text style={{ color: C.dim }}>{item.role} · {item.member_count} member(s)</Text>
        </TouchableOpacity>)} />
  </Screen>);
}
