import { Tabs } from 'expo-router';
import { Text } from 'react-native';

const icon = (label: string) => ({ color }: any) => <Text style={{ color, fontSize: 16 }}>{label}</Text>;

export default function TabLayout() {
  return (
    <Tabs screenOptions={{ tabBarActiveTintColor: '#22d3ee', headerShown: false,
      tabBarStyle: { backgroundColor: '#020617', borderTopColor: '#1e293b' } }}>
      <Tabs.Screen name="index" options={{ title: 'Home', tabBarIcon: icon('⌂') }} />
      <Tabs.Screen name="tasks" options={{ title: 'Tasks', tabBarIcon: icon('☰') }} />
      <Tabs.Screen name="analyze" options={{ title: 'Analyze', tabBarIcon: icon('＋') }} />
      <Tabs.Screen name="teams" options={{ title: 'Teams', tabBarIcon: icon('👥') }} />
      <Tabs.Screen name="profile" options={{ title: 'Profile', tabBarIcon: icon('◉') }} />
    </Tabs>
  );
}
