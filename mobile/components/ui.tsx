import React from 'react';
import { Text, TextInput, TouchableOpacity, View, StyleSheet } from 'react-native';

export const C = { bg: '#020617', panel: '#0f172a', border: '#1e293b', text: '#f8fafc', dim: '#94a3b8', accent: '#22d3ee' };

export function Screen({ children }: { children: React.ReactNode }) {
  return <View style={s.screen}>{children}</View>;
}
export function Title({ children }: { children: React.ReactNode }) {
  return <Text style={s.title}>{children}</Text>;
}
export function Dim({ children }: { children: React.ReactNode }) {
  return <Text style={s.dim}>{children}</Text>;
}
export function Err({ msg }: { msg?: string | null }) {
  if (!msg) return null;
  return <Text style={s.err}>{msg}</Text>;
}
export function Btn({ label, onPress, disabled, ghost }: any) {
  return (
    <TouchableOpacity disabled={disabled} onPress={onPress}
      style={[s.btn, ghost && s.btnGhost, disabled && { opacity: 0.5 }]}>
      <Text style={[s.btnText, ghost && { color: C.accent }]}>{label}</Text>
    </TouchableOpacity>
  );
}
export function Field(props: any) {
  return <TextInput {...props} placeholderTextColor="#64748b" style={s.input} />;
}

const s = StyleSheet.create({
  screen: { flex: 1, backgroundColor: C.bg, padding: 20, gap: 12 },
  title: { color: C.text, fontSize: 24, fontWeight: '700' },
  dim: { color: C.dim, fontSize: 14 },
  err: { color: '#fda4af', fontSize: 14 },
  btn: { backgroundColor: '#155e75', borderRadius: 10, paddingVertical: 12, alignItems: 'center' },
  btnGhost: { backgroundColor: 'transparent', borderWidth: 1, borderColor: C.border },
  btnText: { color: '#f0f9ff', fontWeight: '600', fontSize: 15 },
  input: { backgroundColor: C.panel, borderWidth: 1, borderColor: C.border, borderRadius: 10, color: C.text, padding: 12, fontSize: 15 },
});
