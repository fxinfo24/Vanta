import React, { useCallback, useState } from 'react';
import { Text } from 'react-native';
import { useFocusEffect, useRouter } from 'expo-router';
import { api, storedToken } from '../../services/api';
import { Screen, Title, Dim, Err, Btn } from '../../components/ui';

export default function Profile() {
  const router = useRouter();
  const [me, setMe] = useState<any>(null);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    try {
      if (!(await storedToken())) { setMe(null); return; }
      const b = await api.me(); setMe(b?.user || b);
    } catch (e: any) { setError(e?.message || 'Could not load profile'); }
  }, []);
  useFocusEffect(useCallback(() => { load(); }, [load]));
  const logout = async () => { await api.logout(); router.replace('/auth/login' as any); };
  return (<Screen>
    <Title>Profile</Title><Err msg={error} />
    {!me && <Dim>Not signed in.</Dim>}
    {!!me && <>
      <Text style={{ color: '#f8fafc', fontSize: 17, fontWeight: '600' }}>{me.username || me.email}</Text>
      <Dim>{me.email}</Dim>
      <Dim>Role: {me.role}</Dim>
    </>}
    <Btn label="Sign out" ghost onPress={logout} />
    {!me && <Btn label="Sign in" onPress={() => router.replace('/auth/login' as any)} />}
  </Screen>);
}
