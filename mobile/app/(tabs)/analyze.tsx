import React, { useState } from 'react';
import { ScrollView, Text, TouchableOpacity, View } from 'react-native';
import { useRouter } from 'expo-router';
import { api } from '../../services/api';
import { Screen, Title, Dim, Err, Btn, Field, C } from '../../components/ui';

const PLATFORMS = ['twitter', 'facebook', 'instagram', 'tiktok', 'youtube', 'linkedin', 'threads', 'bluesky', 'github', 'reddit'];

export default function Analyze() {
  const router = useRouter();
  const [platform, setPlatform] = useState('twitter');
  const [profileId, setProfileId] = useState('');
  const [mode, setMode] = useState<'quick' | 'deep'>('deep');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const start = async () => {
    setBusy(true); setError('');
    try {
      const body = await api.analyze(platform, profileId.trim(), mode);
      const id = body?.task?.id;
      if (id) router.push(`/analysis/${id}` as any);
      else setError('The server did not return a task id.');
    } catch (e: any) { setError(e?.message || 'Could not start analysis'); }
    finally { setBusy(false); }
  };

  return (<Screen><ScrollView contentContainerStyle={{ gap: 12 }}>
    <Title>New analysis</Title>
    <Dim>Pick a platform, then enter the handle or profile id. Deep runs cost more provider credits.</Dim>
    <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 8 }}>
      {PLATFORMS.map((p) => (
        <TouchableOpacity key={p} onPress={() => setPlatform(p)}
          style={{ borderRadius: 20, paddingHorizontal: 12, paddingVertical: 7, borderWidth: 1,
            borderColor: platform === p ? C.accent : C.border, backgroundColor: platform === p ? '#164e63' : C.panel }}>
          <Text style={{ color: C.text, fontSize: 13 }}>{p}</Text>
        </TouchableOpacity>))}
    </View>
    <Field placeholder="Profile handle or id" autoCapitalize="none" value={profileId} onChangeText={setProfileId} />
    <View style={{ flexDirection: 'row', gap: 8 }}>
      {(['quick', 'deep'] as const).map((m) => (
        <TouchableOpacity key={m} onPress={() => setMode(m)}
          style={{ flex: 1, borderRadius: 10, paddingVertical: 10, alignItems: 'center', borderWidth: 1,
            borderColor: mode === m ? C.accent : C.border, backgroundColor: mode === m ? '#164e63' : C.panel }}>
          <Text style={{ color: C.text, fontWeight: '600' }}>{m === 'deep' ? 'Deep' : 'Quick'}</Text>
        </TouchableOpacity>))}
    </View>
    <Err msg={error} />
    <Btn label={busy ? 'Starting…' : 'Start analysis'} disabled={busy || !profileId.trim()} onPress={start} />
  </ScrollView></Screen>);
}
