'use client';
// src/app/auth/login/page.tsx — Premium animated login page

import { useState, useEffect, type FormEvent } from 'react';
import { useRouter } from 'next/navigation';
import Link from 'next/link';
import { motion } from 'framer-motion';
import { Mail, Lock, ArrowRight, Eye, EyeOff, Zap, Shield } from 'lucide-react';
import { useAuthStore, type AuthUser } from '@/store/auth';
import { toast } from 'sonner';
import { apiErrorMessage, readJson } from '@/lib/utils/api';
import { withBase } from '@/lib/base-path';

export default function LoginPage() {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const { setUser } = useAuthStore();
  const router = useRouter();
  const [allowSignup, setAllowSignup] = useState(false);
  const [allowAdminSignup, setAllowAdminSignup] = useState(false);

  useEffect(() => {
    fetch('/api/auth/config')
      .then((res) => (res.ok ? res.json() : null))
      .then((cfg) => {
        setAllowSignup(Boolean(cfg?.allowSignup));
        setAllowAdminSignup(Boolean(cfg?.allowAdminSignup));
      })
      .catch(() => { setAllowSignup(false); setAllowAdminSignup(false); });
  }, []);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!email.trim() || !password.trim()) return;

    setIsLoading(true);
    try {
      const res = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password }),
      });
      const data = await readJson<{ user: AuthUser }>(res);

      if (!res.ok || !data) {
        toast.error(apiErrorMessage(data, 'Login failed'));
        return;
      }

      setUser(data.user);
      toast.success(`Welcome back, ${data.user.username}!`);
      router.push('/');
    } catch {
      toast.error('Network error. Please try again.');
    } finally {
      setIsLoading(false);
    }
  };

  // Feathers the photo edges into the page background.
  const fade = (dir: 'left' | 'right') => {
    const m = dir === 'left'
      ? 'radial-gradient(ellipse 62% 70% at 50% 42%, #000 40%, transparent 78%)'
      : 'radial-gradient(ellipse 52% 62% at 62% 42%, #000 35%, transparent 78%)';
    return { WebkitMaskImage: m, maskImage: m } as const;
  };

  return (
    <div className="min-h-screen flex flex-col relative overflow-hidden"
      style={{
        background: 'linear-gradient(180deg, #fff7ec 0%, #ffffff 45%, #eef6ee 100%)', color: '#1f2937',
        // Government portal look is always light: pin the tokens the form uses.
        '--bg-elevated': '#ffffff', '--bg-surface': '#ffffff', '--bg-hover': '#f3f4f6',
        '--border': '#d1d5db', '--text-primary': '#111827', '--text-secondary': '#4b5563',
        '--text-muted': '#6b7280', '--accent': '#7b1e1e', '--accent-muted': 'rgba(123,30,30,0.15)',
      } as React.CSSProperties}>

      {/* Tricolour strip */}
      <div className="h-1.5 w-full" style={{ background: 'linear-gradient(90deg, #ff9933 0 33.3%, #ffffff 33.3% 66.6%, #138808 66.6% 100%)', borderBottom: '1px solid #e5e7eb' }} />

      {/* Header */}
      <header className="relative z-10 flex items-center gap-4 px-5 sm:px-10 py-3"
        style={{ background: '#fff', borderBottom: '3px solid #7b1e1e' }}>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={withBase('/gov/logo.jpg')} alt="UPSC emblem" className="h-16 w-auto" style={{ mixBlendMode: 'multiply', filter: 'brightness(1.1) contrast(1.15)' }} />
        <div className="leading-tight">
          <p className="text-sm font-semibold" style={{ color: '#7b1e1e' }}>संघ लोक सेवा आयोग</p>
          <p className="text-lg sm:text-xl font-bold tracking-tight" style={{ color: '#7b1e1e' }}>Union Public Service Commission</p>
          <p className="text-[11px]" style={{ color: '#6b7280' }}>Smart Finder · Government of India</p>
        </div>
      </header>

      {/* Main */}
      <main className="relative z-10 flex-1 grid items-center gap-2 px-4 py-8 lg:grid-cols-[1fr_minmax(0,26rem)_1fr]">
        {/* Prime Minister */}
        <figure className="hidden lg:flex flex-col items-center justify-self-end">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={withBase('/gov/pm.jpg')} alt="Hon'ble Prime Minister" className="h-[26rem] w-auto object-cover"
            style={{ ...fade('left'), mixBlendMode: 'multiply' }} />
          <figcaption className="-mt-6 text-center relative">
            <p className="text-sm font-bold" style={{ color: '#7b1e1e' }}>माननीय प्रधानमंत्री</p>
            <p className="text-xs" style={{ color: '#4b5563' }}>Hon&apos;ble Prime Minister of India</p>
          </figcaption>
        </figure>

        <motion.div
          initial={{ opacity: 0, y: 24 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ type: 'spring', bounce: 0.15, duration: 0.7 }}
          className="relative w-full max-w-md mx-auto"
        >
          <div className="text-center mb-5">
            <h1 className="text-2xl font-bold tracking-tight" style={{ color: '#7b1e1e' }}>
              Smart Finder
            </h1>
            <p className="mt-1 text-sm" style={{ color: '#4b5563' }}>
              Sign in to the AI research platform
            </p>
          </div>

        {/* Card */}
        <div className="p-8 rounded-lg"
          style={{
            background: '#fff',
            border: '1px solid #d1d5db',
            borderTop: '4px solid #ff9933',
            boxShadow: '0 12px 32px rgba(0,0,0,0.12)',
          }}
        >
          <form onSubmit={handleSubmit} className="space-y-5">
            {/* Email field */}
            <div className="space-y-2">
              <label className="text-xs font-semibold uppercase tracking-wider" style={{ color: 'var(--text-secondary)' }}>
                Email Address
              </label>
              <div className="relative">
                <div className="absolute left-3.5 top-1/2 -translate-y-1/2 pointer-events-none">
                  <Mail className="w-4 h-4" style={{ color: 'var(--text-muted)' }} />
                </div>
                <input
                  id="login-email"
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@example.com"
                  required
                  disabled={isLoading}
                  className="w-full pl-10 pr-4 py-3 rounded-md text-sm outline-none transition-all"
                  style={{
                    background: 'var(--bg-surface, var(--bg-base))',
                    border: '1px solid var(--border)',
                    color: 'var(--text-primary)',
                  }}
                  onFocus={(e) => { e.target.style.borderColor = 'var(--accent)'; e.target.style.boxShadow = '0 0 0 3px var(--accent-muted)'; }}
                  onBlur={(e) => { e.target.style.borderColor = 'var(--border)'; e.target.style.boxShadow = 'none'; }}
                />
              </div>
            </div>

            {/* Password field */}
            <div className="space-y-2">
              <label className="text-xs font-semibold uppercase tracking-wider" style={{ color: 'var(--text-secondary)' }}>
                Password
              </label>
              <div className="relative">
                <div className="absolute left-3.5 top-1/2 -translate-y-1/2 pointer-events-none">
                  <Lock className="w-4 h-4" style={{ color: 'var(--text-muted)' }} />
                </div>
                <input
                  id="login-password"
                  type={showPassword ? 'text' : 'password'}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••"
                  required
                  disabled={isLoading}
                  className="w-full pl-10 pr-12 py-3 rounded-md text-sm outline-none transition-all"
                  style={{
                    background: 'var(--bg-surface, var(--bg-base))',
                    border: '1px solid var(--border)',
                    color: 'var(--text-primary)',
                  }}
                  onFocus={(e) => { e.target.style.borderColor = 'var(--accent)'; e.target.style.boxShadow = '0 0 0 3px var(--accent-muted)'; }}
                  onBlur={(e) => { e.target.style.borderColor = 'var(--border)'; e.target.style.boxShadow = 'none'; }}
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((v) => !v)}
                  className="absolute right-3.5 top-1/2 -translate-y-1/2 p-1 rounded-lg transition-colors hover:bg-[var(--bg-hover)]"
                  style={{ color: 'var(--text-muted)' }}
                >
                  {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                </button>
              </div>
            </div>

            {/* Submit */}
            <motion.button
              type="submit"
              disabled={isLoading || !email.trim() || !password.trim()}
              whileHover={{ scale: 1.01 }}
              whileTap={{ scale: 0.99 }}
              className="w-full flex items-center justify-center gap-2.5 py-3.5 rounded-md font-semibold text-sm text-white transition-all disabled:opacity-50 disabled:cursor-not-allowed shadow-lg"
              style={{
                background: 'linear-gradient(135deg, #7b1e1e 0%, #a62b2b 100%)',
                boxShadow: '0 6px 16px rgba(123,30,30,0.3)',
              }}
            >
              {isLoading ? (
                <>
                  <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                  <span>Signing in...</span>
                </>
              ) : (
                <>
                  <Zap className="w-4 h-4" />
                  <span>Sign In</span>
                  <ArrowRight className="w-4 h-4" />
                </>
              )}
            </motion.button>
          </form>

          {/* Sign up link (only when the server allows self-registration) */}
          {allowSignup && (
            <p className="text-center text-sm mt-4" style={{ color: 'var(--text-secondary)' }}>
              Don&apos;t have an account?{' '}
              <Link href="/auth/signup"
                className="font-semibold transition-colors hover:underline"
                style={{ color: 'var(--accent)' }}>
                Create one free
              </Link>
            </p>
          )}

          {/* Admin sign-up (only when the server has an admin setup code) */}
          {allowAdminSignup && (
            <p className="text-center text-sm mt-4" style={{ color: 'var(--text-secondary)' }}>
              Setting up this server?{' '}
              <Link href="/auth/admin-signup"
                className="font-semibold transition-colors hover:underline"
                style={{ color: 'var(--accent)' }}>
                Create an admin account
              </Link>
            </p>
          )}
        </div>

        {/* Security note */}
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ delay: 0.4 }}
          className="mt-4 flex items-center justify-center gap-2 text-xs"
          style={{ color: 'var(--text-muted)' }}
        >
          <Shield className="w-3.5 h-3.5" />
          <span>Secured with JWT + bcrypt encryption</span>
        </motion.div>
        </motion.div>

        {/* Chairman */}
        <figure className="hidden lg:flex flex-col items-center justify-self-start">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={withBase('/gov/chairman.jpg')} alt="Chairman, UPSC" className="h-[26rem] w-auto object-cover"
            style={fade('right')} />
          <figcaption className="-mt-6 text-center relative">
            <p className="text-sm font-bold" style={{ color: '#7b1e1e' }}>अध्यक्ष, संघ लोक सेवा आयोग</p>
            <p className="text-xs" style={{ color: '#4b5563' }}>Chairman, UPSC</p>
          </figcaption>
        </figure>
      </main>

      <footer className="relative z-10 text-center text-[11px] py-3" style={{ background: '#7b1e1e', color: '#fde8d0' }}>
        सत्यमेव जयते · Smart Finder
      </footer>
    </div>
  );
}
