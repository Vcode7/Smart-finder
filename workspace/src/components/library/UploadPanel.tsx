'use client';
// src/components/library/UploadPanel.tsx — drag-and-drop / folder uploads through the chunked uploader

import { useEffect, useMemo, useRef, useState } from 'react';
import { AlertCircle, CheckCircle2, FileUp, FolderUp, Link2, Loader2, Pause, Play, Upload, X } from 'lucide-react';
import { toast } from 'sonner';
import { filesFromDataTransfer, getUploader, type UploadItem } from '@/lib/upload/chunked-uploader';
import { apiErrorMessage, readJson } from '@/lib/utils/api';

interface LinkJob {
  id: string;
  url: string;
  host: string;
  state: 'running' | 'queued' | 'saved' | 'exists' | 'error';
  stage: string;
  progress: number | null;
  type: string | null;
  error: string | null;
  result: { relPath?: string; libraryName?: string; fileName?: string; kind?: string; note?: string } | null;
}

const LINK_TYPE_LABEL: Record<string, string> = {
  video: 'Video', page: 'Web page', document: 'Document', image: 'Image', audio: 'Audio',
  'article-pdf': 'Article PDF', 'page-pdf': 'Page saved as PDF', 'page-html': 'Page saved as HTML',
};

export interface UploadTarget {
  id: string;
  name: string;
}

function formatBytes(bytes = 0): string {
  if (!bytes) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  const v = bytes / 1024 ** i;
  return `${v.toFixed(v >= 10 || i === 0 ? 0 : 1)} ${units[i]}`;
}

function formatEta(remaining: number, speed: number): string {
  if (!speed || speed < 1) return '';
  const s = Math.round(remaining / speed);
  if (s < 60) return `${s}s left`;
  if (s < 3600) return `${Math.round(s / 60)} min left`;
  return `${(s / 3600).toFixed(1)} h left`;
}

export function UploadPanel({ targets = [] }: { targets?: UploadTarget[] }) {
  const uploader = useMemo(() => getUploader(), []);
  const [items, setItems] = useState<UploadItem[]>([]);
  const [target, setTarget] = useState<string>('uploads');
  const [dragOver, setDragOver] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);

  const [linkUrl, setLinkUrl] = useState('');
  const [linkBusy, setLinkBusy] = useState(false);
  const [linkJobs, setLinkJobs] = useState<LinkJob[]>([]);

  useEffect(() => uploader.subscribe(setItems), [uploader]);

  // Poll running link downloads
  const running = linkJobs.filter((j) => j.state === 'running').map((j) => j.id).join(',');
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(async () => {
      for (const id of running.split(',')) {
        try {
          const res = await fetch(`/api/uploads/link/${id}`);
          const data = await readJson<LinkJob>(res);
          if (!res.ok || !data) {
            const msg = apiErrorMessage(data, 'Lost track of this download');
            setLinkJobs((js) => js.map((j) => j.id === id ? { ...j, state: 'error', error: msg } : j));
            continue;
          }
          setLinkJobs((js) => js.map((j) => j.id === id ? data : j));
          if (data.state === 'queued' || data.state === 'saved') toast.success(`Downloaded ${data.result?.fileName ?? data.host}`);
        } catch { /* transient network error: try again on the next tick */ }
      }
    }, 1200);
    return () => clearInterval(timer);
  }, [running]);

  const submitLink = async (e: React.FormEvent) => {
    e.preventDefault();
    const url = linkUrl.trim();
    if (!url || linkBusy) return;
    setLinkBusy(true);
    try {
      const res = await fetch('/api/uploads/link', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url, libraryId: target === 'uploads' ? undefined : target }),
      });
      const data = await readJson<LinkJob>(res);
      if (!res.ok || !data) {
        toast.error(apiErrorMessage(data, `Could not start the download (${res.status})`));
        return;
      }
      setLinkJobs((js) => [data, ...js]);
      setLinkUrl('');
    } catch {
      toast.error('Could not reach the server');
    } finally {
      setLinkBusy(false);
    }
  };

  useEffect(() => {
    if (folderInput.current) folderInput.current.setAttribute('webkitdirectory', '');
  }, []);

  const queue = (files: Array<{ file: File; relativePath?: string }>) => {
    if (!files.length) return;
    uploader.add(files, target === 'uploads' ? undefined : target);
    toast.info(`${files.length} file${files.length === 1 ? '' : 's'} queued for upload`);
  };

  const onInput = (e: React.ChangeEvent<HTMLInputElement>, keepPaths: boolean) => {
    const list = Array.from(e.target.files || []);
    queue(list.map((file) => ({
      file,
      relativePath: keepPaths && file.webkitRelativePath ? file.webkitRelativePath : undefined,
    })));
    e.target.value = '';
  };

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    filesFromDataTransfer(e.dataTransfer).then(queue).catch(() => toast.error('Could not read the dropped items'));
  };

  const totals = items.reduce((acc, i) => {
    if (['uploading', 'checking', 'finishing', 'waiting', 'paused'].includes(i.state)) {
      acc.sent += i.sent; acc.total += i.total; acc.speed += i.speed;
    }
    return acc;
  }, { sent: 0, total: 0, speed: 0 });

  return (
    <section className="rounded-2xl p-4 space-y-3" style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}
      aria-label="Upload files">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold" style={{ color: 'var(--text-primary)' }}>Upload from this device</h2>
          <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
            Any size and any number of files; interrupted uploads resume when you select the same files again.
          </p>
        </div>
        <label className="flex items-center gap-2 text-xs" style={{ color: 'var(--text-secondary)' }}>
          Save to
          <select value={target} onChange={(e) => setTarget(e.target.value)}
            className="px-2.5 py-1.5 rounded-lg text-xs outline-none"
            style={{ background: 'var(--bg-surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }}>
            {targets.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            {targets.length === 0 && <option value="uploads">Uploads</option>}
          </select>
        </label>
      </div>

      <div
        onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
        onDragLeave={() => setDragOver(false)}
        onDrop={onDrop}
        className="rounded-xl p-6 text-center transition-colors"
        style={{
          border: `1.5px dashed ${dragOver ? 'var(--accent)' : 'var(--border-hover)'}`,
          background: dragOver ? 'var(--accent-muted)' : 'transparent',
        }}
      >
        <Upload className="w-6 h-6 mx-auto mb-2" style={{ color: 'var(--accent)' }} />
        <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>Drop files or folders here</p>
        <div className="mt-3 flex justify-center gap-2">
          <button onClick={() => fileInput.current?.click()}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium hover:bg-[var(--bg-hover)]"
            style={{ border: '1px solid var(--border)', color: 'var(--text-primary)' }}>
            <FileUp className="w-3.5 h-3.5" /> Choose files
          </button>
          <button onClick={() => folderInput.current?.click()}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium hover:bg-[var(--bg-hover)]"
            style={{ border: '1px solid var(--border)', color: 'var(--text-primary)' }}>
            <FolderUp className="w-3.5 h-3.5" /> Choose a folder
          </button>
        </div>
        <input ref={fileInput} type="file" multiple hidden onChange={(e) => onInput(e, false)} />
        <input ref={folderInput} type="file" multiple hidden onChange={(e) => onInput(e, true)} />
      </div>

      <form onSubmit={submitLink} className="space-y-2">
        <label className="flex items-center gap-1.5 text-xs font-medium" style={{ color: 'var(--text-secondary)' }}>
          <Link2 className="w-3.5 h-3.5" style={{ color: 'var(--accent)' }} /> Or download from a link
        </label>
        <div className="flex gap-2">
          <input value={linkUrl} onChange={(e) => setLinkUrl(e.target.value)} inputMode="url"
            placeholder="News article, YouTube video, or a direct PDF / image / document link"
            aria-label="Link to download"
            className="flex-1 min-w-0 px-3 py-2 rounded-lg text-xs outline-none"
            style={{ background: 'var(--bg-surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }} />
          <button type="submit" disabled={!linkUrl.trim() || linkBusy}
            className="px-3 py-2 rounded-lg text-xs font-medium disabled:opacity-50"
            style={{ background: 'var(--accent)', color: '#fff' }}>
            {linkBusy ? 'Starting…' : 'Download'}
          </button>
        </div>
        <p className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
          Articles are saved as PDF, videos as MP4. Files are added to the library marked “Downloaded from link”.
        </p>
        {linkJobs.length > 0 && (
          <div className="space-y-1.5">
            {linkJobs.map((j) => (
              <LinkRow key={j.id} job={j} onDismiss={() => setLinkJobs((js) => js.filter((x) => x.id !== j.id))} />
            ))}
          </div>
        )}
      </form>

      {items.length > 0 && (
        <div className="space-y-2">
          <div className="flex items-center justify-between text-xs" style={{ color: 'var(--text-secondary)' }}>
            <span>
              {totals.total > 0
                ? `${formatBytes(totals.sent)} of ${formatBytes(totals.total)} · ${formatBytes(totals.speed)}/s ${formatEta(totals.total - totals.sent, totals.speed)}`
                : 'Uploads finished'}
            </span>
            <button onClick={() => uploader.clearFinished()} className="hover:underline">Clear finished</button>
          </div>
          <div className="max-h-72 overflow-y-auto space-y-1.5 pr-1">
            {items.map((item) => <UploadRow key={item.id} item={item} />)}
          </div>
        </div>
      )}
    </section>
  );
}

function LinkRow({ job, onDismiss }: { job: LinkJob; onDismiss: () => void }) {
  const failed = job.state === 'error';
  const running = job.state === 'running';
  const kind = job.result?.kind ? LINK_TYPE_LABEL[job.result.kind] ?? job.result.kind
    : job.type ? LINK_TYPE_LABEL[job.type] ?? job.type : null;
  const pct = job.progress != null ? Math.round(job.progress * 100) : null;
  return (
    <div className="px-3 py-2 rounded-xl text-xs space-y-1"
      style={{ background: 'var(--bg-surface)', border: `1px solid ${failed ? 'var(--error)' : 'var(--border-subtle)'}` }}>
      <div className="flex items-center gap-2">
        {running ? <Loader2 className="w-3.5 h-3.5 animate-spin flex-shrink-0" style={{ color: 'var(--accent)' }} />
          : failed ? <AlertCircle className="w-3.5 h-3.5 flex-shrink-0" style={{ color: 'var(--error)' }} />
          : <CheckCircle2 className="w-3.5 h-3.5 flex-shrink-0" style={{ color: 'var(--success)' }} />}
        <span className="flex-1 truncate" style={{ color: 'var(--text-primary)' }} title={job.url}>
          {job.result?.fileName ?? job.url}
        </span>
        {kind && <span className="flex-shrink-0" style={{ color: 'var(--text-muted)' }}>{kind}</span>}
        <span className="flex-shrink-0" style={{ color: failed ? 'var(--error)' : running ? 'var(--text-secondary)' : 'var(--success)' }}>
          {running ? `${job.stage}${pct != null ? ` ${pct}%` : '…'}`
            : failed ? 'Failed'
            : job.state === 'exists' ? 'Already in your library' : 'Downloaded — indexing'}
        </span>
        {!running && (
          <button type="button" onClick={onDismiss} aria-label="Dismiss" className="p-1 rounded hover:bg-[var(--bg-hover)]">
            <X className="w-3.5 h-3.5" style={{ color: 'var(--text-muted)' }} />
          </button>
        )}
      </div>
      {failed && (
        <div className="pl-5 space-y-0.5">
          <p style={{ color: 'var(--error)' }}>{job.error}</p>
          <p style={{ color: 'var(--text-muted)' }}>Source: {job.url} · failed at: {job.stage}</p>
        </div>
      )}
      {!failed && !running && (job.result?.note || job.result?.relPath) && (
        <p className="pl-5" style={{ color: 'var(--text-muted)' }}>
          {job.result?.note ?? `Saved to ${job.result?.libraryName ?? 'library'} / ${job.result?.relPath}`} · Downloaded from link
        </p>
      )}
      {running && pct != null && (
        <div className="h-1 rounded-full overflow-hidden" style={{ background: 'var(--bg-active)' }}>
          <div className="h-full rounded-full transition-all" style={{ width: `${pct}%`, background: 'var(--accent)' }} />
        </div>
      )}
    </div>
  );
}

function UploadRow({ item }: { item: UploadItem }) {
  const uploader = getUploader();
  const pct = item.total ? Math.round((item.sent / item.total) * 100) : 100;
  const label: Record<string, string> = {
    waiting: 'Waiting', checking: 'Checking', uploading: `${pct}%`, paused: 'Paused', finishing: 'Finishing',
    done: 'Uploaded — indexing', exists: 'Already in your library', error: 'Failed', cancelled: 'Cancelled',
  };
  const color = item.state === 'error' ? 'var(--error)'
    : item.state === 'done' || item.state === 'exists' ? 'var(--success)' : 'var(--text-secondary)';
  return (
    <div className="px-3 py-2 rounded-xl" style={{ background: 'var(--bg-surface)', border: '1px solid var(--border-subtle)' }}>
      <div className="flex items-center gap-2 text-xs">
        <span className="flex-1 truncate" style={{ color: 'var(--text-primary)' }} title={item.relativePath || item.file.name}>
          {item.relativePath || item.file.name}
        </span>
        <span className="flex-shrink-0" style={{ color: 'var(--text-muted)' }}>{formatBytes(item.total)}</span>
        <span className="flex-shrink-0 w-36 text-right truncate" style={{ color }} title={item.error}>
          {item.state === 'error' ? item.error || label.error : label[item.state]}
        </span>
        {(item.state === 'uploading' || item.state === 'waiting') && (
          <button onClick={() => uploader.pause(item.id)} aria-label="Pause upload" className="p-1 rounded hover:bg-[var(--bg-hover)]">
            <Pause className="w-3.5 h-3.5" style={{ color: 'var(--text-muted)' }} />
          </button>
        )}
        {(item.state === 'paused' || item.state === 'error') && (
          <button onClick={() => uploader.resume(item.id)} aria-label="Resume upload" className="p-1 rounded hover:bg-[var(--bg-hover)]">
            <Play className="w-3.5 h-3.5" style={{ color: 'var(--accent)' }} />
          </button>
        )}
        {!['done', 'exists', 'cancelled'].includes(item.state) && (
          <button onClick={() => uploader.cancel(item.id)} aria-label="Cancel upload" className="p-1 rounded hover:bg-[var(--bg-hover)]">
            <X className="w-3.5 h-3.5" style={{ color: 'var(--text-muted)' }} />
          </button>
        )}
      </div>
      {['uploading', 'paused', 'checking', 'finishing'].includes(item.state) && (
        <div className="mt-1.5 h-1 rounded-full overflow-hidden" style={{ background: 'var(--bg-active)' }}>
          <div className="h-full rounded-full transition-all"
            style={{ width: `${pct}%`, background: item.state === 'paused' ? 'var(--warning)' : 'var(--accent)' }} />
        </div>
      )}
    </div>
  );
}
