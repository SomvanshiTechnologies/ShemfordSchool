import React, { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Phone, KeyRound, Loader2, AlertCircle, ArrowLeft } from 'lucide-react';
import { Button } from './ui/button';
import { Input } from './ui/input';
import { Label } from './ui/label';

const API = `${process.env.REACT_APP_BACKEND_URL}/api`;
const ROLE_LABEL = { admin: 'Admin', accountant: 'Accountant', teacher: 'Teacher', student: 'Student', parent: 'Parent' };

const inputCls = 'h-12 rounded-xl border-slate-200 bg-slate-50 focus:bg-white focus:border-[#E88A1A] text-sm';
const btnCls = 'w-full bg-[#E88A1A] hover:bg-[#C97516] text-white rounded-xl h-12 font-bold text-sm shadow-lg shadow-orange-200/60';

const ErrorBanner = ({ error }) => (error ? (
  <div className="flex items-start gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800" role="alert" data-testid="otp-error">
    <AlertCircle className="h-4 w-4 mt-0.5 shrink-0 text-red-500" strokeWidth={2} />
    <span className="font-medium">{error}</span>
  </div>
) : null);

// Sign in with a one-time code sent to the mobile number registered on the account. Works for every role. When a number
// belongs to more than one account the user picks the account after the code has been verified.
const OtpLogin = ({ onLoggedIn, onBack, onAccountProblem }) => {
  const [step, setStep] = useState('phone');            // phone | code | account
  const [phone, setPhone] = useState('');
  const [code, setCode] = useState('');
  const [challenge, setChallenge] = useState(null);     // answer of /auth/otp/request
  const [accounts, setAccounts] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [wait, setWait] = useState(0);
  const timer = useRef(null);

  useEffect(() => () => clearInterval(timer.current), []);
  const startWait = (secs) => {
    clearInterval(timer.current);
    setWait(secs);
    timer.current = setInterval(() => setWait((w) => { if (w <= 1) { clearInterval(timer.current); return 0; } return w - 1; }), 1000);
  };

  const fail = (err, fallback) => {
    const d = err.response?.data?.detail;
    // Same account-status answers as password login (app-only student, deactivated, deletion pending)
    if (onAccountProblem && onAccountProblem(d)) return;
    setError(typeof d === 'string' && !d.startsWith('{') ? d : fallback);
  };

  const requestCode = async (e) => {
    e?.preventDefault();
    setError('');
    setBusy(true);
    try {
      const res = await axios.post(`${API}/auth/otp/request`, { phone });
      setChallenge(res.data); setCode(''); setStep('code'); startWait(res.data.resend_after || 30);
    } catch (err) { fail(err, 'Could not send a code. Please try again.'); }
    finally { setBusy(false); }
  };

  const resend = async () => {
    setError(''); setBusy(true);
    try {
      const res = await axios.post(`${API}/auth/otp/resend`, { challenge_id: challenge.challenge_id });
      setChallenge(res.data); setCode(''); startWait(res.data.resend_after || 30);
    } catch (err) { fail(err, 'Could not resend the code.'); }
    finally { setBusy(false); }
  };

  const verify = async (e) => {
    e.preventDefault();
    setError(''); setBusy(true);
    try {
      const res = await axios.post(`${API}/auth/otp/verify`, { challenge_id: challenge.challenge_id, otp: code, platform: 'web' });
      if (res.data.requires_account_selection) { setAccounts(res.data.accounts || []); setStep('account'); }
      else await onLoggedIn(res.data);
    } catch (err) { fail(err, 'That code is invalid or has expired.'); }
    finally { setBusy(false); }
  };

  const choose = async (userId) => {
    setError(''); setBusy(true);
    try {
      const res = await axios.post(`${API}/auth/otp/select`, { challenge_id: challenge.challenge_id, user_id: userId, platform: 'web' });
      await onLoggedIn(res.data);
    } catch (err) { fail(err, 'Could not sign in to that account. Start again.'); }
    finally { setBusy(false); }
  };

  const otpLength = challenge?.otp_length || 6;

  return (
    <div className="space-y-4" data-testid="otp-login">
      {step === 'phone' && (
        <form onSubmit={requestCode} className="space-y-4">
          <p className="text-sm text-slate-500">Students: enter the mobile number registered with your school. We will text you a code.</p>
          <div className="space-y-1.5">
            <Label className="text-xs font-semibold text-slate-700">Mobile number</Label>
            <div className="relative">
              <Phone className="absolute left-3.5 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" strokeWidth={1.5} />
              <Input className={`pl-10 ${inputCls}`} type="tel" inputMode="numeric" placeholder="10-digit mobile number" value={phone}
                onChange={(e) => { setPhone(e.target.value); setError(''); }} required data-testid="otp-phone-input" />
            </div>
          </div>
          <ErrorBanner error={error} />
          <Button type="submit" className={btnCls} disabled={busy} data-testid="otp-send-btn">{busy ? 'Sending…' : 'Send code'}</Button>
        </form>
      )}

      {step === 'code' && (
        <form onSubmit={verify} className="space-y-4">
          <p className="text-sm text-slate-500">
            If <strong>{challenge?.masked_phone}</strong> is registered, a {otpLength}-digit code was sent. It expires in {Math.round((challenge?.expires_in || 300) / 60)} minutes.
          </p>
          <div className="space-y-1.5">
            <Label className="text-xs font-semibold text-slate-700">Code</Label>
            <div className="relative">
              <KeyRound className="absolute left-3.5 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" strokeWidth={1.5} />
              <Input className={`pl-10 tracking-[0.4em] ${inputCls}`} type="text" inputMode="numeric" autoComplete="one-time-code" maxLength={otpLength}
                placeholder="------" value={code} onChange={(e) => { setCode(e.target.value.replace(/\D/g, '')); setError(''); }} required data-testid="otp-code-input" />
            </div>
          </div>
          <ErrorBanner error={error} />
          <Button type="submit" className={btnCls} disabled={busy || code.length < otpLength} data-testid="otp-verify-btn">{busy ? 'Checking…' : 'Verify and sign in'}</Button>
          <div className="flex items-center justify-between text-xs">
            <button type="button" className="text-slate-400 hover:text-[#E88A1A]" onClick={() => { setStep('phone'); setError(''); }}>Change number</button>
            <button type="button" className="font-semibold text-[#E88A1A] disabled:text-slate-300" disabled={busy || wait > 0} onClick={resend} data-testid="otp-resend-btn">
              {wait > 0 ? `Resend code in ${wait}s` : 'Resend code'}
            </button>
          </div>
        </form>
      )}

      {step === 'account' && (
        <div className="space-y-3">
          <p className="text-sm text-slate-500">More than one account uses this number. Choose the one you want to sign in to.</p>
          {accounts.map((a) => (
            <button key={a.user_id} type="button" disabled={busy} onClick={() => choose(a.user_id)} data-testid={`otp-account-${a.user_id}`}
              className="w-full text-left rounded-xl border border-slate-200 bg-slate-50 hover:bg-white hover:border-[#E88A1A] px-4 py-3 transition-all disabled:opacity-60">
              <div className="text-sm font-semibold text-slate-900">{a.name}</div>
              <div className="text-xs text-slate-500">{ROLE_LABEL[a.role] || a.role}{a.detail ? ` · ${a.detail}` : ''}</div>
            </button>
          ))}
          <ErrorBanner error={error} />
          {busy && <div className="text-center"><Loader2 className="h-4 w-4 animate-spin inline text-slate-400" /></div>}
        </div>
      )}

      {onBack && (
        <button type="button" onClick={onBack} className="w-full text-xs text-slate-400 hover:text-[#E88A1A] text-center py-1 font-medium flex items-center justify-center gap-1" data-testid="otp-back-to-password">
          <ArrowLeft className="h-3 w-3" /> Sign in with password instead
        </button>
      )}
    </div>
  );
};

export default OtpLogin;
