'use client';
// src/components/chat/ChatInterface.tsx — research chat: the user asks (with files, if any) and the AI
// decides whether to search the libraries (and the internet, when switched on), reads what it found,
// and answers. Sources can be edited in the sidebar and the answer regenerated from them; prompts can
// be saved as skills; answers can be downloaded as a report PDF.

import { useState, useRef, useEffect, ChangeEvent, DragEvent } from 'react';
import { motion } from 'framer-motion';
import {
  Send, Sparkles, Bot, Loader2, Globe, Database, Paperclip, FileText, X, CheckCircle2, Search,
  BookOpen, ListChecks, FileDown, UserSearch, Film, Circle,
} from 'lucide-react';
import { useChatStore, type ChatMessage, type Skill } from '@/store/chat';
import ContextPanel from './ContextPanel';
import InteractiveMessageItem from './InteractiveMessageItem';
import SkillsMenu from './SkillsMenu';
import SaveSkillDialog from './SaveSkillDialog';
import ExportPdfDialog from './ExportPdfDialog';
import DocumentMetadataModal from '@/components/modals/DocumentMetadataModal';
import { toast } from 'sonner';
import { askChat, toChatMessage, type AskStep } from '@/lib/chat/ask';
import { useWarmModels } from '@/hooks/useWarmModels';

interface AttachedFile {
  id: string;
  file: File;
  name: string;
  size: number;
  previewUrl?: string;
  type: string;
}

const ACCEPT = 'image/*,audio/*,video/*,.pdf,.docx,.doc,.pptx,.ppt,.xlsx,.xls,.csv,.txt,.md,.rtf,.odt';
const PLACEHOLDER = '{{input}}';

const errorText = (err: unknown, fallback: string) => (err instanceof Error && err.message ? err.message : fallback);

let tempSeq = 0;
/** Id of an optimistic message until the server returns the stored one. */
const newTempId = () => `temp-${Date.now()}-${++tempSeq}`;

const kindOf = (mime: string) =>
  mime.startsWith('image/') ? 'image' : mime.startsWith('video/') ? 'video' : mime.startsWith('audio/') ? 'audio' : 'document';

const STEPS: { key: AskStep; label: string; icon: typeof Search }[] = [
  { key: 'planning', label: 'Plan', icon: Sparkles },
  { key: 'searching', label: 'Search', icon: Search },
  { key: 'reading', label: 'Read', icon: BookOpen },
  { key: 'writing', label: 'Write', icon: FileText },
];

/** Live progress of an answer: plan → search → read → write. */
function AskProgress({ step, detail }: { step: AskStep; detail: string }) {
  const current = STEPS.findIndex((s) => s.key === step);
  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      className="flex gap-3"
      role="status"
      aria-live="polite"
      aria-label="Answer progress"
    >
      <div
        className="w-9 h-9 rounded-2xl flex-shrink-0 flex items-center justify-center shadow-md"
        style={{ background: 'linear-gradient(135deg, #1e3a8a 0%, #7b1e1e 100%)' }}
      >
        <Bot className="w-4 h-4 text-white" />
      </div>
      <div className="px-4 py-3 rounded-3xl space-y-2 min-w-0" style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
        <div className="flex items-center gap-1.5 flex-wrap">
          {STEPS.map((s, i) => {
            const done = current > i;
            const active = current === i;
            const Icon = s.icon;
            return (
              <span key={s.key} className="flex items-center gap-1.5">
                <span
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold border ${
                    active
                      ? 'bg-cyan-500/15 text-cyan-400 border-cyan-500/40'
                      : done
                      ? 'text-emerald-400 border-emerald-500/30'
                      : 'text-zinc-500 border-[var(--border)]'
                  }`}
                >
                  {active ? <Loader2 className="w-3 h-3 animate-spin" /> : done ? <CheckCircle2 className="w-3 h-3" /> : <Icon className="w-3 h-3" />}
                  {s.label}
                </span>
                {i < STEPS.length - 1 && <Circle className="w-1 h-1 text-zinc-600 fill-current" />}
              </span>
            );
          })}
        </div>
        <p className="text-xs" style={{ color: 'var(--text-secondary)' }}>{detail}</p>
      </div>
    </motion.div>
  );
}

export default function ChatInterface() {
  useWarmModels();
  const [input, setInput] = useState('');
  const [inspectSourceId, setInspectSourceId] = useState<string | null>(null);
  const [inspectTimestamp, setInspectTimestamp] = useState<number | undefined>(undefined);

  const [attachedFiles, setAttachedFiles] = useState<AttachedFile[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const [progress, setProgress] = useState<{ step: AskStep; detail: string } | null>(null);
  const [skillPrompt, setSkillPrompt] = useState<string | null>(null);
  const [exportIds, setExportIds] = useState<string[] | null>(null);

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const attachedFilesRef = useRef<AttachedFile[]>([]);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const {
    activeChatId,
    setActiveChatId,
    messages,
    setMessages,
    isSending,
    sendingChatId,
    setSending,
    addMessage,
    activeContext,
    setChatContext,
    isLoading: isLoadingChat,
    setLoading: setLoadingChat,
    createChat,
    refreshChats,
    enableInternetSources,
    setEnableInternetSources,
    selectionMode,
    setSelectionMode,
    selectedMessageIds,
    toggleSelected,
  } = useChatStore();
  // Waiting for an answer in the chat on screen (another chat may still be answering)
  const isTyping = isSending && sendingChatId === activeChatId;

  const [isContextOpen, setIsContextOpen] = useState(activeContext.length > 0);
  // Open the sources drawer whenever sources are added
  const [contextCount, setContextCount] = useState(activeContext.length);
  if (activeContext.length !== contextCount) {
    setContextCount(activeContext.length);
    if (activeContext.length > contextCount) setIsContextOpen(true);
  }

  useEffect(() => {
    attachedFilesRef.current = attachedFiles;
  }, [attachedFiles]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isTyping, progress?.step]);

  // Release attachment preview object URLs on unmount
  useEffect(() => () => {
    attachedFilesRef.current.forEach((f) => { if (f.previewUrl) URL.revokeObjectURL(f.previewUrl); });
  }, []);

  const clearAttachments = () => {
    attachedFilesRef.current.forEach((f) => { if (f.previewUrl) URL.revokeObjectURL(f.previewUrl); });
    setAttachedFiles([]);
  };

  // Load the messages and sources of the chat being opened
  useEffect(() => {
    if (!activeChatId) return;
    let current = true;
    setLoadingChat(true);
    fetch(`/api/chats/${activeChatId}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!current || !data) return;
        // While this chat's message is being answered, its optimistic list is newer
        if (Array.isArray(data.messages) && useChatStore.getState().sendingChatId !== activeChatId) {
          setMessages(data.messages);
        }
        if (Array.isArray(data.contextItems)) setChatContext(activeChatId, data.contextItems);
      })
      .catch(() => { /* keep what is shown; the chat reloads when reopened */ })
      .finally(() => { if (current) setLoadingChat(false); });
    return () => { current = false; };
  }, [activeChatId, setMessages, setChatContext, setLoadingChat]);

  /** The server's copy of a chat (after an answer failed half-way). */
  const reloadChat = async (chatId: string) => {
    try {
      const res = await fetch(`/api/chats/${chatId}`);
      if (!res.ok) return;
      const data = await res.json();
      if (useChatStore.getState().activeChatId === chatId) setMessages(data.messages || []);
      setChatContext(chatId, data.contextItems || []);
    } catch {
      // keep what is shown
    }
  };

  // File attachments
  const addFiles = (files: File[]) => {
    const newItems: AttachedFile[] = files.map((file) => ({
      id: `att-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      file,
      name: file.name,
      size: file.size,
      previewUrl: file.type.startsWith('image/') ? URL.createObjectURL(file) : undefined,
      type: file.type || 'application/octet-stream',
    }));
    setAttachedFiles((prev) => [...prev, ...newItems]);
  };

  const handleFileSelect = (e: ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files.length > 0) addFiles(Array.from(e.target.files));
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  const removeAttachedFile = (id: string) => {
    setAttachedFiles((prev) => {
      const item = prev.find((f) => f.id === id);
      if (item?.previewUrl) URL.revokeObjectURL(item.previewUrl);
      return prev.filter((f) => f.id !== id);
    });
  };

  const handleDragOver = (e: DragEvent) => { e.preventDefault(); setIsDragging(true); };
  const handleDragLeave = () => setIsDragging(false);
  const handleDrop = (e: DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) addFiles(Array.from(e.dataTransfer.files));
  };

  // The server chat is created with its first message (or its first hand-picked source)
  const ensureChat = async (title: string): Promise<string | null> => {
    if (activeChatId) return activeChatId;
    try {
      const chat = await createChat(title);
      setActiveChatId(chat.id);
      return chat.id;
    } catch {
      toast.error('Failed to start a chat');
      return null;
    }
  };

  // A send in another chat may have started since; only clear this chat's marker
  const endSending = (chatId: string) => {
    if (useChatStore.getState().sendingChatId === chatId) setSending(false);
  };

  /** Asks the agent; with `regenerate`, answers the last question again from the current sources. */
  const runAsk = async (text: string, opts: { regenerate?: boolean } = {}) => {
    const regenerate = Boolean(opts.regenerate);
    const files = regenerate ? [] : attachedFiles.map((a) => a.file);
    const message = text.trim();
    if (!regenerate && !message && files.length === 0) return;
    if (isTyping) return;
    if (message.includes(PLACEHOLDER)) {
      toast.error(`Replace ${PLACEHOLDER} in the prompt first`);
      return;
    }

    const chatId = await ensureChat(message || files[0]?.name || 'New Chat');
    if (!chatId) return;

    const tempId = newTempId();
    if (!regenerate) {
      addMessage({
        id: tempId,
        role: 'user',
        content: message || `Summarise the attached file${files.length > 1 ? 's' : ''}.`,
        meta: { attachments: attachedFiles.map((a) => ({ name: a.name, kind: kindOf(a.type), size: a.size })) },
        createdAt: new Date().toISOString(),
      });
      setInput('');
      clearAttachments();
      if (inputRef.current) inputRef.current.style.height = 'auto';
    }
    setSending(true, chatId);
    setProgress(
      regenerate
        ? { step: 'reading', detail: 'Reading the current sources again' }
        : files.length
        ? { step: 'reading', detail: `Reading ${files.length} attached file${files.length > 1 ? 's' : ''}` }
        : { step: 'planning', detail: 'Deciding how to answer' }
    );

    let finished = false;
    try {
      await askChat(chatId, { message, internet: enableInternetSources, regenerate, files }, (ev) => {
        if (ev.type === 'status') {
          setProgress({ step: ev.step, detail: ev.detail });
        } else if (ev.type === 'sources') {
          setChatContext(chatId, ev.items);
        } else if (ev.type === 'error') {
          toast.error(ev.detail || 'The answer could not be written');
        } else if (ev.type === 'done') {
          finished = true;
          setChatContext(chatId, ev.contextItems || []);
          const s = useChatStore.getState();
          if (s.activeChatId !== chatId) return;      // another chat is open; this one is on the server
          const drop = new Set([tempId, ...(ev.replacedMessageIds || [])]);
          const kept: ChatMessage[] = s.messages.filter((m) => !drop.has(m.id));
          const next = regenerate ? kept : [...kept, toChatMessage(ev.userMessage)];
          setMessages([...next, toChatMessage(ev.assistantMessage)]);
          const warnings = ev.assistantMessage.meta?.warnings || [];
          if (warnings.length) toast.warning(warnings[0]);
        }
      });
      if (!finished) await reloadChat(chatId);
      refreshChats();
    } catch (err) {
      toast.error(errorText(err, 'The question could not be sent. Please check the connection.'));
      await reloadChat(chatId);
    } finally {
      endSending(chatId);
      setProgress(null);
    }
  };

  const handleSubmit = () => {
    runAsk(input);
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  const resizeInput = () => {
    const t = inputRef.current;
    if (!t) return;
    t.style.height = 'auto';
    t.style.height = Math.min(t.scrollHeight, 160) + 'px';
  };

  // A skill fills the input; {{input}} is selected so typing replaces it
  const applySkill = (skill: Skill) => {
    setEnableInternetSources(skill.internet);
    setInput(skill.prompt);
    requestAnimationFrame(() => {
      const el = inputRef.current;
      if (!el) return;
      resizeInput();
      el.focus();
      const at = skill.prompt.indexOf(PLACEHOLDER);
      if (at >= 0) el.setSelectionRange(at, at + PLACEHOLDER.length);
      else el.setSelectionRange(skill.prompt.length, skill.prompt.length);
    });
    toast.info(skill.prompt.includes(PLACEHOLDER)
      ? `“${skill.name}”: type over ${PLACEHOLDER}, then press Enter`
      : `“${skill.name}” is ready: attach files if needed, then press Enter`);
  };

  const hasMessages = messages.length > 0;
  const openingChat = isLoadingChat && !hasMessages && Boolean(activeChatId);
  const answers = messages.filter((m) => m.role === 'assistant' && !m.id.startsWith('temp-'));
  const lastMessage = messages[messages.length - 1];
  const latestAnswerId = lastMessage?.role === 'assistant' ? lastMessage.id : null;
  const canRegenerate = Boolean(activeChatId) && messages.some((m) => m.role === 'user') && !isTyping;
  const allSelected = answers.length > 0 && answers.every((a) => selectedMessageIds.includes(a.id));

  return (
    <div className="flex h-full min-h-0 overflow-hidden relative">
      {/* Main chat column */}
      <div className="flex-1 flex flex-col min-w-0 h-full">
        {openingChat && (
          <div className="flex-1 flex items-center justify-center gap-2 text-sm" style={{ color: 'var(--text-muted)' }}>
            <Loader2 className="w-4 h-4 animate-spin" style={{ color: 'var(--accent)' }} />
            Loading conversation…
          </div>
        )}

        {/* Empty state */}
        {!hasMessages && !openingChat && (
          <div className="flex-1 flex flex-col items-center justify-center px-6 sm:px-8 text-center overflow-y-auto py-8">
            <motion.div
              initial={{ opacity: 0, scale: 0.95 }}
              animate={{ opacity: 1, scale: 1 }}
              transition={{ type: 'spring', bounce: 0.2 }}
              className="max-w-2xl mx-auto space-y-6"
            >
              <div className="flex flex-col items-center gap-3">
                <div
                  className="w-16 h-16 rounded-3xl flex items-center justify-center shadow-2xl"
                  style={{
                    background: 'linear-gradient(135deg, #1e3a8a 0%, #7b1e1e 50%, #e8790c 100%)',
                    boxShadow: '0 0 50px rgba(30,58,138,0.35)',
                  }}
                >
                  <Sparkles className="w-8 h-8 text-white" />
                </div>
              </div>

              <div className="space-y-3">
                <h2 className="text-2xl sm:text-3xl font-extrabold tracking-tight" style={{ color: 'var(--text-primary)' }}>
                  Ask about your collection
                </h2>
                <p className="text-sm sm:text-base leading-relaxed max-w-xl mx-auto" style={{ color: 'var(--text-secondary)' }}>
                  Ask a question, attach a photo, document or recording, and the AI decides when to search your
                  libraries{enableInternetSources ? ' and the internet' : ''}. Long videos and documents are read in parts.
                </p>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 max-w-xl mx-auto pt-2 text-left">
                {[
                  { icon: UserSearch, text: 'Which events has the person in this photo attended? Summarise each event.', attach: true },
                  { icon: Film, text: 'Summarise the key points of the attached recording, with times.', attach: true },
                  { icon: ListChecks, text: 'List the decisions recorded in my documents about the annual budget.', attach: false },
                  { icon: BookOpen, text: 'Build a timeline of the project from my files.', attach: false },
                ].map((s) => {
                  const Icon = s.icon;
                  return (
                    <motion.button
                      key={s.text}
                      whileHover={{ scale: 1.015, y: -2 }}
                      whileTap={{ scale: 0.985 }}
                      onClick={() => {
                        setInput(s.text);
                        requestAnimationFrame(() => { resizeInput(); inputRef.current?.focus(); });
                        if (s.attach) fileInputRef.current?.click();
                      }}
                      className="flex items-start gap-3 p-3.5 rounded-2xl text-left text-xs transition-all shadow-sm group hover:border-cyan-500/40"
                      style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text-secondary)' }}
                    >
                      <div className="p-2 rounded-xl bg-cyan-500/10 text-cyan-400 flex-shrink-0 group-hover:bg-cyan-500/20 transition-colors">
                        <Icon className="w-4 h-4" />
                      </div>
                      <span className="leading-relaxed font-medium group-hover:text-[var(--text-primary)] transition-colors">
                        {s.text}
                        {s.attach && <span className="block text-[10px] mt-1 text-cyan-400">Attach a file first</span>}
                      </span>
                    </motion.button>
                  );
                })}
              </div>
            </motion.div>
          </div>
        )}

        {/* Select-for-report bar */}
        {hasMessages && answers.length > 0 && (
          <div className="flex items-center justify-end gap-2 px-4 sm:px-8 pt-3 flex-wrap">
            {selectionMode ? (
              <>
                <span className="text-xs font-semibold mr-auto" style={{ color: 'var(--text-secondary)' }}>
                  {selectedMessageIds.length} of {answers.length} answer{answers.length === 1 ? '' : 's'} selected
                </span>
                <button
                  type="button"
                  onClick={() => {
                    if (allSelected) setSelectionMode(true);
                    else answers.forEach((a) => { if (!selectedMessageIds.includes(a.id)) toggleSelected(a.id); });
                  }}
                  className="px-3 py-1.5 rounded-xl text-xs font-semibold border border-[var(--border)] hover:bg-[var(--bg-hover)]"
                  style={{ color: 'var(--text-secondary)' }}
                >
                  {allSelected ? 'Clear' : 'Select all'}
                </button>
                <button
                  type="button"
                  disabled={selectedMessageIds.length === 0}
                  onClick={() => setExportIds([...selectedMessageIds])}
                  className="px-3 py-1.5 rounded-xl text-xs font-bold text-white flex items-center gap-1.5 disabled:opacity-50"
                  style={{ background: 'linear-gradient(135deg, #1e3a8a 0%, #7b1e1e 100%)' }}
                >
                  <FileDown className="w-3.5 h-3.5" />
                  Download PDF ({selectedMessageIds.length})
                </button>
                <button
                  type="button"
                  onClick={() => setSelectionMode(false)}
                  className="p-1.5 rounded-xl hover:bg-[var(--bg-hover)]"
                  style={{ color: 'var(--text-muted)' }}
                  aria-label="Leave select mode"
                >
                  <X className="w-4 h-4" />
                </button>
              </>
            ) : (
              <button
                type="button"
                onClick={() => setSelectionMode(true)}
                className="px-3 py-1.5 rounded-xl text-xs font-semibold border border-[var(--border)] hover:bg-[var(--bg-hover)] flex items-center gap-1.5"
                style={{ color: 'var(--text-secondary)' }}
                title="Pick answers to download together as one report"
              >
                <ListChecks className="w-3.5 h-3.5" />
                Select answers for a report
              </button>
            )}
          </div>
        )}

        {/* Messages feed */}
        {hasMessages && (
          <div className="flex-1 overflow-y-auto px-4 sm:px-8 py-6 space-y-6">
            {messages.map((msg) => (
              <InteractiveMessageItem
                key={msg.id}
                msg={msg}
                onSendFollowup={(q) => runAsk(q)}
                onOpenSourceModal={(sourceId, timestamp) => {
                  setInspectSourceId(sourceId);
                  setInspectTimestamp(timestamp);
                }}
                selectable={selectionMode && msg.role === 'assistant' && !msg.id.startsWith('temp-')}
                selected={selectedMessageIds.includes(msg.id)}
                onToggleSelect={() => toggleSelected(msg.id)}
                onRegenerate={msg.id === latestAnswerId ? () => runAsk('', { regenerate: true }) : undefined}
                onDownloadPdf={msg.role === 'assistant' && !msg.id.startsWith('temp-') ? () => setExportIds([msg.id]) : undefined}
                onSaveSkill={msg.role === 'user' ? (prompt) => setSkillPrompt(prompt) : undefined}
                busy={isTyping}
              />
            ))}

            {isTyping && progress && <AskProgress step={progress.step} detail={progress.detail} />}
            <div ref={messagesEndRef} />
          </div>
        )}

        {/* Input area */}
        <div className="flex-shrink-0 px-4 sm:px-8 pb-4">
          <div
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
            className={`rounded-3xl shadow-2xl transition-all ${isDragging ? 'ring-2 ring-cyan-400 bg-cyan-950/20' : ''}`}
            style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', boxShadow: '0 12px 40px rgba(0,0,0,0.4)' }}
          >
            {/* Toolbar: internet switch, skills, sources */}
            <div className="flex items-center justify-between px-4 py-2.5 flex-wrap gap-2" style={{ borderBottom: '1px solid var(--border)' }}>
              <div className="flex items-center gap-2 flex-wrap">
                <button
                  type="button"
                  role="switch"
                  aria-checked={enableInternetSources}
                  onClick={() => setEnableInternetSources(!enableInternetSources)}
                  className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-xl text-xs font-semibold transition-all border ${
                    enableInternetSources
                      ? 'bg-emerald-500/15 text-emerald-400 border-emerald-500/40'
                      : 'bg-[var(--bg-base)] text-muted-foreground border-[var(--border)] hover:text-[var(--text-primary)]'
                  }`}
                  title={enableInternetSources
                    ? 'The AI may also search the internet when it helps'
                    : 'Only your libraries are searched. Turn on to let the AI use the internet too'}
                >
                  <Globe className="w-3.5 h-3.5" />
                  <span>Internet: {enableInternetSources ? 'On' : 'Off'}</span>
                </button>

                <SkillsMenu onPick={applySkill} disabled={isTyping} />
              </div>

              {activeContext.length > 0 && (
                <button
                  onClick={() => setIsContextOpen(!isContextOpen)}
                  className="flex items-center gap-1.5 text-xs px-2.5 py-1 rounded-xl transition-all hover:bg-[var(--bg-hover)] border border-cyan-500/20 bg-cyan-500/10 text-cyan-400"
                  title="Show or hide the sources"
                >
                  <Database className="w-3.5 h-3.5" />
                  <span className="text-[11px] font-bold">{activeContext.length} Sources</span>
                </button>
              )}
            </div>

            {/* Attached files */}
            {attachedFiles.length > 0 && (
              <div className="px-4 pt-2.5 flex flex-wrap gap-2">
                {attachedFiles.map((f) => (
                  <div
                    key={f.id}
                    className="flex items-center gap-2 pl-2.5 pr-2 py-1 rounded-xl text-xs bg-[var(--bg-base)] border border-cyan-500/30 text-[var(--text-primary)] shadow-sm"
                  >
                    {f.previewUrl ? (
                      // eslint-disable-next-line @next/next/no-img-element -- blob: preview URL
                      <img src={f.previewUrl} alt={f.name} className="w-5 h-5 rounded object-cover" />
                    ) : (
                      <FileText className="w-4 h-4 text-cyan-400" />
                    )}
                    <span className="max-w-[150px] truncate font-medium">{f.name}</span>
                    <span className="text-[10px] text-muted-foreground font-mono">{(f.size / 1024).toFixed(0)} KB</span>
                    <button
                      type="button"
                      onClick={() => removeAttachedFile(f.id)}
                      className="p-0.5 rounded-full hover:bg-red-500/20 hover:text-red-400 text-muted-foreground transition-colors ml-1"
                      aria-label={`Remove ${f.name}`}
                    >
                      <X className="w-3 h-3" />
                    </button>
                  </div>
                ))}
              </div>
            )}

            {/* Text input row */}
            <div className="flex items-end gap-2 px-4 py-3">
              <input ref={fileInputRef} type="file" multiple accept={ACCEPT} onChange={handleFileSelect} className="hidden" />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="w-9 h-9 rounded-xl flex items-center justify-center text-muted-foreground hover:text-cyan-400 hover:bg-[var(--bg-hover)] transition-all flex-shrink-0"
                title="Attach photos, documents, audio or video"
              >
                <Paperclip className="w-4 h-4" />
              </button>

              <textarea
                ref={inputRef}
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={handleKeyDown}
                disabled={isTyping}
                placeholder="Ask anything about your files, or attach a photo, document or recording…"
                rows={1}
                className="flex-1 bg-transparent text-sm outline-none resize-none leading-relaxed placeholder:text-muted-foreground/50"
                style={{ color: 'var(--text-primary)', maxHeight: '160px', overflowY: 'auto' }}
                onInput={resizeInput}
              />

              <motion.button
                onClick={() => handleSubmit()}
                disabled={(!input.trim() && attachedFiles.length === 0) || isTyping}
                whileHover={{ scale: 1.05 }}
                whileTap={{ scale: 0.95 }}
                className="h-10 w-10 rounded-2xl flex items-center justify-center flex-shrink-0 shadow-md transition-all disabled:opacity-40 disabled:cursor-not-allowed"
                style={{
                  background: input.trim() || attachedFiles.length > 0
                    ? 'linear-gradient(135deg, #1e3a8a 0%, #7b1e1e 100%)'
                    : 'var(--bg-active)',
                }}
                title="Send"
                aria-label="Send"
              >
                {isTyping ? (
                  <Loader2 className="w-4 h-4 text-white animate-spin" />
                ) : (
                  <Send className="w-4 h-4" style={{ color: input.trim() || attachedFiles.length > 0 ? 'white' : 'var(--text-muted)' }} />
                )}
              </motion.button>
            </div>
          </div>
        </div>
      </div>

      {/* Sources sidebar */}
      <ContextPanel
        isOpen={isContextOpen}
        onToggle={() => setIsContextOpen(!isContextOpen)}
        ensureChat={ensureChat}
        onRegenerate={() => runAsk('', { regenerate: true })}
        canRegenerate={canRegenerate}
        isBusy={isTyping}
      />

      <DocumentMetadataModal
        sourceId={inspectSourceId}
        initialTimestamp={inspectTimestamp}
        isOpen={Boolean(inspectSourceId)}
        onClose={() => {
          setInspectSourceId(null);
          setInspectTimestamp(undefined);
        }}
      />

      {skillPrompt !== null && (
        <SaveSkillDialog key={skillPrompt} open prompt={skillPrompt} onClose={() => setSkillPrompt(null)} />
      )}
      <ExportPdfDialog
        key={(exportIds || []).join(',')}
        open={exportIds !== null}
        chatId={activeChatId}
        messageIds={exportIds || []}
        onClose={() => setExportIds(null)}
        onDone={() => { if (selectionMode) setSelectionMode(false); }}
      />
    </div>
  );
}
