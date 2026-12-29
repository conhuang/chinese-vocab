import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import './styles.css';

// Register lightweight PWA Service Worker (skip on Kobo E-Ink mode to avoid QtWebKit quirks)
if (typeof window !== 'undefined' && 'serviceWorker' in navigator) {
  const params = new URLSearchParams(window.location.search);
  const isEinkUrl = params.get('eink') === '1' || params.get('eink') === 'true';
  if (!isEinkUrl) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js').catch(() => {
        // Ignore registration failures in dev/private contexts
      });
    });
  }
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
