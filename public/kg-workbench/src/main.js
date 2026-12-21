import { createApp } from './app.js?v=20261219-progress';

const params = new URLSearchParams(window.location.search);

async function bootstrap() {
  const page = params.get('page');
  if (!page || page === 'ontology') {
    window.top.location.replace('/ontology-builder');
    return;
  }
  try {
    const response = await fetch('/api/auth/me', {
      cache: 'no-store',
      credentials: 'include',
    });
    const payload = await response.json();
    const user = payload?.result;
    if (!response.ok || user?.role !== 'editor') {
      window.top.location.replace(user?.homePath || '/login');
      return;
    }
  } catch {
    window.top.location.replace('/login');
    return;
  }

  createApp(document.getElementById('app'), {
    currentPage: page,
    embedded: params.get('embed') === '1',
  });
}

void bootstrap();
