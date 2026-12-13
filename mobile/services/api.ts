// Mobile API client. Talks to the live backend; the base URL comes from
// app.json extra.apiUrl (EXPO_PUBLIC_API_URL overrides it for local dev).
import AsyncStorage from '@react-native-async-storage/async-storage';
import Constants from 'expo-constants';

const TOKEN_KEY = 'vanta_token';
export const API_BASE: string =
  process.env.EXPO_PUBLIC_API_URL ||
  (Constants.expoConfig?.extra as any)?.apiUrl ||
  'https://vanta-api-tqy9.onrender.com/api';

async function request(path: string, init: RequestInit = {}): Promise<any> {
  const token = await AsyncStorage.getItem(TOKEN_KEY);
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init.headers || {}),
    },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err: any = new Error(body?.error || body?.message || `Request failed (${res.status})`);
    err.status = res.status; err.body = body;
    throw err;
  }
  return body;
}

export const api = {
  async login(email: string, password: string) {
    const body = await request('/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) });
    if (body?.token) await AsyncStorage.setItem(TOKEN_KEY, body.token);
    return body;
  },
  async register(email: string, password: string, username?: string) {
    const body = await request('/auth/register', { method: 'POST', body: JSON.stringify({ email, password, username }) });
    if (body?.token) await AsyncStorage.setItem(TOKEN_KEY, body.token);
    return body;
  },
  async logout() { await AsyncStorage.removeItem(TOKEN_KEY); },
  async me() { return request('/auth/me'); },
  async listTasks() { return request('/tasks?limit=50'); },
  async getTask(id: number | string) { return request(`/tasks/${id}`); },
  async getStatus(id: number | string) { return request(`/tasks/${id}/status`); },
  async getResults(id: number | string) { return request(`/tasks/${id}/results`); },
  async analyze(platform: string, profileId: string, mode: 'quick' | 'deep' = 'deep') {
    return request('/analyze', { method: 'POST', body: JSON.stringify({ platform, profile_id: profileId, mode }) });
  },
  async retry(id: number | string) { return request(`/tasks/${id}/retry`, { method: 'POST', body: '{}' }); },
  async cancel(id: number | string) { return request(`/tasks/${id}/cancel`, { method: 'POST', body: '{}' }); },
  async listTeams() { return request('/enterprise/teams'); },
  async createTeam(name: string) { return request('/enterprise/teams', { method: 'POST', body: JSON.stringify({ name }) }); },
  async getTeam(id: number | string) { return request(`/enterprise/teams/${id}`); },
  async shareTask(teamId: number | string, taskId: number) {
    return request(`/enterprise/teams/${teamId}/tasks`, { method: 'POST', body: JSON.stringify({ task_id: taskId }) });
  },
};

export async function storedToken() { return AsyncStorage.getItem(TOKEN_KEY); }
