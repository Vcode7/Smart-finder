'use client';
// src/hooks/useWarmModels.ts — load the search models while someone is on a search page.
// The server unloads AI models nobody has used for a while (Settings → AI model memory),
// so without this the first search after a quiet spell would wait for them to load.

import { useEffect } from 'react';

const RESEND_MS = 5 * 60 * 1000;
let lastSent = 0;

function sendWarmUp(): void {
  if (Date.now() - lastSent < RESEND_MS) return;
  lastSent = Date.now();
  fetch('/api/models/warmup', { method: 'POST' }).catch(() => {});
}

export function useWarmModels(): void {
  useEffect(() => {
    sendWarmUp();
    // A tab left open for hours: the models may have been unloaded meanwhile
    const onVisible = () => {
      if (document.visibilityState === 'visible') sendWarmUp();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  }, []);
}
