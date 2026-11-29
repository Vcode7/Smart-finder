// src/lib/chat/ask.ts — the chat agent's streamed answer, sidebar search, report download
import type { ChatMessage, ContextItem, Citation, MessageMeta } from '@/store/chat';
import { apiErrorMessage, readJson } from '@/lib/utils/api';

export type AskStep = 'reading' | 'planning' | 'searching' | 'writing';

interface StoredMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  citations?: Citation[];
  meta?: MessageMeta;
  createdAt?: string;
  created_at?: string;
}

export type AskEvent =
  | { type: 'status'; step: AskStep; detail: string }
  | { type: 'sources'; items: ContextItem[] }
  | { type: 'error'; detail: string }
  | {
      type: 'done';
      chat: { id: string; title: string; updatedAt: string };
      userMessage: StoredMessage;
      assistantMessage: StoredMessage;
      replacedMessageIds: string[];
      contextItems: ContextItem[];
    };

export function toChatMessage(m: StoredMessage): ChatMessage {
  return {
    id: m.id, role: m.role, content: m.content, citations: m.citations || [], meta: m.meta,
    createdAt: m.createdAt || m.created_at || new Date().toISOString(),
  };
}

export interface AskInput {
  message: string;
  internet: boolean;
  regenerate?: boolean;
  files?: File[];
}

/**
 * Asks the chat agent and calls `onEvent` for each event as it arrives (progress, sources,
 * the stored answer). Resolves when the stream ends; throws when the request is refused.
 */
export async function askChat(chatId: string, input: AskInput, onEvent: (e: AskEvent) => void): Promise<void> {
  const form = new FormData();
  form.append('message', input.message);
  form.append('internet', input.internet ? 'true' : 'false');
  if (input.regenerate) form.append('regenerate', 'true');
  for (const f of input.files || []) form.append('files', f, f.name);

  const res = await fetch(`/api/chats/${chatId}/ask`, { method: 'POST', body: form });
  if (!res.ok || !res.body) {
    throw new Error(apiErrorMessage(await readJson(res), 'The question could not be sent'));
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  const flush = (line: string) => {
    if (!line.trim()) return;
    try {
      onEvent(JSON.parse(line) as AskEvent);
    } catch {
      // A partial or foreign line: skip it
    }
  };
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let nl = buffer.indexOf('\n');
    while (nl >= 0) {
      flush(buffer.slice(0, nl));
      buffer = buffer.slice(nl + 1);
      nl = buffer.indexOf('\n');
    }
  }
  flush(buffer + decoder.decode());
}

/** One result of /api/search/smart (local or internet). */
interface SearchHit {
  id?: string;
  sourceId?: string;
  title?: string;
  snippet?: string;
  relevanceScore?: number;
  fileType?: string;
  pageNum?: number;
  startTime?: number;
  url?: string;
  thumbnail?: string;
  author?: string;
  domain?: string;
  publishedDate?: string;
  relPath?: string;
  libraryName?: string;
}

interface SmartSearchResponse {
  local?: Record<'documents' | 'videos' | 'audio' | 'images', SearchHit[] | undefined>;
  internet?: Partial<Record<'web' | 'news' | 'papers' | 'videos' | 'images', SearchHit[]>>;
}

const cleanSid = (h: SearchHit) => String(h.sourceId || h.id || '').replace(/^src-/, '');

/** Smart-search results as context items: local by relevance, then the internet. */
export function searchHitsToContext(data: SmartSearchResponse): ContextItem[] {
  const local = data.local || ({} as SmartSearchResponse['local'] & object);
  const out: ContextItem[] = [];
  const localItem = (h: SearchHit, type: ContextItem['type'], fallback: string): ContextItem => ({
    id: h.id || `${type}-${cleanSid(h)}`,
    type,
    title: h.title || fallback,
    snippet: h.snippet || '',
    relevanceScore: h.relevanceScore,
    metadata: {
      sourceId: cleanSid(h), fileType: h.fileType, page: h.pageNum, timestamp: h.startTime,
      relPath: h.relPath, libraryName: h.libraryName, thumbnail: h.thumbnail,
    },
  });
  (local?.documents || []).forEach((h) => out.push(localItem(h, 'document', 'Document')));
  (local?.videos || []).forEach((h) => out.push(localItem(h, 'video', 'Video')));
  (local?.audio || []).forEach((h) => out.push(localItem(h, 'audio', 'Audio recording')));
  (local?.images || []).forEach((h) => out.push(localItem(h, 'image', 'Image')));
  out.sort((a, b) => (b.relevanceScore || 0) - (a.relevanceScore || 0));

  const net = data.internet || {};
  const webItem = (h: SearchHit, type: ContextItem['type'], fallback: string, prefix: string): ContextItem => ({
    id: h.id || `${prefix}-${Math.random().toString(36).slice(2, 9)}`,
    type,
    title: h.title || fallback,
    snippet: h.snippet || '',
    relevanceScore: h.relevanceScore || 0.9,
    metadata: {
      url: h.url, domain: h.domain, author: h.author, publishedDate: h.publishedDate,
      thumbnail: h.thumbnail, isInternet: true,
    },
  });
  (net.videos || []).forEach((h) => out.push(webItem(h, 'video', 'Online video', 'yt')));
  (net.web || []).forEach((h) => out.push(webItem(h, 'web', 'Web page', 'web')));
  (net.news || []).forEach((h) => out.push(webItem(h, 'web', 'News article', 'news')));
  (net.papers || []).forEach((h) => out.push(webItem(h, 'document', 'Paper', 'paper')));
  (net.images || []).forEach((h) => out.push(webItem(h, 'image', 'Online image', 'img')));
  return out;
}

/** Runs a search for the sources sidebar. */
export async function searchForSources(query: string, internet: boolean): Promise<ContextItem[]> {
  const form = new FormData();
  form.append('query', query);
  form.append('relativeThreshold', '0.20');
  form.append('enableInternet', internet ? 'true' : 'false');
  const res = await fetch('/api/search/smart', { method: 'POST', body: form });
  if (!res.ok) throw new Error(apiErrorMessage(await readJson(res), 'The search failed'));
  return searchHitsToContext(await res.json());
}

/** Builds the report PDF of the chosen answers and saves it. */
export async function downloadReport(chatId: string, messageIds: string[], title?: string): Promise<void> {
  const res = await fetch(`/api/chats/${chatId}/export/pdf`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ messageIds, title: title?.trim() || undefined }),
  });
  if (!res.ok) throw new Error(apiErrorMessage(await readJson(res), 'The report could not be made'));
  const blob = await res.blob();
  const disposition = res.headers.get('content-disposition') || '';
  const name = /filename="([^"]+)"/.exec(disposition)?.[1] || 'report.pdf';
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
