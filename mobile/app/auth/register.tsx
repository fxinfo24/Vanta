import React, { useState } from 'react';
import { useRouter } from 'expo-router';
import { api } from '../../services/api';
import { Screen, Title, Dim, Err, Btn, Field } from '../../components/ui';

export default function Register() {
  const router = useRouter();
  const [email, setEmail] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const submit = async () => {
    setBusy(true); setError('');
    try { await api.register(email.trim(), password, username.trim() || undefined); router.replace('/(tabs)' as any); }
    catch (e: any) { setError(e?.message || 'Sign up failed'); }
    finally { setBusy(false); }
  };
  return (<Screen>
    <Title>Create account</Title><Dim>Password needs at least 8 characters.</Dim><Err msg={error} />
    <Field placeholder="Email" autoCapitalize="none" keyboardType="email-address" value={email} onChangeText={setEmail} />
    <Field placeholder="Username (optional)" autoCapitalize="none" value={username} onChangeText={setUsername} />
    <Field placeholder="Password" secureTextEntry value={password} onChangeText={setPassword} />
    <Btn label={busy ? 'Creating…' : 'Create account'} disabled={busy || !email.trim() || password.length < 8} onPress={submit} />
    <Btn ghost label="Sign in" onPress={() => router.replace('/auth/login' as any)} />
  </Screen>);
}
