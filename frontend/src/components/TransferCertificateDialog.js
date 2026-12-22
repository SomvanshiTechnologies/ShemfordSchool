import React, { useCallback, useEffect, useState } from 'react';
import { Loader2, FileText, AlertTriangle } from 'lucide-react';
import { toast } from 'sonner';
import api from '../lib/api';
import { Button } from './ui/button';
import { Input } from './ui/input';
import { Label } from './ui/label';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog';

const inr = (n) => `Rs. ${Number(n || 0).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`;
const fmtDate = (s) => (s && String(s).length >= 10 ? `${String(s).slice(8, 10)}-${String(s).slice(5, 7)}-${String(s).slice(0, 4)}` : s || '—');

// Opens a PDF in a new tab straight away (so the pop-up is allowed), then loads the file into it.
const openPdf = async (path, params) => {
  const w = window.open('', '_blank');
  if (!w) { toast.error('Pop-up blocked — allow pop-ups to view the certificate'); return; }
  w.document.write('<title>Transfer Certificate</title><p style="font-family:Arial;padding:40px;text-align:center;color:#64748b">Preparing the certificate…</p>');
  w.document.close();
  try {
    const res = await api.get(path, { params, responseType: 'blob' });
    const url = URL.createObjectURL(new Blob([res.data], { type: 'application/pdf' }));
    w.location.replace(url);
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch (err) {
    try { w.close(); } catch (_) { /* ignore */ }
    toast.error(err.response?.data?.detail || 'Could not open the certificate');
  }
};

const FIELDS = [
  ['father_name', "Father's name"], ['mother_name', "Mother's name"],
  ['nationality', 'Nationality'], ['category', 'Caste category (GEN / SC / ST / OBC)'],
  ['admission_date', 'Admitted on', 'date'], ['admitted_grade', 'Admitted in grade'],
  ['leaving_date', 'Date of leaving', 'date'], ['leaving_grade', 'Left from grade'],
  ['conduct', 'Conduct'], ['promoted_to', 'Promoted to class (only if leaving at year end)'],
  ['remarks', 'Remarks'], ['attendance', 'Attendance'],
  ['prepared_by', 'Prepared by'], ['issue_date', 'Date of issue', 'date'],
];

const TransferCertificateDialog = ({ student, open, onClose, onChanged, canIssue }) => {
  const [loading, setLoading] = useState(false);
  const [defaults, setDefaults] = useState(null);
  const [certs, setCerts] = useState([]);
  const [form, setForm] = useState({});
  const [override, setOverride] = useState(false);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [cancelTarget, setCancelTarget] = useState(null);
  const [cancelReason, setCancelReason] = useState('');

  const load = useCallback(async () => {
    if (!student) return;
    setLoading(true);
    try {
      const [d, l] = await Promise.all([
        api.get(`/tc/defaults/${student.student_id}`),
        api.get('/tc', { params: { student_id: student.student_id } }),
      ]);
      setDefaults(d.data); setCerts(l.data || []); setForm(d.data); setOverride(false); setReason('');
    } catch (err) { toast.error(err.response?.data?.detail || 'Could not load the certificate details'); }
    finally { setLoading(false); }
  }, [student]);

  useEffect(() => { if (open) load(); }, [open, load]);

  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));
  const dues = defaults?.dues?.total || 0;
  const active = certs.find((c) => c.status === 'issued');

  const issue = async () => {
    if (dues > 0 && !override) { toast.error('Fees are outstanding. Tick the override and give a reason to issue anyway.'); return; }
    if (dues > 0 && !reason.trim()) { toast.error('Enter the reason for issuing with fees outstanding.'); return; }
    setBusy(true);
    try {
      const body = { ...form, student_id: student.student_id, override_dues: override, override_reason: reason };
      const res = await api.post('/tc', body);
      toast.success(`${res.data.tc_number} issued. ${student.first_name} is now Inactive.`);
      await load();
      if (onChanged) onChanged();
      openPdf(`/tc/${res.data.tc_id}/pdf`);
    } catch (err) { toast.error(err.response?.data?.detail || 'Could not issue the certificate'); }
    finally { setBusy(false); }
  };

  const cancel = async () => {
    if (!cancelReason.trim()) { toast.error('Enter the reason for cancelling.'); return; }
    setBusy(true);
    try {
      const res = await api.post(`/tc/${cancelTarget.tc_id}/cancel`, { reason: cancelReason });
      toast.success(res.data.message);
      setCancelTarget(null); setCancelReason('');
      await load();
      if (onChanged) onChanged();
    } catch (err) { toast.error(err.response?.data?.detail || 'Could not cancel'); }
    finally { setBusy(false); }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto" data-testid="tc-dialog">
        <DialogHeader>
          <DialogTitle>Transfer Certificate</DialogTitle>
          <DialogDescription>
            {student ? `${student.first_name} ${student.last_name} · ${student.admission_number || ''}` : ''}
          </DialogDescription>
        </DialogHeader>

        {loading || !defaults ? (
          <div className="py-10 text-center"><Loader2 className="h-5 w-5 animate-spin inline" /></div>
        ) : (
          <div className="space-y-4">
            {certs.length > 0 && (
              <div className="rounded-xl border border-slate-200 divide-y">
                {certs.map((c) => (
                  <div key={c.tc_id} className="flex flex-wrap items-center gap-2 px-3 py-2 text-sm" data-testid={`tc-row-${c.tc_number}`}>
                    <span className="font-mono font-semibold">{c.tc_number}</span>
                    <span className={`text-xs rounded-full px-2 py-0.5 ${c.status === 'issued' ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-500'}`}>{c.status}</span>
                    <span className="text-xs text-slate-500">issued {fmtDate(c.issue_date)}{c.duplicate_count ? ` · ${c.duplicate_count} duplicate(s)` : ''}</span>
                    <div className="ml-auto flex gap-1">
                      <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => openPdf(`/tc/${c.tc_id}/pdf`)} data-testid={`tc-print-${c.tc_number}`}>
                        <FileText className="h-3 w-3 mr-1" />PDF
                      </Button>
                      {c.status === 'issued' && (
                        <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => openPdf(`/tc/${c.tc_id}/pdf`, { duplicate: true })} data-testid={`tc-duplicate-${c.tc_number}`}>
                          Duplicate copy
                        </Button>
                      )}
                      {canIssue && c.status === 'issued' && (
                        <Button size="sm" variant="outline" className="h-7 px-2 text-xs text-red-600" onClick={() => { setCancelTarget(c); setCancelReason(''); }} data-testid={`tc-cancel-${c.tc_number}`}>Cancel</Button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {cancelTarget && (
              <div className="rounded-xl border border-red-200 bg-red-50 p-3 space-y-2">
                <p className="text-sm text-red-800">Cancel <strong>{cancelTarget.tc_number}</strong>? The student stays Inactive; reactivate them from the Students page if needed.</p>
                <Input placeholder="Reason for cancelling" value={cancelReason} onChange={(e) => setCancelReason(e.target.value)} data-testid="tc-cancel-reason" />
                <div className="flex gap-2">
                  <Button size="sm" variant="outline" onClick={() => setCancelTarget(null)}>Keep it</Button>
                  <Button size="sm" className="bg-red-600 hover:bg-red-700 text-white" disabled={busy} onClick={cancel} data-testid="tc-cancel-confirm">Cancel certificate</Button>
                </div>
              </div>
            )}

            {canIssue && !active && (
              <>
                {dues > 0 && (
                  <div className="rounded-xl border border-amber-300 bg-amber-50 p-3 space-y-2" data-testid="tc-dues-warning">
                    <p className="text-sm text-amber-900 flex items-start gap-2">
                      <AlertTriangle className="h-4 w-4 mt-0.5 shrink-0" />
                      <span><strong>{inr(dues)}</strong> in fees that have fallen due is unpaid. A Transfer Certificate cannot be issued until it is cleared, unless you override.</span>
                    </p>
                    <ul className="text-xs text-amber-900 list-disc pl-6">
                      {defaults.dues.items.slice(0, 6).map((i, ix) => <li key={ix}>{i.description} — {inr(i.amount)}</li>)}
                    </ul>
                    <label className="flex items-center gap-2 text-sm text-amber-900">
                      <input type="checkbox" checked={override} onChange={(e) => setOverride(e.target.checked)} data-testid="tc-override" />
                      Issue anyway (admin override). The certificate will say the dues were outstanding.
                    </label>
                    {override && <Input placeholder="Reason for issuing with fees outstanding (required)" value={reason} onChange={(e) => setReason(e.target.value)} data-testid="tc-override-reason" />}
                  </div>
                )}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  {FIELDS.map(([k, label, type]) => (
                    <div key={k}>
                      <Label className="text-xs font-semibold">{label}</Label>
                      <Input className="mt-1 h-9 text-sm" type={type || 'text'} value={form[k] || ''} onChange={(e) => set(k, e.target.value)} data-testid={`tc-field-${k}`} />
                    </div>
                  ))}
                </div>
                <p className="text-xs text-slate-500">Issuing marks the student Inactive. The school stamp and head&apos;s signature are added by hand after printing.</p>
              </>
            )}
            {canIssue && active && <p className="text-sm text-slate-600">A certificate is already issued for this student. Cancel it above to issue another.</p>}
            {!canIssue && certs.length === 0 && <p className="text-sm text-slate-500">No Transfer Certificate has been issued for this student. Only an admin can issue one.</p>}
          </div>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Close</Button>
          {canIssue && !active && defaults && (
            <Button className="bg-slate-900 hover:bg-slate-800 text-white" disabled={busy || loading} onClick={issue} data-testid="tc-issue-btn">
              {busy ? <Loader2 className="h-3 w-3 mr-2 animate-spin" /> : null}Issue &amp; print
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export default TransferCertificateDialog;
