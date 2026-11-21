import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';

function App() {
  const [status, setStatus] = useState('Checking…');

  useEffect(() => {
    const controller = new AbortController();
    async function checkHealth() {
      try {
        const response = await fetch('/health', { signal: controller.signal });
        const healthy = response.ok && (await response.json()).status === 'ok';
        setStatus(healthy ? 'Online' : 'Unavailable');
      } catch {
        if (!controller.signal.aborted) setStatus('Unavailable');
      }
    }
    void checkHealth();
    return () => controller.abort();
  }, []);

  return (
    <main>
      <h1>NYC 311 Urban Services</h1>
      <p role="status">API: {status}</p>
    </main>
  );
}

createRoot(document.getElementById('root')!).render(<App />);
