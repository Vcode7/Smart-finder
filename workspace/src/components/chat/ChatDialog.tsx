'use client';
// src/components/chat/ChatDialog.tsx — small modal shell used by the chat's dialogs

import { useEffect, type ReactNode } from 'react';
import { X } from 'lucide-react';

interface ChatDialogProps {
  open: boolean;
  title: string;
  description?: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
}

export default function ChatDialog({ open, title, description, onClose, children, footer }: ChatDialogProps) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;
  return (
    <div className="fixed inset-0 z-[70] flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-black/55 backdrop-blur-[2px]" onClick={onClose} />
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="relative w-full max-w-lg rounded-3xl shadow-2xl flex flex-col max-h-[88vh]"
        style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}
      >
        <div className="flex items-start justify-between gap-3 px-5 pt-5 pb-3">
          <div>
            <h2 className="text-base font-bold" style={{ color: 'var(--text-primary)' }}>{title}</h2>
            {description && <p className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>{description}</p>}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-xl hover:bg-[var(--bg-hover)]"
            style={{ color: 'var(--text-muted)' }}
            aria-label="Close"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
        <div className="px-5 pb-4 overflow-y-auto space-y-3">{children}</div>
        {footer && (
          <div className="px-5 py-3.5 flex justify-end gap-2" style={{ borderTop: '1px solid var(--border)' }}>
            {footer}
          </div>
        )}
      </div>
    </div>
  );
}

export const fieldClass =
  'w-full rounded-xl px-3 py-2 text-sm outline-none bg-[var(--bg-base)] border border-[var(--border)] focus:border-[var(--accent)] text-[var(--text-primary)]';
export const primaryButtonClass =
  'px-4 py-2 rounded-xl text-xs font-bold text-white disabled:opacity-50 flex items-center gap-1.5';
export const primaryButtonStyle = { background: 'linear-gradient(135deg, #1e3a8a 0%, #7b1e1e 100%)' };
export const secondaryButtonClass =
  'px-4 py-2 rounded-xl text-xs font-semibold border border-[var(--border)] hover:bg-[var(--bg-hover)] text-[var(--text-secondary)]';
