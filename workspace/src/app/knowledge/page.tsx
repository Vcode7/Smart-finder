'use client';
// src/app/knowledge/page.tsx — Knowledge Base browser for all authenticated users

import { useState, useEffect, useMemo } from 'react';
import { motion } from 'framer-motion';
import {
  Database, Search, FileText, Video, Image, Music, File,
  Loader2, Sparkles, LayoutGrid, List, HardDrive, CircleCheck,
  TriangleAlert, Folder, X, ArrowUpDown,
} from 'lucide-react';
import Sidebar from '@/components/layout/Sidebar';
import DocumentMetadataModal from '@/components/modals/DocumentMetadataModal';
import { useChatStore } from '@/store/chat';
import { toast } from 'sonner';
import { useWarmModels } from '@/hooks/useWarmModels';
import { withBase } from '@/lib/base-path';

interface KnowledgeSource {
  id: string;
  original_name: string;
  file_type: string;
  file_size: number;
  upload_date: string;
  processing_status: string;
  chunk_count: number;
  kind?: string;
  libraryName?: string;
  duration_seconds?: number | null;
  page_count?: number | null;
}

type ResultCategory = 'document' | 'video' | 'image' | 'audio';
type FileCategory = ResultCategory | 'other';
type StatusGroup = 'ready' | 'processing' | 'failed' | 'other';
type ViewMode = 'list' | 'grid';
type SortKey = 'newest' | 'oldest' | 'name' | 'size';

const EXT_CATEGORY: Record<string, ResultCategory> = {};
const addExts = (cat: ResultCategory, exts: string) => exts.split(' ').forEach((e) => { EXT_CATEGORY[e] = cat; });
addExts('document', 'pdf docx doc txt md csv xlsx xls json pptx ppt rtf odt html htm xml epub');
addExts('image', 'jpg jpeg png webp gif bmp heic tiff tif svg');
addExts('video', 'mp4 avi mov mkv webm m4v wmv flv');
addExts('audio', 'mp3 wav m4a ogg flac aac opus wma');

function categoryOf(s: KnowledgeSource): FileCategory {
  if (s.kind === 'document' || s.kind === 'image' || s.kind === 'video' || s.kind === 'audio') return s.kind;
  return EXT_CATEGORY[(s.file_type || '').toLowerCase()] || 'other';
}

function statusOf(s: KnowledgeSource): StatusGroup {
  const st = (s.processing_status || '').toLowerCase();
  if (st === 'completed') return 'ready';
  if (st === 'uploaded' || st === 'processing' || st === 'queued' || st === 'pending') return 'processing';
  if (st === 'failed' || st === 'error') return 'failed';
  return 'other';
}

const CATEGORY_STYLE: Record<FileCategory, { icon: typeof FileText; color: string; label: string; plural: string }> = {
  document: { icon: FileText, color: '#6366f1', label: 'Document', plural: 'Documents' },
  video: { icon: Video, color: '#f43f5e', label: 'Video', plural: 'Videos' },
  image: { icon: Image, color: '#10b981', label: 'Image', plural: 'Images' },
  audio: { icon: Music, color: '#f59e0b', label: 'Audio', plural: 'Audio' },
  other: { icon: File, color: '#94a3b8', label: 'Other', plural: 'Other' },
};
const CATEGORY_ORDER: FileCategory[] = ['document', 'image', 'video', 'audio', 'other'];

const STATUS_STYLE: Record<StatusGroup, { label: string; color: string; bg: string }> = {
  ready: { label: 'Ready', color: '#10b981', bg: 'rgba(16,185,129,0.12)' },
  processing: { label: 'Processing', color: '#f59e0b', bg: 'rgba(245,158,11,0.12)' },
  failed: { label: 'Failed', color: '#ef4444', bg: 'rgba(239,68,68,0.12)' },
  other: { label: 'Other', color: '#94a3b8', bg: 'rgba(148,163,184,0.12)' },
};

const SORT_LABELS: Record<SortKey, string> = {
  newest: 'Newest first', oldest: 'Oldest first', name: 'Name (A–Z)', size: 'Largest first',
};

const PAGE_SIZE = 60;
const VIEW_KEY = 'kb-view-mode';

interface LocalResult {
  id: string;
  sourceId: string;
  title: string;
  snippet: string;
  category: ResultCategory;
  relevanceScore: number;
  startTime?: number | null;
  thumbnail?: string;
}

interface LocalResults {
  documents: LocalResult[];
  videos: LocalResult[];
  images: LocalResult[];
  audio: LocalResult[];
}

function formatTime(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
}

function formatBytes(bytes?: number | null): string {
  if (!bytes) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function formatDate(iso?: string): string {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}

function StatusBadge({ source }: { source: KnowledgeSource }) {
  const g = statusOf(source);
  const st = STATUS_STYLE[g];
  return (
    <span className="text-[11px] font-semibold px-2 py-1 rounded-full whitespace-nowrap capitalize"
      style={{ color: st.color, background: st.bg }}>
      {g === 'other' ? source.processing_status : st.label}
    </span>
  );
}

/** Thumbnail for card view; falls back to the type icon when the backend has none. */
function CardThumb({ source, category }: { source: KnowledgeSource; category: FileCategory }) {
  const [failed, setFailed] = useState(category === 'audio' || category === 'other');
  const style = CATEGORY_STYLE[category];
  const Icon = style.icon;
  return (
    <div className="relative aspect-video w-full overflow-hidden flex items-center justify-center"
      style={{ background: `color-mix(in srgb, ${style.color} 10%, var(--bg-active))` }}>
      {!failed ? (
        /* eslint-disable-next-line @next/next/no-img-element */
        <img src={withBase(`/api/knowledge/${source.id}/thumbnail`)} alt="" loading="lazy"
          className="w-full h-full object-cover" onError={() => setFailed(true)} />
      ) : (
        <Icon className="w-10 h-10" style={{ color: style.color, opacity: 0.7 }} />
      )}
      <span className="absolute top-2 left-2 text-[10px] uppercase font-bold px-1.5 py-0.5 rounded"
        style={{ background: 'rgba(0,0,0,0.55)', color: '#fff' }}>{source.file_type || '?'}</span>
    </div>
  );
}

export default function KnowledgePage() {
  useWarmModels();
  const [sources, setSources] = useState<KnowledgeSource[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [searchQuery, setSearchQuery] = useState('');
  const [results, setResults] = useState<LocalResults | null>(null);
  const [searching, setSearching] = useState(false);
  const [inspect, setInspect] = useState<{ id: string; t?: number } | null>(null);
  const { setSearchMode, addContextItem } = useChatStore();

  // Browse filters
  const [categoryFilter, setCategoryFilter] = useState<FileCategory | 'all'>('all');
  const [extFilter, setExtFilter] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<StatusGroup | 'all'>('all');
  const [libraryFilter, setLibraryFilter] = useState<string>('all');
  const [sortKey, setSortKey] = useState<SortKey>('newest');
  // The toolbar renders only after the client-side fetch, so reading storage here cannot cause a hydration mismatch.
  const [viewMode, setViewMode] = useState<ViewMode>(() => {
    try {
      return typeof window !== 'undefined' && localStorage.getItem(VIEW_KEY) === 'grid' ? 'grid' : 'list';
    } catch {
      return 'list';
    }
  });
  // "Show more" paging restarts whenever the filters change
  const filterKey = [categoryFilter, extFilter, statusFilter, libraryFilter, sortKey, searchQuery].join('|');
  const [paging, setPaging] = useState({ key: filterKey, count: PAGE_SIZE });
  const visibleCount = paging.key === filterKey ? paging.count : PAGE_SIZE;

  const changeView = (mode: ViewMode) => {
    setViewMode(mode);
    try { localStorage.setItem(VIEW_KEY, mode); } catch { /* storage unavailable */ }
  };

  useEffect(() => {
    // The API returns at most PAGE files per call: load page after page until every file is in,
    // so the stats and lists cover the whole library (the first page shows while the rest load).
    const PAGE = 1000;
    let current = true;
    (async () => {
      const byId = new Map<string, KnowledgeSource>();
      let offset = 0;
      for (;;) {
        const res = await fetch(`/api/knowledge?limit=${PAGE}&offset=${offset}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (!current) return;
        const page: KnowledgeSource[] = data.sources || [];
        // A file added meanwhile shifts the pages: keep each file once
        for (const s of page) byId.set(s.id, s);
        setSources([...byId.values()]);
        setTotal(Math.max(data.total ?? 0, byId.size));
        setLoading(false);
        offset += page.length;
        if (page.length < PAGE || offset >= (data.total ?? 0)) break;
      }
    })()
      .catch(() => { if (current) toast.error('Could not load all knowledge sources'); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, []);

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!searchQuery.trim()) return;
    setSearching(true);
    try {
      const res = await fetch('/api/search/local', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: searchQuery }),
      });
      if (res.ok) {
        const data = await res.json();
        setResults({
          documents: data.documents || [],
          videos: data.videos || [],
          images: data.images || [],
          audio: data.audio || [],
        });
      } else {
        toast.error('Search failed');
      }
    } catch {
      toast.error('Search failed');
    } finally {
      setSearching(false);
    }
  };

  const addToChat = (item: LocalResult) => {
    addContextItem({
      id: item.id,
      type: item.category,
      title: item.title,
      snippet: item.snippet,
      relevanceScore: item.relevanceScore,
      metadata: { sourceId: item.sourceId, startTime: item.startTime ?? undefined },
    });
    setSearchMode('local');
    toast.success('Added to chat context');
  };

  const allResults: LocalResult[] = results
    ? [...results.documents, ...results.videos, ...results.images, ...results.audio]
        .sort((a, b) => b.relevanceScore - a.relevanceScore)
    : [];

  // ── Analysis over everything loaded ──────────────────────────────────────────
  const stats = useMemo(() => {
    const byCategory: Record<FileCategory, number> = { document: 0, image: 0, video: 0, audio: 0, other: 0 };
    const byStatus: Record<StatusGroup, number> = { ready: 0, processing: 0, failed: 0, other: 0 };
    const byExt = new Map<string, { count: number; category: FileCategory }>();
    const libraries = new Map<string, number>();
    let bytes = 0;
    let chunks = 0;
    for (const s of sources) {
      const cat = categoryOf(s);
      byCategory[cat]++;
      byStatus[statusOf(s)]++;
      const ext = (s.file_type || 'unknown').toLowerCase();
      const prev = byExt.get(ext);
      byExt.set(ext, { count: (prev?.count ?? 0) + 1, category: cat });
      if (s.libraryName) libraries.set(s.libraryName, (libraries.get(s.libraryName) ?? 0) + 1);
      bytes += s.file_size || 0;
      chunks += s.chunk_count || 0;
    }
    const extensions = [...byExt.entries()]
      .map(([ext, v]) => ({ ext, ...v }))
      .sort((a, b) => b.count - a.count || a.ext.localeCompare(b.ext));
    return { byCategory, byStatus, extensions, libraries, bytes, chunks };
  }, [sources]);

  // ── Filtering + sorting ──────────────────────────────────────────────────────
  const filteredSources = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const list = sources.filter((s) => {
      if (q && !s.original_name.toLowerCase().includes(q)) return false;
      if (categoryFilter !== 'all' && categoryOf(s) !== categoryFilter) return false;
      if (extFilter && (s.file_type || 'unknown').toLowerCase() !== extFilter) return false;
      if (statusFilter !== 'all' && statusOf(s) !== statusFilter) return false;
      if (libraryFilter !== 'all' && s.libraryName !== libraryFilter) return false;
      return true;
    });
    const time = (s: KnowledgeSource) => new Date(s.upload_date || 0).getTime() || 0;
    list.sort((a, b) => {
      switch (sortKey) {
        case 'oldest': return time(a) - time(b);
        case 'name': return a.original_name.localeCompare(b.original_name, undefined, { numeric: true, sensitivity: 'base' });
        case 'size': return (b.file_size || 0) - (a.file_size || 0);
        default: return time(b) - time(a);
      }
    });
    return list;
  }, [sources, searchQuery, categoryFilter, extFilter, statusFilter, libraryFilter, sortKey]);

  const visibleSources = filteredSources.slice(0, visibleCount);
  const filtersActive = categoryFilter !== 'all' || extFilter !== null || statusFilter !== 'all' || libraryFilter !== 'all';
  const clearFilters = () => {
    setCategoryFilter('all'); setExtFilter(null); setStatusFilter('all'); setLibraryFilter('all');
  };

  const pickCategory = (cat: FileCategory | 'all') => {
    setCategoryFilter((prev) => (prev === cat && cat !== 'all' ? 'all' : cat));
    setExtFilter(null);
  };
  const pickExt = (ext: string) => setExtFilter((prev) => (prev === ext ? null : ext));

  const readyPct = sources.length ? Math.round((stats.byStatus.ready / sources.length) * 100) : 0;
  const presentCategories = CATEGORY_ORDER.filter((c) => stats.byCategory[c] > 0);
  const selectStyle = { background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text-primary)' };

  return (
    <div className="flex flex-col md:flex-row h-dvh overflow-hidden" style={{ background: 'var(--bg-base)' }}>
      <Sidebar />
      <div className="flex-1 overflow-y-auto">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 py-8">
          <div className="mb-6">
            <div className="flex items-center gap-3 mb-4">
              <div className="w-10 h-10 rounded-2xl flex items-center justify-center"
                style={{ background: 'linear-gradient(135deg, #7b1e1e 0%, #e8790c 100%)' }}>
                <Database className="w-5 h-5 text-white" />
              </div>
              <div>
                <h1 className="text-2xl font-bold" style={{ color: 'var(--text-primary)' }}>Knowledge Base</h1>
                <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>Search across documents, images, videos and audio</p>
              </div>
            </div>

            {/* Search */}
            <form onSubmit={handleSearch}>
              <div className="flex gap-3">
                <div className="flex-1 relative">
                  <Search className="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4" style={{ color: 'var(--text-muted)' }} />
                  <input
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Search documents, videos, and more..."
                    className="w-full pl-10 pr-4 py-3 rounded-xl text-sm outline-none"
                    style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text-primary)' }}
                    onFocus={(e) => { e.target.style.borderColor = 'var(--accent)'; }}
                    onBlur={(e) => { e.target.style.borderColor = 'var(--border)'; }}
                  />
                </div>
                <motion.button type="submit" disabled={searching || !searchQuery.trim()}
                  whileHover={{ scale: 1.02 }} whileTap={{ scale: 0.98 }}
                  className="px-6 py-3 rounded-xl font-semibold text-sm text-white disabled:opacity-50"
                  style={{ background: 'linear-gradient(135deg, #7b1e1e, #e8790c)' }}>
                  {searching ? <Loader2 className="w-4 h-4 animate-spin" /> : 'Search'}
                </motion.button>
              </div>
            </form>
          </div>

          {/* Analysis */}
          {!loading && sources.length > 0 && (
            <div className="mb-6 space-y-4">
              <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
                {[
                  { icon: Database, label: 'Total files', value: total.toLocaleString(),
                    sub: total > sources.length ? `${sources.length.toLocaleString()} loaded` : `${presentCategories.length} file categories` },
                  { icon: HardDrive, label: 'Total size', value: formatBytes(stats.bytes),
                    sub: `${stats.chunks.toLocaleString()} indexed chunks` },
                  { icon: CircleCheck, label: 'Ready to search', value: `${readyPct}%`,
                    sub: `${stats.byStatus.ready.toLocaleString()} of ${sources.length.toLocaleString()} files` },
                  stats.byStatus.failed > 0
                    ? { icon: TriangleAlert, label: 'Needs attention', value: stats.byStatus.failed.toLocaleString(),
                        sub: `${stats.byStatus.processing} still processing` }
                    : { icon: Folder, label: 'Libraries', value: String(stats.libraries.size || 1),
                        sub: `${stats.byStatus.processing} still processing` },
                ].map((t) => (
                  <div key={t.label} className="p-4 rounded-2xl" style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
                    <div className="flex items-center gap-2 mb-2">
                      <t.icon className="w-4 h-4" style={{ color: 'var(--text-muted)' }} />
                      <span className="text-xs font-medium" style={{ color: 'var(--text-secondary)' }}>{t.label}</span>
                    </div>
                    <div className="text-2xl font-bold tabular-nums" style={{ color: 'var(--text-primary)' }}>{t.value}</div>
                    <div className="text-[11px] mt-0.5" style={{ color: 'var(--text-muted)' }}>{t.sub}</div>
                  </div>
                ))}
              </div>

              {/* Type breakdown */}
              <div className="p-4 rounded-2xl" style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
                <div className="flex items-center justify-between mb-3">
                  <h2 className="text-sm font-semibold" style={{ color: 'var(--text-primary)' }}>Files by type</h2>
                  <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>Click a type to filter</span>
                </div>
                <div className="flex h-2.5 rounded-full overflow-hidden mb-4 gap-0.5" style={{ background: 'var(--bg-active)' }}>
                  {presentCategories.map((c) => (
                    <div key={c} title={`${CATEGORY_STYLE[c].plural}: ${stats.byCategory[c]}`}
                      style={{ width: `${(stats.byCategory[c] / sources.length) * 100}%`, background: CATEGORY_STYLE[c].color }} />
                  ))}
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2 mb-4">
                  {presentCategories.map((c) => {
                    const st = CATEGORY_STYLE[c];
                    const active = categoryFilter === c;
                    const n = stats.byCategory[c];
                    return (
                      <button key={c} type="button" onClick={() => pickCategory(c)} aria-pressed={active}
                        className="flex items-center gap-3 p-3 rounded-xl text-left transition-all hover:bg-[var(--bg-hover)]"
                        style={{ border: `1px solid ${active ? st.color : 'var(--border)'}`,
                          background: active ? `color-mix(in srgb, ${st.color} 10%, transparent)` : undefined }}>
                        <div className="w-9 h-9 rounded-xl flex items-center justify-center flex-shrink-0"
                          style={{ background: `color-mix(in srgb, ${st.color} 15%, transparent)` }}>
                          <st.icon className="w-4 h-4" style={{ color: st.color }} />
                        </div>
                        <div className="min-w-0">
                          <div className="text-lg font-bold leading-tight tabular-nums" style={{ color: 'var(--text-primary)' }}>{n.toLocaleString()}</div>
                          <div className="text-[11px] truncate" style={{ color: 'var(--text-muted)' }}>
                            {st.plural} · {Math.round((n / sources.length) * 100)}%
                          </div>
                        </div>
                      </button>
                    );
                  })}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {stats.extensions.map(({ ext, count, category }) => {
                    const active = extFilter === ext;
                    const color = CATEGORY_STYLE[category].color;
                    return (
                      <button key={ext} type="button" onClick={() => pickExt(ext)} aria-pressed={active}
                        className="flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium transition-all hover:bg-[var(--bg-hover)]"
                        style={{ border: `1px solid ${active ? color : 'var(--border)'}`, color: 'var(--text-secondary)',
                          background: active ? `color-mix(in srgb, ${color} 12%, transparent)` : undefined }}>
                        <span className="w-1.5 h-1.5 rounded-full" style={{ background: color }} />
                        <span className="uppercase">.{ext}</span>
                        <span className="tabular-nums" style={{ color: 'var(--text-muted)' }}>{count}</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          )}

          {/* Search Results */}
          {results && (
            <div className="mb-8">
              <h2 className="text-sm font-semibold mb-3" style={{ color: 'var(--text-secondary)' }}>
                Search Results for &quot;{searchQuery}&quot;
              </h2>
              {allResults.length === 0 ? (
                <p className="text-sm" style={{ color: 'var(--text-muted)' }}>No results found. Try different keywords.</p>
              ) : (
                <div className="space-y-3">
                  {allResults.map((item) => {
                    const style = CATEGORY_STYLE[item.category] || CATEGORY_STYLE.document;
                    const Icon = style.icon;
                    return (
                      <motion.div key={item.id} initial={{ opacity: 0, y: 4 }} animate={{ opacity: 1, y: 0 }}
                        className="p-4 rounded-2xl" style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
                        <div className="flex items-start justify-between gap-3">
                          {item.thumbnail && item.category !== 'audio' && (
                            /* eslint-disable-next-line @next/next/no-img-element */
                            <img src={item.thumbnail} alt="" loading="lazy"
                              className="w-16 h-16 rounded-xl object-cover flex-shrink-0"
                              style={{ background: 'var(--bg-active)' }}
                              onError={(e) => { (e.currentTarget as HTMLImageElement).style.display = 'none'; }} />
                          )}
                          <button type="button" className="flex-1 min-w-0 text-left group"
                            onClick={() => setInspect({ id: item.sourceId, t: item.startTime ?? undefined })}>
                            <div className="flex items-center gap-2 mb-1">
                              <Icon className="w-4 h-4 flex-shrink-0" style={{ color: style.color }} />
                              <span className="font-semibold text-sm truncate group-hover:underline" style={{ color: 'var(--text-primary)' }}>{item.title}</span>
                              {typeof item.startTime === 'number' && (
                                <span className="text-[11px] px-2 py-0.5 rounded-full font-mono"
                                  style={{ background: 'var(--bg-active)', color: style.color }}>
                                  {formatTime(item.startTime)}
                                </span>
                              )}
                            </div>
                            <p className="text-xs leading-relaxed" style={{ color: 'var(--text-secondary)' }}>{item.snippet}</p>
                          </button>
                          <button onClick={() => addToChat(item)}
                            className="flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-medium flex-shrink-0 transition-all hover:bg-[var(--accent-muted)]"
                            style={{ border: '1px solid var(--border)', color: 'var(--accent)' }}>
                            + Context
                          </button>
                        </div>
                      </motion.div>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          {/* Source browser */}
          {loading ? (
            <div className="flex items-center justify-center py-20">
              <Loader2 className="w-8 h-8 animate-spin" style={{ color: 'var(--accent)' }} />
            </div>
          ) : (
            <div>
              {/* Toolbar */}
              <div className="flex flex-col gap-3 mb-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h2 className="text-sm font-semibold flex items-center gap-2" style={{ color: 'var(--text-secondary)' }}>
                    <Database className="w-4 h-4" />
                    {filtersActive || searchQuery.trim()
                      ? `Showing ${filteredSources.length.toLocaleString()} of ${sources.length.toLocaleString()} sources`
                      : `All Knowledge Sources (${sources.length.toLocaleString()})`}
                  </h2>
                  <div className="flex items-center gap-1 p-1 rounded-xl" role="group" aria-label="View mode"
                    style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
                    {([['list', List, 'List view'], ['grid', LayoutGrid, 'Card view']] as const).map(([mode, Icon, label]) => (
                      <button key={mode} type="button" onClick={() => changeView(mode)} aria-pressed={viewMode === mode} title={label}
                        className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-all"
                        style={viewMode === mode
                          ? { background: 'var(--accent-muted)', color: 'var(--accent)' }
                          : { color: 'var(--text-muted)' }}>
                        <Icon className="w-3.5 h-3.5" />
                        <span className="hidden sm:inline">{mode === 'list' ? 'List' : 'Cards'}</span>
                      </button>
                    ))}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {/* Category tabs */}
                  <div className="flex flex-wrap gap-1.5">
                    {(['all', ...presentCategories] as const).map((c) => {
                      const active = categoryFilter === c;
                      const label = c === 'all' ? 'All' : CATEGORY_STYLE[c].plural;
                      const n = c === 'all' ? sources.length : stats.byCategory[c];
                      return (
                        <button key={c} type="button" onClick={() => pickCategory(c)} aria-pressed={active}
                          className="px-3 py-1.5 rounded-full text-xs font-medium transition-all"
                          style={active
                            ? { background: 'var(--accent)', color: '#fff', border: '1px solid var(--accent)' }
                            : { background: 'var(--bg-elevated)', color: 'var(--text-secondary)', border: '1px solid var(--border)' }}>
                          {label} <span className="opacity-70 tabular-nums">{n}</span>
                        </button>
                      );
                    })}
                  </div>

                  <div className="flex flex-wrap items-center gap-2 sm:ml-auto">
                    <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value as StatusGroup | 'all')}
                      aria-label="Filter by status" className="px-3 py-1.5 rounded-lg text-xs outline-none" style={selectStyle}>
                      <option value="all">All statuses</option>
                      {(['ready', 'processing', 'failed', 'other'] as StatusGroup[])
                        .filter((g) => stats.byStatus[g] > 0)
                        .map((g) => <option key={g} value={g}>{STATUS_STYLE[g].label} ({stats.byStatus[g]})</option>)}
                    </select>
                    {stats.libraries.size > 1 && (
                      <select value={libraryFilter} onChange={(e) => setLibraryFilter(e.target.value)}
                        aria-label="Filter by library" className="px-3 py-1.5 rounded-lg text-xs outline-none" style={selectStyle}>
                        <option value="all">All libraries</option>
                        {[...stats.libraries.entries()].sort((a, b) => a[0].localeCompare(b[0]))
                          .map(([name, n]) => <option key={name} value={name}>{name} ({n})</option>)}
                      </select>
                    )}
                    <div className="relative flex items-center">
                      <ArrowUpDown className="absolute left-2.5 w-3 h-3 pointer-events-none" style={{ color: 'var(--text-muted)' }} />
                      <select value={sortKey} onChange={(e) => setSortKey(e.target.value as SortKey)}
                        aria-label="Sort" className="pl-7 pr-3 py-1.5 rounded-lg text-xs outline-none" style={selectStyle}>
                        {(Object.keys(SORT_LABELS) as SortKey[]).map((k) => <option key={k} value={k}>{SORT_LABELS[k]}</option>)}
                      </select>
                    </div>
                    {filtersActive && (
                      <button type="button" onClick={clearFilters}
                        className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium transition-all hover:bg-[var(--bg-hover)]"
                        style={{ color: 'var(--accent)' }}>
                        <X className="w-3 h-3" /> Clear filters
                      </button>
                    )}
                  </div>
                </div>

                {extFilter && (
                  <div className="text-xs" style={{ color: 'var(--text-muted)' }}>
                    File type: <span className="font-semibold uppercase" style={{ color: 'var(--text-primary)' }}>.{extFilter}</span>
                  </div>
                )}
              </div>

              {filteredSources.length === 0 ? (
                <div className="text-center py-16">
                  <Sparkles className="w-10 h-10 mx-auto mb-3 opacity-30" style={{ color: 'var(--text-muted)' }} />
                  <p className="text-sm" style={{ color: 'var(--text-muted)' }}>
                    {sources.length === 0 ? 'No knowledge sources available yet.' : 'No sources match these filters.'}
                  </p>
                  {sources.length > 0 && filtersActive && (
                    <button type="button" onClick={clearFilters} className="mt-3 text-xs font-medium" style={{ color: 'var(--accent)' }}>
                      Clear filters
                    </button>
                  )}
                </div>
              ) : viewMode === 'list' ? (
                <div className="space-y-2">
                  {visibleSources.map((source, i) => {
                    const cat = categoryOf(source);
                    const st = CATEGORY_STYLE[cat];
                    return (
                      <motion.button key={source.id} type="button" onClick={() => setInspect({ id: source.id })}
                        initial={{ opacity: 0, y: 4 }} animate={{ opacity: 1, y: 0 }}
                        transition={{ delay: Math.min(i, 20) * 0.02 }}
                        className="w-full text-left flex items-center gap-3 p-4 rounded-2xl transition-all hover:bg-[var(--bg-hover)]"
                        style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
                        <div className="w-9 h-9 rounded-xl flex items-center justify-center flex-shrink-0"
                          style={{ background: `color-mix(in srgb, ${st.color} 15%, transparent)` }}>
                          <st.icon className="w-4 h-4" style={{ color: st.color }} />
                        </div>
                        <div className="flex-1 min-w-0">
                          <p className="text-sm font-medium truncate" style={{ color: 'var(--text-primary)' }}>{source.original_name}</p>
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 mt-0.5">
                            <span className="text-[10px] uppercase font-bold px-1.5 py-0.5 rounded"
                              style={{ background: 'var(--bg-active)', color: 'var(--text-muted)' }}>{source.file_type}</span>
                            <span className="text-[10px]" style={{ color: 'var(--text-muted)' }}>{formatBytes(source.file_size)}</span>
                            {source.chunk_count > 0 && (
                              <span className="text-[10px]" style={{ color: 'var(--text-muted)' }}>{source.chunk_count} chunks</span>
                            )}
                            {formatDate(source.upload_date) && (
                              <span className="text-[10px] hidden sm:inline" style={{ color: 'var(--text-muted)' }}>{formatDate(source.upload_date)}</span>
                            )}
                            {source.libraryName && (
                              <span className="text-[10px] hidden sm:inline-flex items-center gap-1" style={{ color: 'var(--text-muted)' }}>
                                <Folder className="w-3 h-3" />{source.libraryName}
                              </span>
                            )}
                          </div>
                        </div>
                        <StatusBadge source={source} />
                      </motion.button>
                    );
                  })}
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3">
                  {visibleSources.map((source, i) => {
                    const cat = categoryOf(source);
                    return (
                      <motion.button key={source.id} type="button" onClick={() => setInspect({ id: source.id })}
                        initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }}
                        transition={{ delay: Math.min(i, 20) * 0.02 }}
                        className="text-left flex flex-col rounded-2xl overflow-hidden transition-all hover:-translate-y-0.5 hover:shadow-lg"
                        style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
                        <CardThumb source={source} category={cat} />
                        <div className="p-3 flex flex-col gap-2 flex-1">
                          <p className="text-sm font-medium line-clamp-2 break-words" title={source.original_name}
                            style={{ color: 'var(--text-primary)' }}>{source.original_name}</p>
                          <div className="flex flex-wrap items-center gap-x-2 text-[11px]" style={{ color: 'var(--text-muted)' }}>
                            <span>{formatBytes(source.file_size)}</span>
                            {source.chunk_count > 0 && <span>· {source.chunk_count} chunks</span>}
                            {typeof source.duration_seconds === 'number' && source.duration_seconds > 0 && (
                              <span>· {formatTime(source.duration_seconds)}</span>
                            )}
                          </div>
                          <div className="flex items-center justify-between gap-2 mt-auto pt-1">
                            <span className="text-[11px] truncate flex items-center gap-1" style={{ color: 'var(--text-muted)' }}>
                              {source.libraryName ? <><Folder className="w-3 h-3 flex-shrink-0" />{source.libraryName}</> : formatDate(source.upload_date)}
                            </span>
                            <StatusBadge source={source} />
                          </div>
                        </div>
                      </motion.button>
                    );
                  })}
                </div>
              )}

              {filteredSources.length > visibleCount && (
                <div className="flex justify-center mt-6">
                  <button type="button" onClick={() => setPaging({ key: filterKey, count: visibleCount + PAGE_SIZE })}
                    className="px-5 py-2 rounded-xl text-sm font-medium transition-all hover:bg-[var(--bg-hover)]"
                    style={{ border: '1px solid var(--border)', color: 'var(--text-secondary)' }}>
                    Show more ({(filteredSources.length - visibleCount).toLocaleString()} remaining)
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      <DocumentMetadataModal sourceId={inspect?.id ?? null} initialTimestamp={inspect?.t}
        isOpen={Boolean(inspect)} onClose={() => setInspect(null)} />
    </div>
  );
}
