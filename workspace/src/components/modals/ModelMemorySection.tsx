'use client';
// AI model memory (admin only): models load when a search or indexing needs them and are
// unloaded after a while without use, so the GPU is free while nobody uses Smart Finder.
// Changes save as soon as they are made.

import { useCallback, useEffect, useState } from 'react';
import { Loader2, MemoryStick, Power, PowerOff, RefreshCw } from 'lucide-react';
import { toast } from 'sonner';
import { apiErrorMessage, readJson } from '@/lib/utils/api';

type ModelState = 'gpu' | 'ram' | 'unloaded';

interface ModelInfo {
  name: string;
  purpose: string;
  state: ModelState;
  idle_seconds: number | null;
}

interface ModelStatus {
  idle_minutes: number;
  preload_on_start: boolean;
  loading: boolean;
  models: ModelInfo[];
  /** used_gib is null until the server has used the GPU at all (reading it would claim GPU memory) */
  gpu: { name: string; total_gib: number; used_gib: number | null; torch_reserved_gib: number } | null;
  unloaded?: string[];
}

const TIMEOUTS: { minutes: number; label: string }[] = [
  { minutes: 15, label: '15 minutes' },
  { minutes: 30, label: '30 minutes' },
  { minutes: 60, label: '1 hour' },
  { minutes: 120, label: '2 hours' },
  { minutes: 240, label: '4 hours' },
  { minutes: 480, label: '8 hours' },
  { minutes: 0, label: 'Never (keep loaded)' },
];

const STATE_LABEL: Record<ModelState, string> = { gpu: 'On GPU', ram: 'In system RAM', unloaded: 'Not loaded' };
const STATE_DOT: Record<ModelState, string> = { gpu: 'bg-emerald-400', ram: 'bg-amber-400', unloaded: 'bg-zinc-500' };

function minutesText(seconds: number): string {
  const m = Math.round(seconds / 60);
  if (m < 1) return 'less than a minute';
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
}

function usageText(model: ModelInfo, idleMinutes: number): string {
  if (model.idle_seconds === null) return '';
  const used = model.idle_seconds < 60 ? 'used just now' : `used ${minutesText(model.idle_seconds)} ago`;
  if (idleMinutes <= 0) return used;
  const left = idleMinutes * 60 - model.idle_seconds;
  return `${used} · unloads ${left > 30 ? `in ${minutesText(left)}` : 'soon'}`;
}

export default function ModelMemorySection() {
  const [status, setStatus] = useState<ModelStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<'load' | 'unload' | 'save' | 'refresh' | null>(null);

  const call = useCallback(async (url: string, init?: RequestInit): Promise<ModelStatus> => {
    const res = await fetch(url, init);
    const data = await readJson<ModelStatus>(res);
    if (!res.ok || !data) throw new Error(apiErrorMessage(data, 'Could not reach the model service'));
    return data;
  }, []);

  const refresh = useCallback(async () => {
    try {
      setStatus(await call('/api/models'));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load the model list');
    }
  }, [call]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  // Keep the list current while Settings is open; faster while models are loading
  const loading = status?.loading ?? false;
  useEffect(() => {
    const id = window.setInterval(refresh, loading ? 3000 : 15000);
    return () => window.clearInterval(id);
  }, [refresh, loading]);

  const act = async (kind: 'load' | 'unload' | 'save', url: string, body?: object) => {
    setBusy(kind);
    try {
      const data = await call(url, {
        method: 'POST',
        ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
      });
      setStatus(data);
      setError(null);
      if (kind === 'unload') {
        const n = data.unloaded?.length ?? 0;
        toast.success(n ? `Unloaded ${n} model${n === 1 ? '' : 's'}` : 'No models to unload (models in use are left loaded)');
      } else if (kind === 'load') {
        toast.success('Loading the search models');
      } else if (kind === 'save') {
        toast.success('Saved');
      }
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Could not complete that');
    } finally {
      setBusy(null);
    }
  };

  const loaded = status?.models.filter((m) => m.state !== 'unloaded') ?? [];
  const notLoaded = status?.models.filter((m) => m.state === 'unloaded') ?? [];
  const gpu = status?.gpu;
  const usedPct = gpu?.used_gib != null ? Math.min(100, Math.round((gpu.used_gib / gpu.total_gib) * 100)) : 0;

  return (
    <div className="p-5 rounded-2xl border space-y-4" style={{ background: 'var(--bg-surface, rgba(255,255,255,0.02))', borderColor: 'var(--border)' }}>
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <MemoryStick className="w-5 h-5 text-indigo-400 flex-shrink-0" />
          <div>
            <span className="font-semibold text-sm">AI Model Memory</span>
            <p className="text-[11px] text-[var(--text-muted)]">
              Models load when a search or indexing needs them and are unloaded after a while without use, so the GPU is free when nobody is using Smart Finder.
            </p>
          </div>
        </div>
        <button
          onClick={() => { setBusy('refresh'); refresh().finally(() => setBusy(null)); }}
          disabled={busy !== null}
          title="Refresh"
          aria-label="Refresh model list"
          className="p-2 rounded-xl border hover:bg-[var(--bg-hover)] text-[var(--text-muted)] hover:text-[var(--text-primary)] transition-all disabled:opacity-50 flex-shrink-0"
          style={{ borderColor: 'var(--border)' }}
        >
          <RefreshCw className={`w-4 h-4 ${busy === 'refresh' ? 'animate-spin text-indigo-400' : ''}`} />
        </button>
      </div>

      {error && <p className="text-xs text-amber-400">{error}</p>}
      {!status && !error && (
        <p className="text-xs flex items-center gap-2 text-[var(--text-muted)]"><Loader2 className="w-3.5 h-3.5 animate-spin" /> Loading…</p>
      )}

      {status && (
        <>
          {gpu && gpu.used_gib === null ? (
            <p className="text-xs text-[var(--text-muted)]">
              {gpu.name} ({gpu.total_gib.toFixed(1)} GB): Smart Finder has not used it since the server started.
            </p>
          ) : gpu && gpu.used_gib !== null ? (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="text-[var(--text-secondary)] truncate">{gpu.name}</span>
                <span className="font-mono text-[var(--text-muted)] flex-shrink-0">
                  {gpu.used_gib.toFixed(1)} of {gpu.total_gib.toFixed(1)} GB in use
                </span>
              </div>
              <div className="h-1.5 rounded-full overflow-hidden" style={{ background: 'var(--bg-base)' }}
                role="meter" aria-label="GPU memory in use" aria-valuemin={0} aria-valuemax={100} aria-valuenow={usedPct}>
                <div className="h-full rounded-full bg-indigo-500 transition-all" style={{ width: `${usedPct}%` }} />
              </div>
              <p className="text-[11px] text-[var(--text-muted)]">Includes other programs using the GPU.</p>
            </div>
          ) : (
            <p className="text-xs text-[var(--text-muted)]">No GPU found: models run on the processor and use system RAM.</p>
          )}

          <div className="space-y-3">
            <label className="flex items-center justify-between gap-3 text-xs">
              <span className="text-[var(--text-secondary)] font-medium">Unload a model after it is unused for</span>
              <select
                value={status.idle_minutes}
                disabled={busy !== null}
                onChange={(e) => act('save', '/api/models/settings', { idle_minutes: Number(e.target.value) })}
                className="px-3 py-2 rounded-xl border bg-[var(--bg-base)] text-xs outline-none disabled:opacity-60"
                style={{ borderColor: 'var(--border)' }}
              >
                {!TIMEOUTS.some((t) => t.minutes === status.idle_minutes) && (
                  <option value={status.idle_minutes}>{minutesText(status.idle_minutes * 60)}</option>
                )}
                {TIMEOUTS.map((t) => <option key={t.minutes} value={t.minutes}>{t.label}</option>)}
              </select>
            </label>

            <label className="flex items-start gap-2.5 text-xs cursor-pointer">
              <input
                type="checkbox"
                checked={status.preload_on_start}
                disabled={busy !== null}
                onChange={(e) => act('save', '/api/models/settings', { preload_on_start: e.target.checked })}
                className="mt-0.5 accent-indigo-500"
              />
              <span>
                <span className="text-[var(--text-secondary)] font-medium">Load the search models when the server starts</span>
                <span className="block text-[11px] text-[var(--text-muted)]">
                  Off: they load when someone opens a search page, which takes up to a minute after a quiet spell.
                </span>
              </span>
            </label>
          </div>

          <div className="space-y-1.5">
            {loaded.length === 0 && (
              <p className="text-xs text-[var(--text-muted)]">
                {status.loading ? 'Loading the search models…' : 'No models are loaded.'}
              </p>
            )}
            {loaded.map((m) => (
              <div key={m.name} className="flex items-center justify-between gap-3 px-3 py-2 rounded-xl text-xs" style={{ background: 'var(--bg-base)' }}>
                <div className="min-w-0">
                  <p className="font-medium truncate">{m.name}</p>
                  <p className="text-[11px] text-[var(--text-muted)] truncate">{m.purpose}</p>
                </div>
                <div className="text-right flex-shrink-0">
                  <p className="flex items-center justify-end gap-1.5">
                    <span className={`w-2 h-2 rounded-full ${STATE_DOT[m.state]}`} />
                    {STATE_LABEL[m.state]}
                  </p>
                  <p className="text-[11px] text-[var(--text-muted)]">{usageText(m, status.idle_minutes)}</p>
                </div>
              </div>
            ))}
            {notLoaded.length > 0 && (
              <p className="text-[11px] text-[var(--text-muted)] px-1">
                Not loaded: {notLoaded.map((m) => m.name).join(', ')}
              </p>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              onClick={() => act('load', '/api/models/load')}
              disabled={busy !== null || status.loading}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600 hover:bg-indigo-500 text-white transition-all disabled:opacity-50"
            >
              {busy === 'load' || status.loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Power className="w-3.5 h-3.5" />}
              {status.loading ? 'Loading…' : 'Load search models'}
            </button>
            <button
              onClick={() => act('unload', '/api/models/unload')}
              disabled={busy !== null || loaded.length === 0}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] border transition-all disabled:opacity-50"
              style={{ borderColor: 'var(--border)' }}
            >
              {busy === 'unload' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PowerOff className="w-3.5 h-3.5" />}
              Unload all now
            </button>
          </div>
          <p className="text-[11px] text-[var(--text-muted)]">
            Unloading never interrupts a search or indexing in progress; whatever needs a model again loads it.
          </p>
        </>
      )}
    </div>
  );
}
