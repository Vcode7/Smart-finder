'use client';
// src/components/chat/SaveSkillDialog.tsx — save a prompt as a skill to run again later

import { useState } from 'react';
import { Loader2, Sparkles } from 'lucide-react';
import { toast } from 'sonner';
import { useChatStore } from '@/store/chat';
import { apiErrorMessage, readJson } from '@/lib/utils/api';
import ChatDialog, { fieldClass, primaryButtonClass, primaryButtonStyle, secondaryButtonClass } from './ChatDialog';

interface SaveSkillDialogProps {
  open: boolean;
  prompt: string;
  onClose: () => void;
}

/** A name from the first words of the prompt. */
const suggestName = (prompt: string) => {
  const words = prompt.replace(/\s+/g, ' ').trim().split(' ').slice(0, 5).join(' ');
  return words.length > 0 ? words.charAt(0).toUpperCase() + words.slice(1) : '';
};

export default function SaveSkillDialog({ open, prompt, onClose }: SaveSkillDialogProps) {
  // Remounted per prompt by the caller (key), so the fields start from it
  const internetOn = useChatStore((s) => s.enableInternetSources);
  const loadSkills = useChatStore((s) => s.loadSkills);
  const [name, setName] = useState(() => suggestName(prompt));
  const [description, setDescription] = useState('');
  const [text, setText] = useState(prompt);
  const [internet, setInternet] = useState(internetOn);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    setSaving(true);
    try {
      const res = await fetch('/api/skills', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, description, prompt: text, internet }),
      });
      if (!res.ok) throw new Error(apiErrorMessage(await readJson(res), 'The skill could not be saved'));
      await loadSkills();
      toast.success(`Saved skill “${name.trim()}”`);
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'The skill could not be saved');
    } finally {
      setSaving(false);
    }
  };

  return (
    <ChatDialog
      open={open}
      title="Save as skill"
      description="Run this prompt again from the Skills menu to get the same kind of result."
      onClose={onClose}
      footer={
        <>
          <button type="button" className={secondaryButtonClass} onClick={onClose}>Cancel</button>
          <button
            type="button"
            className={primaryButtonClass}
            style={primaryButtonStyle}
            onClick={save}
            disabled={saving || !name.trim() || !text.trim()}
          >
            {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
            Save skill
          </button>
        </>
      }
    >
      <label className="block space-y-1">
        <span className="text-xs font-semibold" style={{ color: 'var(--text-secondary)' }}>Name</span>
        <input className={fieldClass} value={name} onChange={(e) => setName(e.target.value)} maxLength={80} autoFocus />
      </label>
      <label className="block space-y-1">
        <span className="text-xs font-semibold" style={{ color: 'var(--text-secondary)' }}>Description (optional)</span>
        <input className={fieldClass} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={300} />
      </label>
      <label className="block space-y-1">
        <span className="text-xs font-semibold" style={{ color: 'var(--text-secondary)' }}>Prompt</span>
        <textarea className={`${fieldClass} min-h-[120px] resize-y`} value={text} onChange={(e) => setText(e.target.value)} />
        <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
          Write <code className="font-mono">{'{{input}}'}</code> where the skill should ask for something new each
          time, for example: “List the events {'{{input}}'} attended and summarise each”.
        </span>
      </label>
      <label className="flex items-center gap-2 text-xs" style={{ color: 'var(--text-secondary)' }}>
        <input type="checkbox" checked={internet} onChange={(e) => setInternet(e.target.checked)} />
        Turn on internet search when this skill runs
      </label>
    </ChatDialog>
  );
}
