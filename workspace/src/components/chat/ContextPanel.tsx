'use client';
// src/components/chat/ContextPanel.tsx — the chat's sources: what the answer used, remove some, add
// others with a search of your own, then answer the same question again from them

import { useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Database, FileText, Video, Image as ImageIcon, Globe, Trash2,
  ChevronRight, ChevronLeft, Info, Eye, Search, Loader2, ExternalLink, Music, Plus, RefreshCw, Check, X,
} from 'lucide-react';
import { toast } from 'sonner';
import { useChatStore, type ContextItem } from '@/store/chat';
import DocumentMetadataModal from '@/components/modals/DocumentMetadataModal';
import { searchForSources } from '@/lib/chat/ask';
import { apiErrorMessage, readJson } from '@/lib/utils/api';

interface ContextPanelProps {
  isOpen: boolean;
  onToggle: () => void;
  /** The chat to add sources to, created when there is none yet. */
  ensureChat: (title: string) => Promise<string | null>;
  /** Answers the last question again from the current sources (no new search). */
  onRegenerate?: () => void;
  canRegenerate?: boolean;
  isBusy?: boolean;
}

const TYPE_ICONS: Record<string, typeof FileText> = {
  document: FileText,
  video: Video,
  audio: Music,
  image: ImageIcon,
  web: Globe,
};

export function ContextPanel({
  isOpen,
  onToggle,
  ensureChat,
  onRegenerate,
  canRegenerate = false,
  isBusy = false,
}: ContextPanelProps) {
  const { activeChatId, activeContext, removeContextItem, clearContext, setChatContext, enableInternetSources } = useChatStore();
  const [inspectSourceId, setInspectSourceId] = useState<string | null>(null);

  // "Add sources": a search of the user's own, results ticked and added to the chat
  const [adding, setAdding] = useState(false);
  const [query, setQuery] = useState('');
  const [searching, setSearching] = useState(false);
  const [found, setFound] = useState<ContextItem[] | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [saving, setSaving] = useState(false);
  const knownIds = new Set(activeContext.flatMap((c) => [c.id, String(c.metadata?.sourceId || ''), String(c.metadata?.url || '')]));

  const runSearch = async (e?: { preventDefault: () => void }) => {
    e?.preventDefault();
    if (!query.trim()) return;
    setSearching(true);
    try {
      const items = await searchForSources(query.trim(), enableInternetSources);
      setFound(items);
      setPicked(new Set());
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'The search failed');
    } finally {
      setSearching(false);
    }
  };

  const togglePick = (id: string) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });

  const addPicked = async () => {
    const items = (found || []).filter((i) => picked.has(i.id));
    if (items.length === 0) return;
    setSaving(true);
    try {
      const chatId = await ensureChat(query.trim() || 'Research');
      if (!chatId) return;
      const res = await fetch(`/api/chats/${chatId}/context`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ contextItems: items }),
      });
      if (!res.ok) throw new Error(apiErrorMessage(await readJson(res), 'The sources could not be added'));
      const data = await res.json();
      setChatContext(chatId, data.contextItems || []);
      toast.success(`Added ${data.added} source${data.added === 1 ? '' : 's'}`);
      setFound(null);
      setPicked(new Set());
      setQuery('');
      setAdding(false);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'The sources could not be added');
    } finally {
      setSaving(false);
    }
  };

  const handleRemoveSource = async (itemId: string) => {
    removeContextItem(itemId);
    // Also delete from backend chat_context if chat is active
    if (activeChatId) {
      try {
        await fetch(`/api/chats/${activeChatId}/context/${itemId}`, { method: 'DELETE' });
      } catch {
        // silent fallback
      }
    }
  };

  const handleClearAll = async () => {
    clearContext();
    if (activeChatId) {
      try {
        await fetch(`/api/chats/${activeChatId}/context`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ contextItems: [] }),
        });
      } catch {
        // silent fallback
      }
    }
  };

  return (
    <>
      {/* Phones: the drawer overlays the chat instead of squeezing it */}
      <div className="absolute inset-y-0 right-0 z-30 flex md:relative md:z-auto h-full">
        {/* Drawer Toggle Button */}
        <button
          onClick={onToggle}
          className="absolute -left-3.5 top-6 z-20 p-1.5 rounded-full shadow-lg transition-all hover:scale-105"
          style={{
            background: 'var(--bg-elevated)',
            border: '1px solid var(--border)',
            color: 'var(--text-secondary)',
          }}
          title={isOpen ? 'Hide sources sidebar' : 'Show sources sidebar'}
        >
          {isOpen ? <ChevronRight className="w-3.5 h-3.5" /> : <ChevronLeft className="w-3.5 h-3.5" />}
        </button>

        <AnimatePresence initial={false}>
          {isOpen && (
            <motion.div
              initial={{ width: 0, opacity: 0 }}
              animate={{ width: 330, opacity: 1 }}
              exit={{ width: 0, opacity: 0 }}
              transition={{ duration: 0.2 }}
              className="h-full flex flex-col overflow-hidden select-none max-w-[calc(100vw-3rem)] shadow-2xl md:shadow-none"
              style={{
                background: 'var(--bg-elevated)',
                borderLeft: '1px solid var(--border)',
              }}
            >
              {/* Header */}
              <div className="p-3.5 flex flex-col gap-2 flex-shrink-0" style={{ borderBottom: '1px solid var(--border)' }}>
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <div className="p-1.5 rounded-lg bg-indigo-500/15 text-indigo-400">
                      <Database className="w-4 h-4" />
                    </div>
                    <div>
                      <h3 className="text-xs font-bold uppercase tracking-wider text-[var(--text-primary)]">Sources</h3>
                      <p className="text-[10px] text-muted-foreground">What the answers are based on</p>
                    </div>
                  </div>

                  <div className="flex items-center gap-1.5">
                    <span
                      className="px-2 py-0.5 rounded-full text-[10px] font-bold"
                      style={{ background: 'rgba(123,30,30,0.15)', color: '#e58a84', border: '1px solid rgba(123,30,30,0.3)' }}
                    >
                      {activeContext.length}
                    </span>
                    <button
                      onClick={() => setAdding((v) => !v)}
                      className={`p-1 rounded-lg text-xs transition-colors ${adding ? 'bg-cyan-500/15 text-cyan-400' : 'hover:bg-[var(--bg-hover)] text-zinc-400 hover:text-cyan-400'}`}
                      title="Add sources with a search of your own"
                      aria-expanded={adding}
                    >
                      <Plus className="w-3.5 h-3.5" />
                    </button>
                    {activeContext.length > 0 && (
                      <button
                        onClick={handleClearAll}
                        className="p-1 rounded-lg text-xs transition-colors hover:bg-red-500/10 text-red-400"
                        title="Clear all sources"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    )}
                  </div>
                </div>
              </div>

              {/* Add sources: a different search query, results ticked into the chat */}
              {adding && (
                <div className="px-3 py-3 flex-shrink-0 space-y-2" style={{ borderBottom: '1px solid var(--border)', background: 'var(--bg-base)' }}>
                  <form onSubmit={runSearch} className="flex items-center gap-1.5">
                    <div className="flex-1 flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl border border-[var(--border)] bg-[var(--bg-elevated)]">
                      <Search className="w-3.5 h-3.5 text-muted-foreground flex-shrink-0" />
                      <input
                        autoFocus
                        value={query}
                        onChange={(e) => setQuery(e.target.value)}
                        placeholder={enableInternetSources ? 'Search libraries and the internet' : 'Search your libraries'}
                        className="flex-1 min-w-0 bg-transparent text-xs outline-none text-[var(--text-primary)]"
                      />
                    </div>
                    <button
                      type="submit"
                      disabled={searching || !query.trim()}
                      className="px-2.5 py-1.5 rounded-xl text-xs font-semibold bg-cyan-500/15 text-cyan-400 border border-cyan-500/30 disabled:opacity-50"
                    >
                      {searching ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : 'Search'}
                    </button>
                  </form>

                  {found && (
                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between text-[10px] text-muted-foreground">
                        <span>{found.length} result{found.length === 1 ? '' : 's'}</span>
                        <button type="button" onClick={() => { setFound(null); setPicked(new Set()); }} className="flex items-center gap-0.5 hover:text-[var(--text-primary)]">
                          <X className="w-3 h-3" /> Clear
                        </button>
                      </div>
                      <div className="max-h-56 overflow-y-auto space-y-1 pr-0.5">
                        {found.map((item) => {
                          const Icon = TYPE_ICONS[item.type] || FileText;
                          const already = knownIds.has(item.id) || knownIds.has(String(item.metadata?.sourceId || '-'))
                            || (Boolean(item.metadata?.url) && knownIds.has(String(item.metadata?.url)));
                          const on = picked.has(item.id);
                          return (
                            <button
                              type="button"
                              key={item.id}
                              disabled={already}
                              onClick={() => togglePick(item.id)}
                              className={`w-full flex items-start gap-2 p-2 rounded-xl text-left border transition-colors disabled:opacity-50 ${
                                on ? 'border-cyan-500/50 bg-cyan-500/10' : 'border-[var(--border)] hover:border-cyan-500/30'
                              }`}
                            >
                              <span className={`mt-0.5 w-3.5 h-3.5 rounded flex items-center justify-center flex-shrink-0 border ${on || already ? 'bg-cyan-500 border-cyan-500' : 'border-zinc-500'}`}>
                                {(on || already) && <Check className="w-2.5 h-2.5 text-white" />}
                              </span>
                              <Icon className="w-3.5 h-3.5 text-cyan-400 flex-shrink-0 mt-0.5" />
                              <span className="min-w-0">
                                <span className="block text-[11px] font-semibold truncate text-[var(--text-primary)]">{item.title}</span>
                                {item.snippet && <span className="block text-[10px] line-clamp-2 text-muted-foreground">{item.snippet}</span>}
                                {already && <span className="block text-[10px] text-cyan-400">Already a source</span>}
                              </span>
                            </button>
                          );
                        })}
                      </div>
                      <button
                        type="button"
                        onClick={addPicked}
                        disabled={picked.size === 0 || saving}
                        className="w-full py-2 rounded-xl text-xs font-bold text-white disabled:opacity-50 flex items-center justify-center gap-1.5"
                        style={{ background: 'linear-gradient(135deg, #1e3a8a 0%, #7b1e1e 100%)' }}
                      >
                        {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
                        {picked.size === 0 ? 'Tick results to add' : `Add ${picked.size} source${picked.size === 1 ? '' : 's'}`}
                      </button>
                    </div>
                  )}
                </div>
              )}

              {/* Sources List */}
              <div className="flex-1 overflow-y-auto p-3 space-y-2.5">
                {activeContext.length === 0 ? (
                  <div className="text-center py-12 px-4 space-y-2">
                    <Database className="w-10 h-10 mx-auto opacity-25 text-muted-foreground" />
                    <p className="text-xs font-semibold text-[var(--text-secondary)]">
                      No sources yet
                    </p>
                    <p className="text-[11px] text-muted-foreground leading-relaxed">
                      Ask a question and the AI searches your libraries when it needs to. You can also add sources yourself with <strong>+</strong>.
                    </p>
                  </div>
                ) : (
                  activeContext.map((item, idx) => {
                    const Icon = TYPE_ICONS[item.type] || FileText;
                    const rawSourceId = (item.metadata?.sourceId as string) || (item.type !== 'web' && !item.metadata?.isInternet && !item.metadata?.isUserAttachment ? item.id : null);
                    const sourceId = rawSourceId ? String(rawSourceId).replace(/^src-/, '') : null;
                    const rawScore = item.relevanceScore ?? 0.85;
                    const matchPercent = rawScore > 1 ? Math.min(100, Math.round(rawScore)) : Math.round(rawScore * 100);
                    const isUserAtt = Boolean(item.metadata?.isUserAttachment || item.title.startsWith('[Attached'));
                    const isInternet = Boolean(item.metadata?.isInternet || item.type === 'web' || (!sourceId && item.metadata?.url));
                    const itemUrl = item.metadata?.url as string | undefined;
                    const thumbnail = (item.metadata?.thumbnail as string) || (item.metadata?.previewUrl as string);
                    const domain = (item.metadata?.domain as string) || (item.metadata?.author as string);

                    return (
                      <motion.div
                        key={item.id || idx}
                        initial={{ opacity: 0, y: 6 }}
                        animate={{ opacity: 1, y: 0 }}
                        exit={{ opacity: 0, scale: 0.95 }}
                        className="p-3 rounded-2xl relative group transition-all"
                        style={{
                          background: 'var(--bg-base)',
                          border: isUserAtt
                            ? '1px solid rgba(232,121,12, 0.4)'
                            : '1px solid var(--border)',
                          boxShadow: isUserAtt ? '0 2px 12px rgba(232,121,12, 0.15)' : '0 2px 8px rgba(0,0,0,0.15)',
                        }}
                      >
                        {/* Action buttons on card */}
                        <div className="absolute top-2.5 right-2.5 flex items-center gap-1 opacity-80 group-hover:opacity-100 transition-opacity">
                          {itemUrl && (
                            <a
                              href={itemUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              onClick={(e) => e.stopPropagation()}
                              className="p-1 rounded-lg hover:bg-emerald-500/15 text-zinc-400 hover:text-emerald-300 transition-colors"
                              title="Open source in browser"
                            >
                              <ExternalLink className="w-3.5 h-3.5" />
                            </a>
                          )}
                          {sourceId && (
                            <button
                              onClick={(e) => {
                                e.stopPropagation();
                                setInspectSourceId(sourceId);
                              }}
                              className="p-1 rounded-lg hover:bg-[var(--bg-hover)] text-zinc-400 hover:text-cyan-300 transition-colors"
                              title="Open & view document details"
                            >
                              <Eye className="w-3.5 h-3.5" />
                            </button>
                          )}
                          <button
                            onClick={(e) => {
                              e.stopPropagation();
                              handleRemoveSource(item.id);
                            }}
                            className="p-1 rounded-lg hover:bg-red-500/10 text-zinc-400 hover:text-red-400 transition-colors"
                            title="Remove from context"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>

                        {/* Title & Type */}
                        <div className="flex items-start gap-2 mb-1.5 pr-14">
                          <div
                            className="p-1 rounded-lg flex-shrink-0 mt-0.5"
                            style={{
                              background: isUserAtt ? 'rgba(232,121,12,0.15)' : isInternet ? 'rgba(16,185,129,0.15)' : 'rgba(30,58,138,0.15)',
                              color: isUserAtt ? '#f0a860' : isInternet ? '#34d399' : '#22d3ee',
                            }}
                          >
                            <Icon className="w-3.5 h-3.5" />
                          </div>
                          <h4
                            onClick={() => {
                              if (sourceId) setInspectSourceId(sourceId);
                              else if (itemUrl) window.open(itemUrl, '_blank');
                            }}
                            className={`text-xs font-semibold leading-tight line-clamp-2 text-[var(--text-primary)] ${
                              sourceId || itemUrl ? 'cursor-pointer hover:text-cyan-400 transition-colors' : ''
                            }`}
                            title={item.title}
                          >
                            {item.title}
                          </h4>
                        </div>

                        {/* Optional media thumbnail */}
                        {thumbnail && (
                          <div className="my-1.5 overflow-hidden rounded-lg border border-[var(--border)] max-h-24 bg-black/40">
                            {/* eslint-disable-next-line @next/next/no-img-element */}
                            <img
                              src={thumbnail}
                              alt={item.title}
                              className="w-full h-24 object-cover hover:scale-105 transition-transform"
                              onError={(e) => {
                                (e.target as HTMLElement).style.display = 'none';
                              }}
                            />
                          </div>
                        )}

                        {/* Snippet */}
                        {item.snippet && (
                          <p className="text-[11px] leading-relaxed line-clamp-3 text-muted-foreground mt-1 font-normal">
                            {item.snippet}
                          </p>
                        )}

                        {/* Footer Badges */}
                        <div className="flex items-center justify-between mt-2 pt-2 border-t border-[var(--border)]">
                          <div className="flex items-center gap-1.5 flex-wrap">
                            {!isUserAtt && (
                              <span
                                className={`text-[9px] font-bold px-1.5 py-0.5 rounded ${
                                  idx === 0
                                    ? 'bg-amber-500/20 text-amber-300 border border-amber-500/40'
                                    : 'bg-zinc-800 text-zinc-400 border border-zinc-700/50'
                                }`}
                              >
                                {idx === 0 ? '🏆 Rank #1' : `Rank #${idx + 1}`}
                              </span>
                            )}

                            <span
                              className="text-[10px] font-bold px-1.5 py-0.5 rounded"
                              style={{
                                background: isUserAtt
                                  ? 'rgba(232,121,12,0.15)'
                                  : matchPercent >= 80
                                  ? 'rgba(16,185,129,0.12)'
                                  : 'rgba(30,58,138,0.12)',
                                color: isUserAtt ? '#f0a860' : matchPercent >= 80 ? '#10b981' : '#1e3a8a',
                                border: `1px solid ${
                                  isUserAtt
                                    ? 'rgba(232,121,12,0.3)'
                                    : matchPercent >= 80
                                    ? 'rgba(16,185,129,0.25)'
                                    : 'rgba(30,58,138,0.25)'
                                }`,
                              }}
                            >
                              {isUserAtt ? 'Attachment' : `${matchPercent}% Match`}
                            </span>

                            {isInternet && (
                              <span className="text-[9px] uppercase px-1 py-0.2 rounded bg-emerald-500/10 text-emerald-400 font-semibold border border-emerald-500/20">
                                Live Web
                              </span>
                            )}
                          </div>

                          <div className="flex items-center gap-1.5">
                            {domain && (
                              <span className="text-[9px] truncate max-w-[80px] px-1 rounded bg-[var(--bg-elevated)] text-muted-foreground font-mono">
                                {domain}
                              </span>
                            )}
                            {Boolean(item.metadata?.fileType) && (
                              <span className="text-[9px] uppercase px-1 rounded bg-[var(--bg-elevated)] text-muted-foreground font-mono">
                                {String(item.metadata?.fileType)}
                              </span>
                            )}
                            {sourceId ? (
                              <button
                                onClick={() => setInspectSourceId(sourceId)}
                                className="text-[10px] text-indigo-400 hover:text-indigo-300 font-medium flex items-center gap-0.5"
                              >
                                <Info className="w-3 h-3" /> Inspect
                              </button>
                            ) : itemUrl ? (
                              <a
                                href={itemUrl}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="text-[10px] text-emerald-400 hover:text-emerald-300 font-medium flex items-center gap-0.5"
                              >
                                Visit <ExternalLink className="w-2.5 h-2.5" />
                              </a>
                            ) : null}
                          </div>
                        </div>
                      </motion.div>
                    );
                  })
                )}
              </div>

              {/* Sticky Action Footer */}
              <div
                className="p-3 flex-shrink-0"
                style={{
                  borderTop: '1px solid var(--border)',
                  background: 'var(--bg-elevated)',
                }}
              >
                <motion.button
                  whileHover={{ scale: canRegenerate && !isBusy ? 1.02 : 1 }}
                  whileTap={{ scale: 0.98 }}
                  onClick={onRegenerate}
                  disabled={!canRegenerate || isBusy || activeContext.length === 0}
                  className="w-full py-2.5 px-4 rounded-2xl font-bold text-xs flex items-center justify-center gap-2 shadow-lg transition-all disabled:opacity-50 disabled:cursor-not-allowed text-white"
                  style={{ background: 'linear-gradient(135deg, #1e3a8a 0%, #7b1e1e 100%)' }}
                  title="Answer the last question again using only these sources (no new search)"
                >
                  {isBusy ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />}
                  <span>Regenerate answer from these sources</span>
                </motion.button>
                <p className="text-[10px] text-muted-foreground text-center mt-1.5">
                  Remove or add sources, then regenerate. No new search is run.
                </p>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>

      {/* Metadata Detail Modal */}
      <DocumentMetadataModal
        sourceId={inspectSourceId}
        isOpen={Boolean(inspectSourceId)}
        onClose={() => setInspectSourceId(null)}
      />
    </>
  );
}

export default ContextPanel;

