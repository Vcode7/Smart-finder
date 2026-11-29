'use client';
// src/components/chat/ExportPdfDialog.tsx — chosen answers as one report PDF

import { useState } from 'react';
import { FileDown, Loader2 } from 'lucide-react';
import { toast } from 'sonner';
import { downloadReport } from '@/lib/chat/ask';
import ChatDialog, { fieldClass, primaryButtonClass, primaryButtonStyle, secondaryButtonClass } from './ChatDialog';

interface ExportPdfDialogProps {
  open: boolean;
  chatId: string | null;
  messageIds: string[];
  onClose: () => void;
  onDone?: () => void;
}

export default function ExportPdfDialog({ open, chatId, messageIds, onClose, onDone }: ExportPdfDialogProps) {
  const [title, setTitle] = useState('');
  const [busy, setBusy] = useState(false);
  const count = messageIds.length;

  const download = async () => {
    if (!chatId || count === 0) return;
    setBusy(true);
    try {
      await downloadReport(chatId, messageIds, title);
      toast.success('Report downloaded');
      onDone?.();
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'The report could not be made');
    } finally {
      setBusy(false);
    }
  };

  return (
    <ChatDialog
      open={open}
      title="Download report (PDF)"
      description={`${count} answer${count === 1 ? '' : 's'} as one report: cover page, contents, a section per answer and the sources. Your questions are not included.`}
      onClose={onClose}
      footer={
        <>
          <button type="button" className={secondaryButtonClass} onClick={onClose}>Cancel</button>
          <button
            type="button"
            className={primaryButtonClass}
            style={primaryButtonStyle}
            onClick={download}
            disabled={busy || count === 0}
          >
            {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <FileDown className="w-3.5 h-3.5" />}
            {busy ? 'Making the report…' : 'Download PDF'}
          </button>
        </>
      }
    >
      <label className="block space-y-1">
        <span className="text-xs font-semibold" style={{ color: 'var(--text-secondary)' }}>Report title (optional)</span>
        <input
          className={fieldClass}
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="Leave empty to name it from the answers"
          maxLength={160}
          autoFocus
          onKeyDown={(e) => { if (e.key === 'Enter') download(); }}
        />
      </label>
    </ChatDialog>
  );
}
