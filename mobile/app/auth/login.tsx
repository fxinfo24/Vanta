import React, { useState } from 'react';
import { useRouter } from 'expo-router';
import { api } from '../../services/api';
import { Screen, Title, Dim, Err, Btn, Field } from '../../components/ui';

export default function Login() {
  const router = useRouter();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const submit = async () => {
    setBusy(true); setError('');
    try { await api.login(email.trim(), password); router.replace('/(tabs)' as any); }
    catch (e: any) { setError(e?.message || 'Sign in failed'); }
    finally { setBusy(false); }
  };
  return (<Screen>
    <Title>Sign in</Title><Dim>Use your Vanta account.</Dim><Err msg={error} />
    <Field placeholder="Email" autoCapitalize="none" keyboardType="email-address" value={email} onChangeText={setEmail} />
    <Field placeholder="Password" secureTextEntry value={password} onChangeText={setPassword} />
    <Btn label={busy ? 'Signing in…' : 'Sign in'} disabled={busy || !email.trim() || !password} onPress={submit} />
    <Btn ghost label="Create account" onPress={() => router.replace('/auth/register' as any)} />
  </Screen>);
}
