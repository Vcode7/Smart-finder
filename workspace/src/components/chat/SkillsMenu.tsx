'use client';
// src/components/chat/SkillsMenu.tsx — run, rename or delete saved skills

import { useEffect, useRef, useState } from 'react';
import { Check, Pencil, Search, Sparkles, Trash2, X, Globe } from 'lucide-react';
import { toast } from 'sonner';
import { useChatStore, type Skill } from '@/store/chat';
import { apiErrorMessage, readJson } from '@/lib/utils/api';

interface SkillsMenuProps {
  onPick: (skill: Skill) => void;
  disabled?: boolean;
}

export default function SkillsMenu({ onPick, disabled }: SkillsMenuProps) {
  const { skills, loadSkills, setSkills } = useChatStore();
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState('');
  const [editing, setEditing] = useState<string | null>(null);
  const [draftName, setDraftName] = useState('');
  const boxRef = useRef<HTMLDivElement>(null);

  useEffect(() => { loadSkills(); }, [loadSkills]);

  // Close on a click outside
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const shown = skills.filter((s) => {
    const q = filter.trim().toLowerCase();
    return !q || s.name.toLowerCase().includes(q) || s.prompt.toLowerCase().includes(q)
      || s.description.toLowerCase().includes(q);
  });

  const rename = async (skill: Skill) => {
    const name = draftName.trim();
    setEditing(null);
    if (!name || name === skill.name) return;
    const res = await fetch(`/api/skills/${skill.id}`, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }),
    });
    if (!res.ok) {
      toast.error(apiErrorMessage(await readJson(res), 'The skill could not be renamed'));
      return;
    }
    setSkills(skills.map((s) => (s.id === skill.id ? { ...s, name } : s)));
  };

  const remove = async (skill: Skill) => {
    if (!window.confirm(`Delete the skill “${skill.name}”?`)) return;
    const res = await fetch(`/api/skills/${skill.id}`, { method: 'DELETE' });
    if (!res.ok) {
      toast.error(apiErrorMessage(await readJson(res), 'The skill could not be deleted'));
      return;
    }
    setSkills(skills.filter((s) => s.id !== skill.id));
  };

  const pick = (skill: Skill) => {
    setOpen(false);
    onPick(skill);
    // Recently used skills come first next time
    fetch(`/api/skills/${skill.id}`, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ used: true }),
    }).then(() => loadSkills()).catch(() => {});
  };

  return (
    <div className="relative" ref={boxRef}>
      <button
        type="button"
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
        className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-xl text-xs font-semibold transition-all border disabled:opacity-50 ${
          open
            ? 'bg-amber-500/15 text-amber-400 border-amber-500/40'
            : 'bg-[var(--bg-base)] text-muted-foreground border-[var(--border)] hover:text-[var(--text-primary)]'
        }`}
        title="Saved skills: prompts you can run again"
        aria-expanded={open}
      >
        <Sparkles className="w-3.5 h-3.5" />
        <span>Skills{skills.length ? ` (${skills.length})` : ''}</span>
      </button>

      {open && (
        <div
          className="absolute bottom-full mb-2 left-0 z-40 w-[min(360px,calc(100vw-2rem))] rounded-2xl shadow-2xl overflow-hidden"
          style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}
        >
          <div className="flex items-center gap-2 px-3 py-2" style={{ borderBottom: '1px solid var(--border)' }}>
            <Search className="w-3.5 h-3.5" style={{ color: 'var(--text-muted)' }} />
            <input
              autoFocus
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder="Find a skill"
              className="flex-1 bg-transparent text-xs outline-none"
              style={{ color: 'var(--text-primary)' }}
            />
          </div>
          <div className="max-h-72 overflow-y-auto py-1">
            {shown.length === 0 && (
              <p className="px-4 py-6 text-center text-xs" style={{ color: 'var(--text-muted)' }}>
                {skills.length === 0
                  ? 'No skills yet. Use “Save as skill” under a question to keep it.'
                  : 'No skill matches.'}
              </p>
            )}
            {shown.map((s) => (
              <div key={s.id} className="group flex items-start gap-2 px-3 py-2 hover:bg-[var(--bg-hover)]">
                {editing === s.id ? (
                  <div className="flex-1 flex items-center gap-1">
                    <input
                      autoFocus
                      value={draftName}
                      onChange={(e) => setDraftName(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') rename(s);
                        if (e.key === 'Escape') setEditing(null);
                      }}
                      className="flex-1 text-xs rounded-lg px-2 py-1 bg-[var(--bg-base)] border border-[var(--border)] outline-none"
                      style={{ color: 'var(--text-primary)' }}
                    />
                    <button type="button" onClick={() => rename(s)} className="p-1 text-emerald-400" aria-label="Save name">
                      <Check className="w-3.5 h-3.5" />
                    </button>
                    <button type="button" onClick={() => setEditing(null)} className="p-1" style={{ color: 'var(--text-muted)' }} aria-label="Cancel">
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                ) : (
                  <>
                    <button type="button" onClick={() => pick(s)} className="flex-1 min-w-0 text-left">
                      <span className="flex items-center gap-1.5 text-xs font-semibold" style={{ color: 'var(--text-primary)' }}>
                        <span className="truncate">{s.name}</span>
                        {s.internet && <Globe className="w-3 h-3 text-emerald-400 flex-shrink-0" aria-label="Uses the internet" />}
                      </span>
                      <span className="block text-[11px] line-clamp-2 mt-0.5" style={{ color: 'var(--text-muted)' }}>
                        {s.description || s.prompt}
                      </span>
                    </button>
                    <div className="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100">
                      <button
                        type="button"
                        onClick={() => { setEditing(s.id); setDraftName(s.name); }}
                        className="p-1 rounded-lg hover:bg-[var(--bg-base)]"
                        style={{ color: 'var(--text-muted)' }}
                        aria-label={`Rename ${s.name}`}
                      >
                        <Pencil className="w-3 h-3" />
                      </button>
                      <button
                        type="button"
                        onClick={() => remove(s)}
                        className="p-1 rounded-lg hover:bg-red-500/10 text-red-400"
                        aria-label={`Delete ${s.name}`}
                      >
                        <Trash2 className="w-3 h-3" />
                      </button>
                    </div>
                  </>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
