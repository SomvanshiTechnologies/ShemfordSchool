import React, { useState, useEffect } from 'react';
import { toast } from 'sonner';
import { ArrowUpCircle, History, Search, CheckCircle2, AlertCircle, Loader2, Eye, CreditCard, Check, X, Download } from 'lucide-react';
import { Button } from './ui/button';
import { Input } from './ui/input';
import { Label } from './ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './ui/select';
import { Badge } from './ui/badge';
import api from '../lib/api';
import { openReceiptTab, RECEIPT_TAB_BLOCKED_MSG } from '../lib/receiptTab';
import { useAuth } from '../contexts/AuthContext';
import { PAYMENT_METHODS_WITH_POS, fetchPaymentMethods, fmtPaymentMethod } from '../lib/paymentMethods';
import { useSession } from '../contexts/SessionContext';

const STREAMS = ['Science', 'Humanities'];
const CLASSES_WITH_STREAMS = ['Class 11', 'Class 12', '11th', '12th'];
const STREAM_SECTIONS = STREAMS.map(s => ({ section_name: s, capacity: 999 }));
const isStreamClass = (cn) => CLASSES_WITH_STREAMS.includes(cn) || /^(11|12)(th)?$/i.test((cn || '').replace(/^Class\s*/i, ''));

// Display "11th (Science)" for stream classes;
// "5th – Blue" for colour-section classes.
const fmtClassSec = (cls, section, stream) => {
  if (!cls) return '—';
  if (isStreamClass(cls)) {
    // Use stream field; fall back to section only when it is a valid stream name
    const raw = String(stream || '').trim() ||
      (STREAMS.map(s => s.toLowerCase()).includes(String(section || '').toLowerCase()) ? section : '');
    const pretty = raw ? raw.charAt(0).toUpperCase() + raw.slice(1).toLowerCase() : '';
    return pretty ? `${cls} (${pretty})` : cls;
  }
  return `${cls}${section ? ` – ${section}` : ''}`;
};

function fmt(n) {
  return Number(n || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 });
}

const isoToDisplay = (s) => {
  if (!s) return '—';
  const m = String(s).match(/^(\d{4})-(\d{2})-(\d{2})/);
  return m ? `${m[3]}/${m[2]}/${m[1]}` : String(s);
};

// Returns the nearest configured session after `currentYear` from the DB list.
// Falls back to year+1 arithmetic only when no next session exists yet.
function nextSessionAfter(currentYear, sessions) {
  const later = (sessions || []).filter(s => s > currentYear).sort();
  if (later.length > 0) return later[0];
  const m = /^(\d{4})-\d{4}$/.exec(currentYear || '');
  if (!m) return '';
  const y = parseInt(m[1], 10);
  return `${y + 1}-${y + 2}`;
}

export default function UpgradationPage() {
  const { isAdmin } = useAuth();
  const { viewSession, availableSessions } = useSession();
  const [tab, setTab] = useState('upgrade');
  const [approvingId, setApprovingId] = useState(null);
  const [rejectId, setRejectId] = useState(null);
  const [rejectReason, setRejectReason] = useState('');
  const upgradingRef = React.useRef(false); // prevents double-submit before state re-renders

  // ── Upgrade tab state ──────────────────────────────────────────────────────
  const [search, setSearch] = useState('');
  const [students, setStudents] = useState([]);
  const [searching, setSearching] = useState(false);
  const [selected, setSelected] = useState(null);
  const [classes, setClasses] = useState([]);
  const [toClass, setToClass] = useState('');
  const [toSection, setToSection] = useState('');
  const [toStream, setToStream] = useState('');
  const [toAcademicYear, setToAcademicYear] = useState('');
  const [notes, setNotes] = useState('');
  const [upgrading, setUpgrading] = useState(false);
  const [graduating, setGraduating] = useState(false);
  const [graduateAfterCollect, setGraduateAfterCollect] = useState(false);
  const [result, setResult] = useState(null);
  const [feeBlockMsg, setFeeBlockMsg] = useState(null);
  // True when the selected student had pending/overdue fees — even after the
  // dues are collected, their upgrade must go through admin approval (queued in
  // history) rather than upgrading immediately.
  const [requiresApproval, setRequiresApproval] = useState(false);
  const [duesLoading, setDuesLoading] = useState(false);

  // Collect pending fees dialog. `collectStudent` is the student whose dues we
  // are collecting — the upgrade-tab selected student, OR a row picked from the
  // Upgradation History approval queue.
  const [collectStudent, setCollectStudent] = useState(null);
  const [showCollectDialog, setShowCollectDialog] = useState(false);
  const [collectSplitCash, setCollectSplitCash] = useState('');
  const [collectSplitOnline, setCollectSplitOnline] = useState('');
  const [collectPartial, setCollectPartial] = useState('');
  // Receipt preview shown right after a successful Collect Fee in either dialog
  const [receiptPreview, setReceiptPreview] = useState(null); // { url, paymentId, receiptNumber }
  const [pendingEntries, setPendingEntries] = useState([]);
  // Full ledger (all statuses) for the dues table, so already-paid / partially-
  // paid entries show with their status + a receipt PDF link.
  const [ledgerEntries, setLedgerEntries] = useState([]);
  const [collectIds, setCollectIds] = useState([]);
  const [collectMethod, setCollectMethod] = useState('cash');
  const [collectTxn, setCollectTxn] = useState('');
  const [collectPaying, setCollectPaying] = useState(false);
  const [collectLoading, setCollectLoading] = useState(false);
  // Remember which History row the Collect dialog was opened from, and the
  // receipt of the last collection per row, so the action column can offer a
  // download (scoped to the collected fee → shows that fee's full payment trail).
  const [collectRowId, setCollectRowId] = useState(null);
  const [collectedReceipts, setCollectedReceipts] = useState({}); // upg_id -> {paymentId, receiptNumber, ledgerId}

  // Payment dialog state
  const [showPayDialog, setShowPayDialog] = useState(false);
  const [payMethod, setPayMethod] = useState('cash');
  const [payTxn, setPayTxn] = useState('');
  const [payRemarks, setPayRemarks] = useState('');
  // Partial + split-payment additions to match Fees Management UX
  const [payAmount, setPayAmount] = useState('');
  const [paySplitCash, setPaySplitCash] = useState('');
  const [paySplitOnline, setPaySplitOnline] = useState('');
  const [paying, setPaying] = useState(false);

  // "Collect Rs.fee & Upgrade" — pre-collect the upgradation fee before upgrading
  const [upgFeeRecord, setUpgFeeRecord] = useState(null); // {ledger_id, upgradation_fee, student_id?, auto_upgrade?}
  const [showUpgFeeDialog, setShowUpgFeeDialog] = useState(false);
  const [upgFeeDate, setUpgFeeDate] = useState('');
  const [upgFeeMethod, setUpgFeeMethod] = useState('cash');
  const [upgFeeTxn, setUpgFeeTxn] = useState('');
  const [upgFeeRemarks, setUpgFeeRemarks] = useState('');
  const [upgFeePartial, setUpgFeePartial] = useState('');
  const [upgFeeSplitCash, setUpgFeeSplitCash] = useState('');
  const [upgFeeSplitOnline, setUpgFeeSplitOnline] = useState('');
  const [upgFeeProcessing, setUpgFeeProcessing] = useState(false);
  const [upgFeePayMethods, setUpgFeePayMethods] = useState(PAYMENT_METHODS_WITH_POS.filter(m => m.value !== 'pos_terminal'));

  // View dialog state (history → eye icon)
  const [viewRow, setViewRow] = useState(null);
  const [viewPayments, setViewPayments] = useState([]);
  const [viewPaymentsLoading, setViewPaymentsLoading] = useState(false);

  // ── History tab state ──────────────────────────────────────────────────────
  const [history, setHistory] = useState([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyYear, setHistoryYear] = useState('');
  const HISTORY_PAGE_SIZE = 10;
  const [historyPage, setHistoryPage] = useState(1);

  const [recentUpgrades, setRecentUpgrades] = useState([]);
  const [recentLoading, setRecentLoading] = useState(false);
  const RECENT_PAGE_SIZE = 10;
  const [recentPage, setRecentPage] = useState(1);

  useEffect(() => { loadClasses(); }, []);

  // Default the destination ("promote to") year to the year *after* the viewed
  // session — not the live clock — so promotions target the correct year for
  // whichever session is selected. (Overridden per-student on selection.)
  useEffect(() => {
    // Clear the year filter so switching sessions shows all history fresh.
    setHistoryYear('');
    // Only seed the default before a student is picked — once a student is
    // selected, the target year is derived from THAT student's session.
    if (selected) return;
    const next = nextSessionAfter(viewSession, availableSessions);
    if (next) setToAcademicYear(next);
  }, [viewSession, selected]); // eslint-disable-line react-hooks/exhaustive-deps

  async function loadClasses() {
    try {
      const res = await api.get('/classes');
      setClasses(res.data || []);
    } catch {
      // silently skip
    }
  }

  async function searchStudents() {
    if (!search.trim()) return;
    setSearching(true);
    try {
      // Scope to the session being viewed — a student only appears in their own
      // academic session (sent via the X-Academic-Year header). To promote a
      // given year's students, the admin switches to that session first.
      const res = await api.get('/students', { params: { search: search.trim(), limit: 20, name_only: true } });
      setStudents(res.data.students ?? res.data ?? []);
    } catch (e) {
      if (!e._handled) toast.error('Search failed: ' + (e.response?.data?.detail || e.message));
    } finally {
      setSearching(false);
    }
  }

  // Live search as the admin types (debounced 300ms). Skipped while a student
  // is already selected (the box then shows the picked student's name).
  useEffect(() => {
    if (selected) return;
    if (!search.trim()) { setStudents([]); return; }
    const t = setTimeout(() => { searchStudents(); }, 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search, selected]);

  function selectStudent(s) {
    setSelected(s);
    setStudents([]);
    setSearch(`${s.first_name} ${s.last_name} (${s.admission_number || s.student_id})`);
    setResult(null);

    // Show fee warning + fetch pending dues immediately
    if (s.fee_status === 'pending' || s.fee_status === 'overdue') {
      const yr = s.academic_year || 'current year';
      setFeeBlockMsg(`Fees for ${yr} are ${s.fee_status}.`);
      setRequiresApproval(true);  // had dues → upgrade goes through approval
      setPendingEntries([]);
      setDuesLoading(true);
      api.get(`/fees/ledger/${s.student_id}`).then(res => {
        const ledger = res.data?.ledger || {};
        const all = [...(ledger.one_time || []), ...(ledger.yearly || []), ...(ledger.monthly || [])];
        setLedgerEntries(all);
        const pending = all.filter(e => e.status === 'pending' || e.status === 'overdue');
        setPendingEntries(pending);
        setCollectIds(pending.map(e => e.ledger_id));
      }).catch(() => {}).finally(() => setDuesLoading(false));
    } else {
      setFeeBlockMsg(null);
      setRequiresApproval(false);  // clean account → direct upgrade
      setPendingEntries([]);
      setLedgerEntries([]);
    }

    // Advance to the nearest configured session after the student's current year
    const nextYear = nextSessionAfter(s.academic_year, availableSessions);
    if (nextYear) setToAcademicYear(nextYear);

    // Auto-pick the next class — use the active class list (sorted by sort_order)
    const active = (classes || []).filter(c => c.is_active);
    const idx = active.findIndex(c => c.name === s.class_name);
    if (idx >= 0 && idx + 1 < active.length) {
      const next = active[idx + 1];
      setToClass(next.name);
      setToSection('');
      setToStream('');
    } else {
      setToClass('');
    }
  }

  async function doUpgrade(opts = {}) {
    if (!selected || !toClass || !toSection) {
      toast.error('Select student, target class and section');
      return;
    }
    // For 11th/12th the section IS the stream — derive lowercase if not set.
    const effectiveStream = isStreamClass(toClass) ? (toStream || (toSection || '').toLowerCase()) : toStream;
    if (isStreamClass(toClass) && !effectiveStream) {
      toast.error(`Stream is required for ${toClass}`);
      return;
    }
    if (upgradingRef.current) return;
    upgradingRef.current = true;
    setUpgrading(true);
    try {
      // No approval step: a clean account (or one whose dues were just collected)
      // upgrades immediately. force_upgrade=false lets the backend auto-approve
      // when there are no outstanding dues. Callers can pass an explicit override
      // (e.g. right after collecting fees, before React state has re-rendered).
      const forceUpgrade = typeof opts.forceUpgrade === 'boolean' ? opts.forceUpgrade : false;
      const res = await api.post(`/students/${selected.student_id}/upgrade`, {
        to_class: toClass,
        to_section: toSection,
        to_stream: effectiveStream || null,
        academic_year: toAcademicYear,
        notes,
        force_upgrade: forceUpgrade,
      });
      toast.success(res.data.message || (res.data.auto_approved
        ? 'Student upgraded.'
        : 'Upgrade request sent to Upgradation History for approval.'));
      // Reset form for next upgrade
      setSelected(null);
      setSearch('');
      setToClass('');
      setToSection('');
      setToStream('');
      setNotes('');
      setFeeBlockMsg(null);
      setRequiresApproval(false);
      loadHistory();
      loadRecentUpgrades();
    } catch (e) {
      if (!e._handled) {
        const detail = e.response?.data?.detail || '';
        const isFeeBlock = e.response?.status === 400 && detail.toLowerCase().includes('fees pending');
        if (isFeeBlock) {
          setFeeBlockMsg(detail);
        } else {
          toast.error(detail || e.message || 'Upgrade failed', { duration: 6000 });
        }
      }
    } finally {
      upgradingRef.current = false;
      setUpgrading(false);
    }
  }

  async function doGraduate() {
    if (!selected || graduating) return;
    setGraduating(true);
    try {
      const res = await api.post(`/students/${selected.student_id}/graduate`, { remarks: notes });
      toast.success(res.data.message);
      setResult({ graduated: true, message: res.data.message });
    } catch (e) {
      if (!e._handled) toast.error(e.response?.data?.detail || 'Pass out failed', { duration: 6000 });
    } finally {
      setGraduating(false);
    }
  }

  async function openCollectDialog(studentArg = null, rowId = null, targetYear = null) {
    // studentArg comes from a History-tab row; default to the upgrade-tab student.
    const stu = (studentArg && studentArg.student_id) ? studentArg : selected;
    if (!stu) return;
    setCollectRowId(rowId);
    setCollectStudent(stu);
    setCollectLoading(true);
    setCollectPartial('');
    setCollectSplitCash('');
    setCollectSplitOnline('');
    setShowCollectDialog(true);
    try {
      const res = await api.get(`/fees/ledger/${stu.student_id}`);
      const ledger = res.data?.ledger || {};
      const all = [...(ledger.one_time || []), ...(ledger.yearly || []), ...(ledger.monthly || [])];
      // Show ALL outstanding dues (tuition + upgradation fee) so the admin can
      // clear everything in one go. Previously, when opened from a history row,
      // tuition was hidden and only the upgradation fee could be collected here —
      // which left tuition perpetually pending.
      const entries = all.filter(e => e.status === 'pending' || e.status === 'overdue' || e.status === 'partially_paid');
      setPendingEntries(entries);
      // Pre-select every pending fee so a single "Collect" clears all dues. The
      // upgradation fee stays locked (mandatory) when opened from a history row;
      // other dues can be unticked if the admin only wants to collect some.
      setCollectIds(entries.map(e => e.ledger_id));
    } catch (e) {
      if (!e._handled) toast.error(e.response?.data?.detail || 'Failed to load pending fees');
      setShowCollectDialog(false);
    } finally {
      setCollectLoading(false);
    }
  }

  // Fetch the receipt PDF and surface it in an inline preview modal —
  // called right after either Collect Fee flow succeeds. Pass `ledgerId` to
  // scope the receipt to a single fee row (so it shows that exact fee, not the
  // other fees that shared the payment).
  async function openReceiptPreview(paymentId, receiptNumber, ledgerId, openTab = false) {
    if (!paymentId) return;
    try {
      const qs = ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : '';
      const res = await api.get(`/fees/receipt/${paymentId}/pdf${qs}`, { responseType: 'blob' });
      const url = URL.createObjectURL(new Blob([res.data], { type: 'application/pdf' }));
      setReceiptPreview({ url, paymentId, receiptNumber });
      // "Collect & Print": open the receipt in a new tab so it can be printed straight away.
      if (openTab && !openReceiptTab(url)) toast.info(RECEIPT_TAB_BLOCKED_MSG);
    } catch {
      toast.error('Receipt generated but preview failed.');
    }
  }
  function closeReceiptPreview() {
    if (receiptPreview?.url) URL.revokeObjectURL(receiptPreview.url);
    setReceiptPreview(null);
  }

  // printAfter=true is "Confirm & Print": the payment is saved first, then the receipt opens in a new tab.
  const collectInFlight = React.useRef(false);
  async function payPendingFees(printAfter = false) {
    if (collectInFlight.current) return;   // ignore a second click while the first payment is being saved
    if (!collectIds.length) { toast.error('Select at least one entry'); return; }
    const target = collectStudent || selected;
    if (!target) return;
    const payload = {
      student_id: target.student_id,
      ledger_ids: collectIds,
      payment_method: collectMethod,
      transaction_id: collectTxn || undefined,
    };
    // Partial payment: a smaller amount is spread across the selected fees
    // (oldest first) by the backend. Works for any number of selected fees.
    const partial = parseFloat(collectPartial);
    if (collectPartial && partial > 0) {
      payload.amount = partial;
    }
    if (collectMethod === 'split') {
      const cash = parseFloat(collectSplitCash) || 0;
      const online = parseFloat(collectSplitOnline) || 0;
      if (cash <= 0 && online <= 0) { toast.error('Enter at least one split amount'); return; }
      payload.split_payments = { cash, online };
    }
    // If exactly one fee was collected, scope its receipt to that ledger entry
    // so the receipt lists that fee's full payment trail (previous partials +
    // this one). Capture before collectIds is cleared below.
    const singleLedgerId = collectIds.length === 1 ? collectIds[0] : null;
    const rowId = collectRowId;
    collectInFlight.current = true;
    setCollectPaying(true);
    try {
      const res = await api.post('/fees/pay', payload);
      toast.success(res.data.message || 'Fees collected successfully');
      setShowCollectDialog(false);
      setCollectIds([]);
      setCollectTxn('');
      setCollectSplitCash('');
      setCollectSplitOnline('');
      setCollectPartial('');
      const collectedPaymentId = res.data.payment?.payment_id;
      openReceiptPreview(collectedPaymentId, res.data.receipt_number, singleLedgerId, printAfter === true);
      // Surface a receipt-download in that row's action column.
      if (rowId && collectedPaymentId) {
        setCollectedReceipts(prev => ({
          ...prev,
          [rowId]: { paymentId: collectedPaymentId, receiptNumber: res.data.receipt_number, ledgerId: singleLedgerId },
        }));
      }
      // Refresh the approval queue so the dues badge updates after collecting
      // from a History row.
      loadHistory();
      // Upgrade-tab flow only: if we collected for the student currently selected
      // for upgrade, refresh them and continue the (auto) upgrade once dues clear.
      if (selected && target.student_id === selected.student_id) {
        // Refresh the dues table so paid/partially-paid entries show their new
        // status + receipt (the "Cannot Upgrade" card stays visible while any
        // dues remain — e.g. after a partial payment).
        try {
          const lr = await api.get(`/fees/ledger/${selected.student_id}`);
          const lg = lr.data?.ledger || {};
          const all = [...(lg.one_time || []), ...(lg.yearly || []), ...(lg.monthly || [])];
          setLedgerEntries(all);
          const pending = all.filter(e => e.status === 'pending' || e.status === 'overdue');
          setPendingEntries(pending);
          setCollectIds(pending.map(e => e.ledger_id));
        } catch { /* non-fatal */ }
        const sr = await api.get(`/students/${selected.student_id}`);
        const updatedStudent = sr.data;
        setSelected(updatedStudent);
        if (updatedStudent.fee_status === 'paid') {
          setFeeBlockMsg(null);
          setRequiresApproval(false);
          if (graduateAfterCollect) {
            // 12th pass-out flow: fees cleared → graduate immediately
            setGraduateAfterCollect(false);
            toast.success('Fees cleared — marking student as passed out.');
            doGraduate();
          } else if (toClass && toSection) {
            toast.success('Fees cleared — upgrading student.');
            doUpgrade({ forceUpgrade: false });
          } else {
            toast.success(
              'All fees cleared. Pick the target class & section, then click "Confirm Upgrade".',
              { duration: 6000 }
            );
          }
        }
      }
    } catch (e) {
      if (!e._handled) toast.error(e.response?.data?.detail || 'Payment failed');
    } finally {
      collectInFlight.current = false;
      setCollectPaying(false);
    }
  }

  const upgFeeInFlight = React.useRef(false);
  async function payUpgradationFee(printAfter = false) {
    if (upgFeeInFlight.current) return;
    if (!result) return;
    const payload = {
      payment_method: payMethod,
      transaction_id: payTxn || null,
      remarks: payRemarks || 'Upgradation fee payment',
    };
    const partial = parseFloat(payAmount);
    if (payAmount && partial > 0) payload.amount = partial;
    if (payMethod === 'split') {
      const cash = parseFloat(paySplitCash) || 0;
      const online = parseFloat(paySplitOnline) || 0;
      if (cash <= 0 && online <= 0) { toast.error('Enter at least one split amount'); return; }
      payload.split_payments = { cash, online };
    }
    upgFeeInFlight.current = true;
    setPaying(true);
    try {
      const res = await api.post(`/students/${result.student_id}/upgrade/pay-fee`, payload);
      toast.success(res.data.message || 'Payment recorded');
      setShowPayDialog(false);
      setPayAmount(''); setPaySplitCash(''); setPaySplitOnline('');
      // Only flip the local "fee paid" flag when the backend reports full clearance
      const fullyPaid = !res.data.is_partial;
      setResult(prev => ({
        ...prev,
        upgradation_fee_paid: fullyPaid ? true : prev.upgradation_fee_paid,
        receipt: res.data.receipt_number,
      }));
      openReceiptPreview(res.data.payment?.payment_id, res.data.receipt_number, undefined, printAfter === true);
      loadHistory();
      loadRecentUpgrades();
    } catch (e) {
      if (!e._handled) toast.error('Payment failed: ' + (e.response?.data?.detail || e.message));
    } finally {
      upgFeeInFlight.current = false;
      setPaying(false);
    }
  }

  async function initUpgFeePayment() {
    if (!selected || !toClass || !toSection) {
      toast.error('Select student, target class and section first');
      return;
    }
    const effectiveStream = isStreamClass(toClass) ? (toStream || toSection.toLowerCase()) : toStream;
    setUpgrading(true);
    try {
      const res = await api.post(`/students/${selected.student_id}/upgrade/create-fee-entry`, {
        to_class: toClass,
        to_section: toSection,
        to_stream: effectiveStream || null,
        academic_year: toAcademicYear,
      });
      if (!res.data.ledger_id) {
        // No fee configured — upgrade directly
        doUpgrade({ forceUpgrade: false });
        return;
      }
      setUpgFeeRecord({ ...res.data, auto_upgrade: true });
      fetchPaymentMethods({ withPos: false }).then(m => setUpgFeePayMethods(m)).catch(() => {});
      setUpgFeeDate(new Date().toISOString().slice(0, 10));
      setUpgFeeMethod('cash');
      setUpgFeeTxn('');
      setUpgFeeRemarks('');
      setUpgFeePartial(String(res.data.upgradation_fee));
      setUpgFeeSplitCash('');
      setUpgFeeSplitOnline('');
      setShowUpgFeeDialog(true);
    } catch (e) {
      if (!e._handled) toast.error(e.response?.data?.detail || 'Failed to load fee details');
    } finally {
      setUpgrading(false);
    }
  }

  async function openHistoryCollectDialog(row) {
    // Pre-create the upgradation fee ledger entry (if not already present)
    // so it appears alongside any other pending dues in the Collect dialog.
    try {
      await api.post(`/students/${row.student_id}/upgrade/create-fee-entry`, {
        to_class: row.to_class,
        to_section: row.to_section,
        to_stream: row.to_stream || null,
        academic_year: row.academic_year,
      });
    } catch { /* non-fatal — entry may already exist */ }
    openCollectDialog(
      { student_id: row.student_id, first_name: row.student_name, last_name: '' },
      row.upgradation_id,
      row.academic_year,
    );
  }

  const submitUpgFeeInFlight = React.useRef(false);
  async function submitUpgFeePayment(printAfter = false) {
    if (submitUpgFeeInFlight.current) return;
    if (!upgFeeRecord) return;
    const studentId = upgFeeRecord.student_id || selected?.student_id;
    const autoUpgrade = upgFeeRecord.auto_upgrade !== false; // default true for upgrade tab
    if (!studentId) return;
    const effectiveStream = isStreamClass(toClass) ? (toStream || toSection.toLowerCase()) : toStream;
    const partial = parseFloat(upgFeePartial);
    const payload = {
      student_id: studentId,
      ledger_ids: [upgFeeRecord.ledger_id],
      payment_method: upgFeeMethod,
      payment_date: upgFeeDate || undefined,
      transaction_id: upgFeeTxn || undefined,
      remarks: upgFeeRemarks || undefined,
    };
    if (upgFeePartial && partial > 0) payload.amount = partial;
    if (upgFeeMethod === 'split') {
      const cash = parseFloat(upgFeeSplitCash) || 0;
      const online = parseFloat(upgFeeSplitOnline) || 0;
      if (cash <= 0 && online <= 0) { toast.error('Enter at least one split amount'); return; }
      payload.split_payments = { cash, online };
      payload.amount = cash + online;
    }
    submitUpgFeeInFlight.current = true;
    setUpgFeeProcessing(true);
    try {
      const payRes = await api.post('/fees/pay', payload);
      toast.success(payRes.data.message || 'Fee collected');
      setShowUpgFeeDialog(false);

      if (autoUpgrade) {
        // Upgrade tab: fee collected → upgrade immediately
        const upRes = await api.post(`/students/${studentId}/upgrade`, {
          to_class: toClass,
          to_section: toSection,
          to_stream: effectiveStream || null,
          academic_year: toAcademicYear,
          notes,
          upgradation_fee_pre_paid: true,
        });
        toast.success(upRes.data.message || 'Student upgraded successfully');
        setSelected(null); setSearch(''); setToClass(''); setToSection('');
        setToStream(''); setNotes(''); setFeeBlockMsg(null); setRequiresApproval(false);
      } else {
        // History tab: fee collected — admin approves upgrade separately
        toast.success('Fee collected. Admin can now approve the upgrade from history.');
      }

      setUpgFeeRecord(null);
      loadHistory();

      if (payRes.data.payment?.payment_id) {
        openReceiptPreview(payRes.data.payment.payment_id, payRes.data.receipt_number, upgFeeRecord.ledger_id, printAfter === true);
      }
    } catch (e) {
      if (!e._handled) toast.error(e.response?.data?.detail || 'Payment or upgrade failed');
    } finally {
      submitUpgFeeInFlight.current = false;
      setUpgFeeProcessing(false);
    }
  }

  async function approveUpgrade(upgradationId) {
    if (approvingId) return;
    setApprovingId(upgradationId);
    try {
      const res = await api.post(`/upgradation/${upgradationId}/approve`);
      toast.success(res.data.message || 'Upgrade approved.');
      loadHistory();
      loadRecentUpgrades();
    } catch (e) {
      if (!e._handled) toast.error(e.response?.data?.detail || 'Failed to approve');
    } finally {
      setApprovingId(null);
    }
  }

  async function rejectUpgrade() {
    if (!rejectId) return;
    setApprovingId(rejectId);
    try {
      const res = await api.post(`/upgradation/${rejectId}/reject`, { reason: rejectReason });
      toast.success(res.data.message || 'Upgrade rejected.');
      setRejectId(null);
      setRejectReason('');
      loadHistory();
    } catch (e) {
      if (!e._handled) toast.error(e.response?.data?.detail || 'Failed to reject');
    } finally {
      setApprovingId(null);
    }
  }

  async function loadHistory() {
    setHistoryLoading(true);
    try {
      const params = {};
      // Only filter when the admin explicitly types a year. Upgrade records are
      // tagged with the TARGET year (what you promote INTO), so scoping to the
      // viewed (from) session would hide records you just created — e.g. a
      // 2025-2026 student queued for approval lives under 2026-2027.
      if (historyYear) params.academic_year = historyYear;
      const res = await api.get('/upgradation/history', { params });
      // Show every upgrade regardless of fee status; the Fee Status column will
      // reflect the current ledger state (Paid / Pending / Overdue).
      setHistory(res.data || []);
      setHistoryPage(1);
    } catch (e) {
      if (!e._handled) toast.error('Failed to load history: ' + (e.response?.data?.detail || e.message));
    } finally {
      setHistoryLoading(false);
    }
  }

  useEffect(() => {
    if (tab === 'history') loadHistory();
  }, [tab, viewSession]); // eslint-disable-line react-hooks/exhaustive-deps

  async function loadRecentUpgrades() {
    setRecentLoading(true);
    try {
      const res = await api.get('/upgradation/history', { params: { status: 'approved', limit: 500 } });
      setRecentUpgrades(res.data || []);
      setRecentPage(1);
    } catch {
      // non-fatal — section stays empty
    } finally {
      setRecentLoading(false);
    }
  }

  useEffect(() => {
    if (tab === 'recent') loadRecentUpgrades();
  }, [tab, viewSession]); // eslint-disable-line react-hooks/exhaustive-deps

  // Fetch all fee payments touching this upgradation's ledger entry so the
  // View Details dialog can show a per-payment timeline (partial payments
  // generate multiple receipts on the same upgradation_fee_ledger_id).
  useEffect(() => {
    if (!viewRow || !viewRow.student_id) { setViewPayments([]); return; }
    const ledgerId = viewRow.upgradation_fee_ledger_id;
    if (!ledgerId) { setViewPayments([]); return; }
    let active = true;
    setViewPaymentsLoading(true);
    api.get('/fees/payments', { params: { student_id: viewRow.student_id } })
      .then(res => {
        if (!active) return;
        const all = Array.isArray(res.data) ? res.data : [];
        const filtered = all.filter(p => (p.installment_ids || []).includes(ledgerId));
        filtered.sort((a, b) => (a.created_at || '').localeCompare(b.created_at || ''));
        setViewPayments(filtered);
      })
      .catch(() => { if (active) setViewPayments([]); })
      .finally(() => { if (active) setViewPaymentsLoading(false); });
    return () => { active = false; };
  }, [viewRow]);

  const sectionOptions = toClass
    ? (isStreamClass(toClass) ? STREAM_SECTIONS : (classes.find(c => c.name === toClass)?.sections || []))
    : [];

  return (
    <div className="p-6 max-w-7xl mx-auto space-y-6">
      <div className="flex items-center gap-3">
        <ArrowUpCircle className="h-7 w-7 text-orange-500" />
        <div>
          <h1 className="text-2xl font-bold">Class Upgradation</h1>
          <p className="text-sm text-muted-foreground">Promote students to new class / academic year</p>
        </div>
      </div>

      {/* Tabs */}
      <div className="flex border-b gap-1">
        {[
          { id: 'upgrade', label: 'Upgrade Student', icon: ArrowUpCircle },
          { id: 'history', label: 'Upgradation History', icon: History },
          { id: 'recent', label: 'Recently Upgraded', icon: CheckCircle2 },
        ].map(t => (
          <button
            key={t.id}
            onClick={() => setTab(t.id)}
            className={`flex items-center gap-2 px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
              tab === t.id ? 'border-orange-500 text-orange-600' : 'border-transparent text-muted-foreground hover:text-foreground'
            }`}
          >
            <t.icon className="h-4 w-4" />
            {t.label}
          </button>
        ))}
      </div>

      {/* ── Upgrade Tab ──────────────────────────────────────────────────────── */}
      {tab === 'upgrade' && (
        <div className="space-y-6">
          {/* Student search */}
          <div className="border border-slate-200 rounded-2xl p-5 space-y-4">
            <h2 className="font-semibold text-base">Step 1 — Select Student</h2>

            <div className="flex gap-2">
              <Input
                placeholder="Search by name or admission number..."
                value={search}
                onChange={e => { setSearch(e.target.value); setSelected(null); }}
                onKeyDown={e => e.key === 'Enter' && searchStudents()}
                className="flex-1"
              />
              <Button onClick={searchStudents} disabled={searching} variant="outline">
                {searching ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
              </Button>
            </div>

            {students.length > 0 && (
              <div className="border border-slate-200 rounded-xl divide-y max-h-48 overflow-y-auto">
                {students.map(s => (
                  <button
                    key={s.student_id}
                    onClick={() => selectStudent(s)}
                    className="w-full text-left px-4 py-2.5 hover:bg-muted text-sm flex items-center justify-between"
                  >
                    <div>
                      <span className="font-medium">{s.first_name} {s.last_name}</span>
                      <span className="text-muted-foreground ml-2">({s.admission_number || s.student_id})</span>
                    </div>
                    <Badge variant="outline">{s.class_name} – {s.section}</Badge>
                  </button>
                ))}
              </div>
            )}

            {selected && (
              <div className={`border rounded-xl p-3 text-sm ${selected.fee_status === 'overdue' || selected.fee_status === 'pending' ? 'bg-red-50 border-red-200' : 'bg-orange-50 border-orange-200'}`}>
                <div className="font-semibold flex items-center gap-2">
                  {selected.first_name} {selected.last_name}
                  {(selected.fee_status === 'overdue' || selected.fee_status === 'pending') && (
                    <span className="text-xs font-medium px-2 py-0.5 rounded-full bg-red-100 text-red-700">
                      ⚠ {selected.fee_status === 'overdue' ? 'Fees Overdue' : 'Fees Pending'} — upgrade will be blocked
                    </span>
                  )}
                </div>
                <div className="text-muted-foreground mt-0.5">
                  Current: {selected.class_name} – {selected.section}
                  {selected.stream ? ` (${selected.stream})` : ''}
                  &nbsp;|&nbsp;Admission no: {selected.admission_number || '—'}
                  {selected.academic_year ? <>&nbsp;|&nbsp;Year: <span className="font-medium text-slate-700">{selected.academic_year}</span></> : ''}
                </div>
              </div>
            )}
          </div>

          {/* Graduate option for 12th class students */}
          {selected && selected.class_name === '12th' && !result && (
            <div className="border border-emerald-200 bg-emerald-50 rounded-2xl p-5 space-y-3">
              <h2 className="font-semibold text-base text-emerald-800">Step 2 — 12th Pass Out</h2>
              <p className="text-sm text-emerald-700">
                This student is in <strong>12th class</strong> — the final year. Mark them as <strong>Passed Out</strong> to deactivate the student record.
              </p>
              {(selected.fee_status === 'pending' || selected.fee_status === 'overdue') && (
                <div className="space-y-2">
                  <div className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
                    ⚠ Student has {selected.fee_status} fees — collect dues first to complete pass out.
                  </div>
                  <Button
                    size="sm"
                    className="text-xs h-7 px-2 bg-slate-900 hover:bg-slate-800 text-white"
                    onClick={() => { setGraduateAfterCollect(true); openCollectDialog(); }}
                  >
                    <CreditCard className="h-3 w-3 mr-1" />Collect Dues & Pass Out
                  </Button>
                </div>
              )}
              <div className="space-y-1">
                <Label>Remarks (optional)</Label>
                <Input value={notes} onChange={e => setNotes(e.target.value)} placeholder="e.g. Passed Class 12 Board Exams 2027" />
              </div>
              <Button
                onClick={doGraduate}
                disabled={graduating || selected.fee_status === 'pending' || selected.fee_status === 'overdue'}
                className="bg-emerald-600 hover:bg-emerald-700 text-white disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {graduating ? <><Loader2 className="h-4 w-4 animate-spin mr-2" />Processing...</> : 'Mark as 12th Passed Out'}
              </Button>
            </div>
          )}

          {/* Target class — only for non-12th students */}
          {selected && selected.class_name !== '12th' && feeBlockMsg && (
            <div className="border border-red-200 bg-red-50 rounded-2xl p-5 space-y-4">
              <div className="flex items-center justify-between">
                <p className="font-semibold text-red-700">⚠ Cannot Upgrade — Fees Pending</p>
                <p className="text-xs text-red-500">{feeBlockMsg}</p>
              </div>

              {/* Pending dues table */}
              {duesLoading ? (
                <div className="flex items-center gap-2 text-sm text-red-500">
                  <Loader2 className="h-4 w-4 animate-spin" /> Loading pending dues...
                </div>
              ) : ledgerEntries.length > 0 ? (
                <div className="rounded-xl border border-red-200 overflow-hidden">
                  <table className="w-full text-sm">
                    <thead className="bg-red-100">
                      <tr>
                        <th className="text-left px-3 py-2 text-red-700 font-medium">Fee</th>
                        <th className="text-left px-3 py-2 text-red-700 font-medium">Due Date</th>
                        <th className="text-left px-3 py-2 text-red-700 font-medium">Status</th>
                        <th className="text-right px-3 py-2 text-red-700 font-medium">Amount</th>
                        <th className="text-center px-3 py-2 text-red-700 font-medium">Receipt</th>
                      </tr>
                    </thead>
                    <tbody className="bg-white divide-y divide-red-100">
                      {ledgerEntries.map(e => {
                        const isPaid = e.status === 'paid';
                        const isPartial = !isPaid && Number(e.amount_paid) > 0 && Number(e.remaining_balance) > 0;
                        const badgeCls = isPaid ? 'bg-green-100 text-green-700'
                          : isPartial ? 'bg-blue-100 text-blue-700'
                          : e.status === 'overdue' ? 'bg-red-100 text-red-700'
                          : 'bg-amber-100 text-amber-700';
                        return (
                          <tr key={e.ledger_id}>
                            <td className="px-3 py-2 text-slate-700">{(e.description || e.fee_component || '').replace(' (seeded due)', '')}</td>
                            <td className="px-3 py-2 text-slate-500">{e.due_date || '—'}</td>
                            <td className="px-3 py-2">
                              <span className={`text-xs font-medium px-2 py-0.5 rounded-full ${badgeCls}`}>
                                {isPartial ? 'partially paid' : e.status}
                              </span>
                            </td>
                            <td className="px-3 py-2 text-right font-medium text-slate-800">
                              Rs.{fmt(e.net_amount)}
                              {isPartial && (
                                <div className="text-[10px] font-normal text-slate-400">
                                  Paid Rs.{fmt(e.amount_paid)} · Bal Rs.{fmt(e.remaining_balance)}
                                </div>
                              )}
                            </td>
                            <td className="px-3 py-2 text-center">
                              {e.payment_id ? (
                                <Button
                                  size="sm" variant="ghost" className="h-7 px-2"
                                  onClick={() => openReceiptPreview(e.payment_id, e.receipt_number, e.ledger_id)}
                                  title="View / download receipt"
                                >
                                  <Download className="h-3.5 w-3.5" />
                                </Button>
                              ) : <span className="text-slate-300">—</span>}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                    <tfoot className="bg-red-50">
                      <tr>
                        <td colSpan={3} className="px-3 py-2 text-sm font-semibold text-red-700">Total Pending</td>
                        <td className="px-3 py-2 text-right font-bold text-red-700">
                          Rs.{fmt(pendingEntries.reduce((s, e) => s + (Number(e.remaining_balance) > 0 ? Number(e.remaining_balance) : Number(e.net_amount)), 0))}
                        </td>
                        <td />
                      </tr>
                    </tfoot>
                  </table>
                </div>
              ) : null}

              <div className="flex items-center gap-2 flex-wrap">
                <Button
                  size="sm"
                  className="text-xs h-7 px-2 bg-slate-900 hover:bg-slate-800 text-white"
                  onClick={() => openCollectDialog()}
                >
                  <CreditCard className="h-3 w-3 mr-1" />
                  Collect Pending Dues
                </Button>
                {toClass && toSection && (
                  <Button
                    size="sm"
                    className="text-xs h-7 px-2 bg-orange-500 hover:bg-orange-600 text-white"
                    onClick={initUpgFeePayment}
                    disabled={upgrading}
                  >
                    <CreditCard className="h-3 w-3 mr-1" />
                    Collect Upgradation Fee &amp; Upgrade
                  </Button>
                )}
              </div>
            </div>
          )}

          {selected && selected.class_name !== '12th' && (
            <div className="border border-slate-200 rounded-2xl p-5 space-y-4">
              <h2 className="font-semibold text-base">Step 2 — Target Class & Academic Year</h2>
              {feeBlockMsg && (
                <p className="text-xs text-amber-600">
                  Pick the target class below, then click <strong>Collect Upgradation Fee &amp; Upgrade</strong> to collect the fee and upgrade — or <strong>Send for Approval</strong> to queue for manual approval.
                </p>
              )}
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-1">
                  <Label>New Class</Label>
                  <Select value={toClass} onValueChange={v => { setToClass(v); setToSection(''); setToStream(''); }}>
                    <SelectTrigger><SelectValue placeholder="Select class" /></SelectTrigger>
                    <SelectContent>
                      {(() => {
                        const active = classes.filter(c => c.is_active);
                        const currentIdx = selected
                          ? active.findIndex(c => c.name === selected.class_name)
                          : -1;
                        // The student's current class AND every class after it are valid targets: a student who stays back
                        // repeats the same class. If we can't find the current class, fall through to showing all.
                        const eligible = currentIdx >= 0 ? active.slice(currentIdx) : active;
                        return eligible.map(c => (
                          <SelectItem key={c.name} value={c.name}>{c.name}{selected && c.name === selected.class_name ? ' (current class — stays back)' : ''}</SelectItem>
                        ));
                      })()}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1">
                  <Label>New Section</Label>
                  <Select
                    value={toSection}
                    onValueChange={v => {
                      setToSection(v);
                      if (isStreamClass(toClass)) setToStream(v.toLowerCase());
                    }}
                    disabled={!toClass}
                  >
                    <SelectTrigger><SelectValue placeholder="Select section" /></SelectTrigger>
                    <SelectContent>
                      {sectionOptions.map(s => (
                        <SelectItem key={s.section_name} value={s.section_name}>
                          {isStreamClass(toClass) ? s.section_name : `${s.section_name} (cap: ${s.capacity || 40})`}{selected && toClass === selected.class_name && s.section_name === selected.section ? ' · current section' : ''}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1">
                  <Label>Academic Year</Label>
                  <Input
                    value={toAcademicYear}
                    readOnly
                    disabled
                    placeholder="Auto-filled from student's current academic year"
                    className="bg-slate-50 cursor-not-allowed"
                  />
                  {selected?.academic_year && toAcademicYear && (
                    <p className="text-xs text-slate-500">
                      Upgrading from <span className="font-medium">{selected.academic_year}</span> → <span className="font-medium text-orange-600">{toAcademicYear}</span>
                      {selected.academic_year === toAcademicYear && (
                        <span className="ml-1 text-amber-600 font-medium">⚠ Same as current year</span>
                      )}
                    </p>
                  )}
                </div>
              </div>
              <div className="space-y-1">
                <Label>Notes (optional)</Label>
                <Input value={notes} onChange={e => setNotes(e.target.value)} placeholder="Reason for upgradation..." />
              </div>
              <div className="flex items-center gap-3 flex-wrap">
                <Button
                  onClick={initUpgFeePayment}
                  disabled={upgrading}
                  className="bg-orange-500 hover:bg-orange-600 text-white"
                >
                  {upgrading
                    ? <><Loader2 className="h-4 w-4 animate-spin mr-2" />Processing...</>
                    : <><CreditCard className="h-4 w-4 mr-2" />Collect Fee &amp; Upgrade</>}
                </Button>
                {isAdmin && (
                <Button
                  variant="outline"
                  onClick={() => doUpgrade({ forceUpgrade: true })}
                  disabled={upgrading}
                  className="text-slate-600 text-xs"
                >
                  Send for Approval (skip fee)
                </Button>
                )}
              </div>
            </div>
          )}

          {/* Result */}
          {result && result.graduated && (
            <div className="border rounded-2xl p-5 bg-emerald-50 border-emerald-200">
              <div className="flex items-center gap-2 text-emerald-700 font-semibold">
                <CheckCircle2 className="h-5 w-5" />
                Student Passed Out (12th)
              </div>
              <p className="text-sm text-emerald-700 mt-2">{result.message}</p>
            </div>
          )}
        </div>
      )}

      {/* ── History Tab ──────────────────────────────────────────────────────── */}
      {tab === 'history' && (
        <div className="space-y-4">
          <div className="flex gap-3 items-end">
            <div className="space-y-1">
              <Label>Filter by Academic Year</Label>
              <Input
                placeholder="e.g. 2025-2026"
                value={historyYear}
                onChange={e => setHistoryYear(e.target.value)}
                className="w-48"
              />
            </div>
            <Button variant="outline" onClick={loadHistory} disabled={historyLoading}>
              {historyLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : 'Load'}
            </Button>
          </div>

          {historyLoading && (
            <div className="flex justify-center py-12 text-muted-foreground">
              <Loader2 className="h-6 w-6 animate-spin" />
            </div>
          )}

          {!historyLoading && history.length === 0 && (
            <div className="text-center py-12 text-muted-foreground flex flex-col items-center gap-2">
              <AlertCircle className="h-6 w-6" />
              No upgradation records found.
            </div>
          )}

          {!historyLoading && history.length > 0 && (
            <>
            <div className="border border-slate-200 rounded-2xl overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="bg-muted text-muted-foreground">
                  <tr>
                    <th className="text-left px-4 py-2.5 whitespace-nowrap">Student</th>
                    <th className="text-left px-4 py-2.5 whitespace-nowrap">From</th>
                    <th className="text-left px-4 py-2.5 whitespace-nowrap">To</th>
                    <th className="text-left px-4 py-2.5 whitespace-nowrap">Academic Year</th>
                    <th className="text-center px-4 py-2.5 whitespace-nowrap">Fee Status</th>
                    <th className="text-left px-4 py-2.5 whitespace-nowrap">Date</th>
                    <th className="text-center px-4 py-2.5 whitespace-nowrap">Status</th>
                    <th className="text-center px-4 py-2.5 whitespace-nowrap">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {history.slice((historyPage - 1) * HISTORY_PAGE_SIZE, historyPage * HISTORY_PAGE_SIZE).map(r => (
                    <tr key={r.upgradation_id} className="hover:bg-muted/30">
                      <td className="px-4 py-2.5">
                        <div className="font-medium">{r.student_name || r.student_id}</div>
                        <div className="text-xs text-muted-foreground">{r.admission_number}</div>
                      </td>
                      <td className="px-4 py-2.5 whitespace-nowrap">{fmtClassSec(r.from_class, r.from_section, r.from_stream)}</td>
                      <td className="px-4 py-2.5 whitespace-nowrap">{fmtClassSec(r.to_class, r.to_section, r.to_stream)}</td>
                      <td className="px-4 py-2.5 whitespace-nowrap">{r.academic_year}</td>
                      <td className="px-4 py-2.5 text-center">
                        {(r.status || 'pending_approval') === 'pending_approval' ? (() => {
                          const upgFeeOwed = r.upgradation_fee > 0 && r.upgradation_fee_status !== 'paid' && r.upgradation_fee_status !== 'no_fee';
                          // Show upgradation fee first — it gates the Approve button.
                          // Pre-existing student dues are informational (don't block approval).
                          if (upgFeeOwed && r.student_dues_total > 0)
                            return <Badge className="bg-amber-100 text-amber-700" title={`Upgradation fee pending. Student also has Rs.${fmt(r.student_dues_total)} in other dues.`}>Upg fee Rs.{fmt(r.upgradation_fee)}</Badge>;
                          if (upgFeeOwed)
                            return <Badge className="bg-amber-100 text-amber-700" title="Upgradation fee must be collected before approving">Upg fee Rs.{fmt(r.upgradation_fee)}</Badge>;
                          if (r.student_dues_total > 0)
                            return <Badge variant="destructive" title="Student has pending dues — collect from Fees module">Dues Rs.{fmt(r.student_dues_total)}</Badge>;
                          return <Badge className="bg-green-100 text-green-700">No dues</Badge>;
                        })() : r.upgradation_fee > 0 ? (
                          r.upgradation_fee_status === 'paid' || r.upgradation_fee_paid
                            ? <Badge className="bg-green-100 text-green-700">Paid</Badge>
                            : r.upgradation_fee_status === 'overdue'
                              ? <Badge variant="destructive">Overdue</Badge>
                              : <Badge className="bg-amber-100 text-amber-700">Pending</Badge>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </td>
                      <td className="px-4 py-2.5 text-muted-foreground whitespace-nowrap">{isoToDisplay(r.created_at)}</td>
                      <td className="px-4 py-2.5 text-center">
                        {(() => {
                          // Only show "Approved" when the record explicitly has status="approved".
                          // Records without a status field (or status="pending_approval") are
                          // treated as pending until an admin marks them.
                          const st = r.status || 'pending_approval';
                          if (st === 'approved') return <Badge className="bg-green-100 text-green-700">Approved</Badge>;
                          if (st === 'rejected') return <Badge variant="destructive">Rejected</Badge>;
                          return <Badge className="bg-amber-100 text-amber-700">Pending Approval</Badge>;
                        })()}
                      </td>
                      <td className="px-4 py-2.5 text-center">
                        <div className="flex items-center justify-center gap-1">
                          {isAdmin && (r.status || 'pending_approval') === 'pending_approval' &&
                            (r.student_dues_total > 0 || (r.upgradation_fee > 0 && r.upgradation_fee_status !== 'paid' && r.upgradation_fee_status !== 'no_fee')) && (
                            <Button
                              size="sm"
                              className="text-xs h-7 px-2 bg-slate-900 hover:bg-slate-800 text-white"
                              onClick={() => openHistoryCollectDialog(r)}
                              title="Collect fees (includes upgradation fee)"
                            >
                              <CreditCard className="h-3 w-3 mr-1" />
                              Collect
                            </Button>
                          )}
                          {isAdmin && (r.status || 'pending_approval') === 'pending_approval' && (() => {
                            const feeUnpaid = r.upgradation_fee > 0 && r.upgradation_fee_status !== 'paid';
                            return (
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-green-600 hover:text-green-800 hover:bg-green-50 disabled:opacity-40"
                                onClick={() => approveUpgrade(r.upgradation_id)}
                                disabled={approvingId === r.upgradation_id || feeUnpaid}
                                title={feeUnpaid ? 'Collect Rs.' + fmt(r.upgradation_fee) + ' fee first' : 'Approve upgrade'}
                              >
                                {approvingId === r.upgradation_id
                                  ? <Loader2 className="h-4 w-4 animate-spin" />
                                  : <Check className="h-4 w-4" />}
                              </Button>
                            );
                          })()}
                          {isAdmin && (r.status || 'pending_approval') === 'pending_approval' && (
                            <>
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-red-600 hover:text-red-800 hover:bg-red-50"
                                onClick={() => { setRejectId(r.upgradation_id); setRejectReason(''); }}
                                disabled={approvingId === r.upgradation_id}
                                title="Reject upgrade"
                              >
                                <X className="h-4 w-4" />
                              </Button>
                            </>
                          )}
                          {/* Single receipt download: the just-collected fee's
                              receipt (scoped → shows that fee's full payment
                              trail) if a collection was made from this row,
                              otherwise the upgradation-fee receipt. */}
                          {(collectedReceipts[r.upgradation_id] || r.upgradation_fee_payment_id) && (
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => {
                                const c = collectedReceipts[r.upgradation_id];
                                if (c) openReceiptPreview(c.paymentId, c.receiptNumber, c.ledgerId);
                                else openReceiptPreview(r.upgradation_fee_payment_id, r.upgradation_fee_receipt, r.upgradation_fee_ledger_id);
                              }}
                              title="View / download receipt"
                            >
                              <Download className="h-4 w-4" />
                            </Button>
                          )}
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => setViewRow(r)}
                            data-testid={`view-${r.upgradation_id}`}
                            title="View details"
                          >
                            <Eye className="h-4 w-4" />
                          </Button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {history.length > HISTORY_PAGE_SIZE && (
              <div className="flex items-center justify-between gap-3 pt-3">
                <p className="text-xs text-slate-500">
                  Showing {(historyPage - 1) * HISTORY_PAGE_SIZE + 1}–{Math.min(historyPage * HISTORY_PAGE_SIZE, history.length)} of {history.length}
                </p>
                <div className="flex items-center gap-1">
                  <Button variant="outline" size="sm" className="h-8 px-3"
                    disabled={historyPage <= 1}
                    onClick={() => setHistoryPage(p => Math.max(1, p - 1))}>Prev</Button>
                  <span className="text-xs px-2">Page {historyPage} of {Math.ceil(history.length / HISTORY_PAGE_SIZE)}</span>
                  <Button variant="outline" size="sm" className="h-8 px-3"
                    disabled={historyPage >= Math.ceil(history.length / HISTORY_PAGE_SIZE)}
                    onClick={() => setHistoryPage(p => Math.min(Math.ceil(history.length / HISTORY_PAGE_SIZE), p + 1))}>Next</Button>
                </div>
              </div>
            )}
            </>
          )}
        </div>
      )}

      {/* ── Recently Upgraded Tab ────────────────────────────────────────────── */}
      {tab === 'recent' && (
        <div className="space-y-4">
          <div className="flex justify-end">
            <Button variant="outline" size="sm" onClick={loadRecentUpgrades} disabled={recentLoading}>
              {recentLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : 'Refresh'}
            </Button>
          </div>

          {recentLoading && (
            <div className="flex justify-center py-12 text-muted-foreground">
              <Loader2 className="h-6 w-6 animate-spin" />
            </div>
          )}

          {!recentLoading && recentUpgrades.length === 0 && (
            <div className="text-center py-12 text-muted-foreground flex flex-col items-center gap-2">
              <AlertCircle className="h-6 w-6" />
              No approved upgrades yet.
            </div>
          )}

          {!recentLoading && recentUpgrades.length > 0 && (
            <>
              <div className="border border-slate-200 rounded-2xl overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-muted text-muted-foreground">
                    <tr>
                      <th className="text-left px-4 py-2.5 whitespace-nowrap">Student</th>
                      <th className="text-left px-4 py-2.5 whitespace-nowrap">From</th>
                      <th className="text-left px-4 py-2.5 whitespace-nowrap">To</th>
                      <th className="text-left px-4 py-2.5 whitespace-nowrap">Academic Year</th>
                      <th className="text-left px-4 py-2.5 whitespace-nowrap">Upgraded On</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {recentUpgrades.slice((recentPage - 1) * RECENT_PAGE_SIZE, recentPage * RECENT_PAGE_SIZE).map(r => (
                      <tr key={r.upgradation_id} className="hover:bg-muted/30">
                        <td className="px-4 py-2.5">
                          <div className="font-medium">{r.student_name || r.student_id}</div>
                          <div className="text-xs text-muted-foreground">{r.admission_number}</div>
                        </td>
                        <td className="px-4 py-2.5 whitespace-nowrap">{fmtClassSec(r.from_class, r.from_section, r.from_stream)}</td>
                        <td className="px-4 py-2.5 whitespace-nowrap">{fmtClassSec(r.to_class, r.to_section, r.to_stream)}</td>
                        <td className="px-4 py-2.5 whitespace-nowrap">{r.academic_year}</td>
                        <td className="px-4 py-2.5 whitespace-nowrap text-muted-foreground">{isoToDisplay(r.approved_at || r.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {recentUpgrades.length > RECENT_PAGE_SIZE && (
                <div className="flex items-center justify-between gap-3 pt-1">
                  <p className="text-xs text-slate-500">
                    Showing {(recentPage - 1) * RECENT_PAGE_SIZE + 1}–{Math.min(recentPage * RECENT_PAGE_SIZE, recentUpgrades.length)} of {recentUpgrades.length}
                  </p>
                  <div className="flex items-center gap-1">
                    <Button variant="outline" size="sm" className="h-8 px-3"
                      disabled={recentPage <= 1}
                      onClick={() => setRecentPage(p => Math.max(1, p - 1))}>Prev</Button>
                    <span className="text-xs px-2">Page {recentPage} of {Math.ceil(recentUpgrades.length / RECENT_PAGE_SIZE)}</span>
                    <Button variant="outline" size="sm" className="h-8 px-3"
                      disabled={recentPage >= Math.ceil(recentUpgrades.length / RECENT_PAGE_SIZE)}
                      onClick={() => setRecentPage(p => Math.min(Math.ceil(recentUpgrades.length / RECENT_PAGE_SIZE), p + 1))}>Next</Button>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      )}

      {/* ── Collect Fee & Upgrade Dialog ────────────────────────────────────── */}
      {showUpgFeeDialog && upgFeeRecord && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-2xl p-4 sm:p-6 w-full max-w-lg space-y-4 shadow-xl max-h-[85vh] overflow-y-auto">
            <div className="flex items-center justify-between">
              <h3 className="text-lg font-semibold">Collect Payment</h3>
              <button onClick={() => setShowUpgFeeDialog(false)} className="text-slate-400 hover:text-slate-700"><X className="h-5 w-5" /></button>
            </div>
            <p className="text-sm text-muted-foreground">
              Upgradation fee: <strong>Rs.{fmt(upgFeeRecord.upgradation_fee)}</strong>
            </p>
            <div className="space-y-3">
              <div className="space-y-1">
                <Label className="text-xs font-bold uppercase tracking-wider">Payment Date</Label>
                <Input
                  type="date"
                  lang="en-IN"
                  className="h-9 text-sm"
                  value={upgFeeDate}
                  onChange={e => setUpgFeeDate(e.target.value)}
                />
              </div>
              {upgFeeMethod !== 'split' && (
                <div className="space-y-1">
                  <Label className="text-xs font-bold uppercase tracking-wider">
                    Amount to collect <span className="text-slate-400 font-normal normal-case">(leave blank to pay in full)</span>
                  </Label>
                  <Input
                    type="number" min="0" step="0.01" max={upgFeeRecord.upgradation_fee}
                    className="h-9 text-sm"
                    placeholder={`Full: Rs.${fmt(upgFeeRecord.upgradation_fee)}`}
                    value={upgFeePartial}
                    onChange={e => setUpgFeePartial(e.target.value)}
                  />
                  <p className="text-[10px] text-slate-400">Enter a smaller amount to record a partial payment.</p>
                </div>
              )}
              <div className="space-y-1">
                <Label className="text-xs font-bold uppercase tracking-wider">Payment Method</Label>
                <Select value={upgFeeMethod} onValueChange={setUpgFeeMethod}>
                  <SelectTrigger className="h-9"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {upgFeePayMethods.map(m => <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              {upgFeeMethod === 'split' && (
                <>
                  <div className="grid grid-cols-2 gap-3 p-3 rounded-xl border border-orange-200 bg-orange-50">
                    <div className="space-y-1">
                      <Label className="text-xs font-bold uppercase tracking-wider">Cash</Label>
                      <Input type="number" min={0} step="0.01" className="h-9 text-sm" value={upgFeeSplitCash} onChange={e => setUpgFeeSplitCash(e.target.value)} placeholder="0" />
                    </div>
                    <div className="space-y-1">
                      <Label className="text-xs font-bold uppercase tracking-wider">Online</Label>
                      <Input type="number" min={0} step="0.01" className="h-9 text-sm" value={upgFeeSplitOnline} onChange={e => setUpgFeeSplitOnline(e.target.value)} placeholder="0" />
                    </div>
                    <p className="col-span-2 text-[10px] text-slate-500">Cash + Online must equal the total amount.</p>
                  </div>
                  <div className="flex items-center justify-between px-3 py-2.5 rounded-xl bg-slate-50 border border-slate-200">
                    <span className="text-xs font-bold uppercase tracking-wider text-slate-500">Amount to collect</span>
                    <span className="text-base font-bold text-slate-900">Rs.{fmt((parseFloat(upgFeeSplitCash) || 0) + (parseFloat(upgFeeSplitOnline) || 0))}</span>
                  </div>
                </>
              )}
              {upgFeeMethod !== 'cash' && upgFeeMethod !== 'split' && (
                <div className="space-y-1">
                  <Label className="text-xs font-bold uppercase tracking-wider">Transaction ID / Ref No.</Label>
                  <Input className="h-9 text-sm" value={upgFeeTxn} onChange={e => setUpgFeeTxn(e.target.value)} placeholder="UTR / Cheque no." />
                </div>
              )}
              <div className="space-y-1">
                <Label className="text-xs font-bold uppercase tracking-wider">Remarks</Label>
                <Input className="h-9 text-sm" value={upgFeeRemarks} onChange={e => setUpgFeeRemarks(e.target.value)} placeholder="Optional" />
              </div>
            </div>
            <div className="flex flex-wrap gap-2 justify-end pt-2">
              <Button variant="outline" onClick={() => setShowUpgFeeDialog(false)}>Cancel</Button>
              <Button onClick={() => submitUpgFeePayment(false)} disabled={upgFeeProcessing} className="bg-orange-500 hover:bg-orange-600 text-white">
                {upgFeeProcessing ? <Loader2 className="h-4 w-4 animate-spin mr-2" /> : <CreditCard className="h-4 w-4 mr-2" />}
                {upgFeeRecord?.auto_upgrade === false ? 'Collect Fee' : 'Collect & Upgrade'}
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* ── Payment Dialog ───────────────────────────────────────────────────── */}
      {showPayDialog && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-2xl p-4 sm:p-6 w-full max-w-lg space-y-4 shadow-xl max-h-[85vh] overflow-y-auto">
            <h3 className="text-lg font-semibold">Collect Upgradation Fee</h3>
            <p className="text-sm text-muted-foreground">
              Amount: <strong>Rs.{fmt(result?.upgradation_fee)}</strong>
            </p>
            <div className="space-y-3">
              <div className="space-y-1">
                <Label>Amount to collect <span className="text-slate-400 font-normal">(leave blank to pay in full)</span></Label>
                <Input
                  type="number" min="0" step="0.01" max={result?.upgradation_fee}
                  placeholder={`Full: Rs.${fmt(result?.upgradation_fee)}`}
                  value={payAmount}
                  onChange={e => setPayAmount(e.target.value)}
                />
                <p className="text-[10px] text-slate-400">Enter a smaller amount to record a partial payment.</p>
              </div>
              <div className="space-y-1">
                <Label>Payment Method</Label>
                <Select value={payMethod} onValueChange={setPayMethod}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {PAYMENT_METHODS_WITH_POS.map(m => <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              {payMethod === 'split' && (
                <div className="grid grid-cols-2 gap-2 p-3 rounded-xl border border-orange-200 bg-orange-50">
                  <div className="space-y-1">
                    <Label className="text-xs">Cash</Label>
                    <Input type="number" min={0} step="0.01" value={paySplitCash} onChange={e => setPaySplitCash(e.target.value)} placeholder="0" />
                  </div>
                  <div className="space-y-1">
                    <Label className="text-xs">Online</Label>
                    <Input type="number" min={0} step="0.01" value={paySplitOnline} onChange={e => setPaySplitOnline(e.target.value)} placeholder="0" />
                  </div>
                  <p className="col-span-2 text-[10px] text-slate-500">
                    Cash + Online must equal the amount being collected.
                  </p>
                </div>
              )}
              {payMethod !== 'cash' && payMethod !== 'split' && (
                <div className="space-y-1">
                  <Label>Transaction ID</Label>
                  <Input value={payTxn} onChange={e => setPayTxn(e.target.value)} placeholder="UTR / cheque no." />
                </div>
              )}
              <div className="space-y-1">
                <Label>Remarks</Label>
                <Input value={payRemarks} onChange={e => setPayRemarks(e.target.value)} placeholder="Optional note" />
              </div>
            </div>
            <div className="flex flex-wrap gap-2 justify-end pt-2">
              <Button variant="outline" onClick={() => setShowPayDialog(false)}>Cancel</Button>
              <Button onClick={() => payUpgradationFee(false)} disabled={paying} className="bg-orange-500 hover:bg-orange-600 text-white">
                {paying ? <Loader2 className="h-4 w-4 animate-spin mr-2" /> : null}
                Confirm Payment
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* ── Collect Pending Fees Dialog ──────────────────────────────────────── */}
      {showCollectDialog && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-2xl p-4 sm:p-6 w-full max-w-lg space-y-4 shadow-xl max-h-[85vh] overflow-y-auto">
            <h3 className="text-lg font-semibold">Collect Pending Fees</h3>
            <p className="text-sm text-muted-foreground">Student: <strong>{collectStudent?.first_name} {collectStudent?.last_name}</strong></p>
            {collectLoading ? (
              <div className="flex items-center justify-center py-6"><Loader2 className="h-5 w-5 animate-spin text-orange-500" /></div>
            ) : pendingEntries.length === 0 ? (
              <p className="text-sm text-green-600">No pending fees found.</p>
            ) : (
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs text-muted-foreground">Select the fees to collect</span>
                  <div className="flex gap-3 text-xs">
                    <button type="button" className="text-orange-600 hover:underline font-medium"
                      onClick={() => setCollectIds(pendingEntries.map(e => e.ledger_id))}>
                      Select all
                    </button>
                    <button type="button" className="text-slate-500 hover:underline font-medium"
                      onClick={() => {
                        // Keep mandatory entries (upgradation fee) even on clear
                        const mandatory = collectRowId
                          ? pendingEntries.filter(e => e.fee_component === 'upgradation').map(e => e.ledger_id)
                          : [];
                        setCollectIds(mandatory);
                      }}>
                      Clear
                    </button>
                  </div>
                </div>
                <div className="max-h-48 overflow-y-auto space-y-1 border rounded-lg p-2">
                  {pendingEntries.map(e => {
                    const paid = Number(e.amount_paid || 0);
                    const remaining = e.remaining_balance != null && e.remaining_balance >= 0
                      ? Number(e.remaining_balance)
                      : Math.max(0, Number(e.net_amount || 0) - paid);
                    // Upgradation fee is mandatory when opened from history — lock the checkbox
                    const isMandatory = !!collectRowId && e.fee_component === 'upgradation';
                    return (
                    <label key={e.ledger_id} className={`flex items-center gap-3 text-sm rounded px-2 py-1 ${isMandatory ? 'cursor-default bg-orange-50' : 'cursor-pointer hover:bg-slate-50'}`}>
                      <input
                        type="checkbox"
                        checked={collectIds.includes(e.ledger_id)}
                        disabled={isMandatory}
                        onChange={ev => {
                          if (isMandatory) return;
                          setCollectIds(prev => ev.target.checked ? [...prev, e.ledger_id] : prev.filter(id => id !== e.ledger_id));
                        }}
                      />
                      <span className="flex-1">
                        {(e.description || e.fee_component || '').replace(' (seeded due)', '')}
                        {isMandatory && <span className="ml-1.5 text-[10px] font-semibold text-orange-600 uppercase tracking-wide">Required</span>}
                        {paid > 0 && (
                          <span className="block text-[10px] text-amber-600">Paid Rs.{fmt(paid)} of Rs.{fmt(e.net_amount)}</span>
                        )}
                      </span>
                      <span className="font-medium">Rs.{fmt(remaining)}</span>
                    </label>
                    );
                  })}
                </div>
                <p className="text-sm font-medium text-right">
                  Total: Rs.{fmt(pendingEntries.filter(e => collectIds.includes(e.ledger_id)).reduce((s, e) => {
                    const paid = Number(e.amount_paid || 0);
                    const remaining = e.remaining_balance != null && e.remaining_balance >= 0
                      ? Number(e.remaining_balance)
                      : Math.max(0, Number(e.net_amount || 0) - paid);
                    return s + remaining;
                  }, 0))}
                </p>
                {collectIds.length >= 1 && collectMethod !== 'split' && (() => {
                  // Total still due across the selected fees — a smaller amount
                  // is a partial payment, spread oldest-first across them.
                  const selectedRemaining = pendingEntries
                    .filter(e => collectIds.includes(e.ledger_id))
                    .reduce((s, e) => {
                      const paid = Number(e.amount_paid || 0);
                      const rem = e.remaining_balance != null && e.remaining_balance >= 0
                        ? Number(e.remaining_balance)
                        : Math.max(0, Number(e.net_amount || 0) - paid);
                      return s + rem;
                    }, 0);
                  return (
                    <div className="space-y-1">
                      <Label>Amount to collect <span className="text-slate-400 font-normal">(blank = full)</span></Label>
                      <Input
                        type="number" min="0" step="0.01" max={selectedRemaining}
                        placeholder={`Full: Rs.${fmt(selectedRemaining)}`}
                        value={collectPartial}
                        onChange={e => setCollectPartial(e.target.value)}
                      />
                      <p className="text-[10px] text-slate-400">
                        Leave blank to collect the full Rs.{fmt(selectedRemaining)}. Enter a smaller amount to record a partial payment{collectIds.length > 1 ? ' (applied oldest fee first)' : ''}.
                      </p>
                    </div>
                  );
                })()}
                <div className="space-y-1">
                  <Label>Payment Method</Label>
                  <Select value={collectMethod} onValueChange={setCollectMethod}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {PAYMENT_METHODS_WITH_POS.map(m => <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </div>
                {collectMethod === 'split' && (
                  <>
                    <div className="grid grid-cols-2 gap-2 p-3 rounded-xl border border-orange-200 bg-orange-50">
                      <div className="space-y-1">
                        <Label className="text-xs">Cash</Label>
                        <Input type="number" min={0} step="0.01" value={collectSplitCash} onChange={e => setCollectSplitCash(e.target.value)} placeholder="0" />
                      </div>
                      <div className="space-y-1">
                        <Label className="text-xs">Online</Label>
                        <Input type="number" min={0} step="0.01" value={collectSplitOnline} onChange={e => setCollectSplitOnline(e.target.value)} placeholder="0" />
                      </div>
                      <p className="col-span-2 text-[10px] text-slate-500">
                        Cash + Online must equal the total being collected.
                      </p>
                    </div>
                    <div className="flex items-center justify-between px-3 py-2.5 rounded-xl bg-slate-50 border border-slate-200">
                      <span className="text-xs font-bold uppercase tracking-wider text-slate-500">Amount to collect</span>
                      <span className="text-base font-bold text-slate-900">Rs.{fmt((parseFloat(collectSplitCash) || 0) + (parseFloat(collectSplitOnline) || 0))}</span>
                    </div>
                  </>
                )}
                {collectMethod !== 'cash' && collectMethod !== 'split' && (
                  <div className="space-y-1">
                    <Label>Transaction ID</Label>
                    <Input value={collectTxn} onChange={e => setCollectTxn(e.target.value)} placeholder="UTR / cheque no." />
                  </div>
                )}
              </div>
            )}
            <div className="flex flex-wrap gap-2 justify-end pt-2">
              <Button variant="outline" onClick={() => setShowCollectDialog(false)}>Cancel</Button>
              {!collectLoading && pendingEntries.length > 0 && (
                <>
                <Button onClick={() => payPendingFees(false)} disabled={collectPaying || !collectIds.length} className="bg-orange-500 hover:bg-orange-600 text-white">
                  {collectPaying ? <><Loader2 className="h-4 w-4 animate-spin mr-2" />Processing...</> : 'Confirm Payment'}
                </Button>
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ── View Details Dialog ─────────────────────────────────────────────── */}
      {viewRow && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50" onClick={() => setViewRow(null)}>
          <div className="bg-white rounded-2xl p-6 w-full max-w-md shadow-xl" onClick={e => e.stopPropagation()}>
            <h3 className="text-lg font-semibold mb-4">Upgradation Details</h3>
            <dl className="space-y-2.5 text-sm">
              <div className="flex justify-between gap-4">
                <dt className="text-muted-foreground">Student</dt>
                <dd className="font-medium text-right">{viewRow.student_name || viewRow.student_id}</dd>
              </div>
              {viewRow.admission_number && (
                <div className="flex justify-between gap-4">
                  <dt className="text-muted-foreground">Admission No.</dt>
                  <dd className="font-medium text-right">{viewRow.admission_number}</dd>
                </div>
              )}
              <div className="flex justify-between gap-4">
                <dt className="text-muted-foreground">From</dt>
                <dd className="font-medium text-right">
                  {fmtClassSec(viewRow.from_class, viewRow.from_section, viewRow.from_stream)}
                </dd>
              </div>
              <div className="flex justify-between gap-4">
                <dt className="text-muted-foreground">To</dt>
                <dd className="font-medium text-right">
                  {fmtClassSec(viewRow.to_class, viewRow.to_section, viewRow.to_stream)}
                </dd>
              </div>
              <div className="flex justify-between gap-4">
                <dt className="text-muted-foreground">Academic Year</dt>
                <dd className="font-medium text-right">{viewRow.academic_year}</dd>
              </div>
              <div className="flex justify-between gap-4">
                <dt className="text-muted-foreground">Upgradation Fee</dt>
                <dd className="font-medium text-right">
                  {viewRow.upgradation_fee > 0 ? `Rs.${fmt(viewRow.upgradation_fee)}` : '—'}
                </dd>
              </div>
              <div className="flex justify-between gap-4 items-center">
                <dt className="text-muted-foreground">Fee Status</dt>
                <dd className="text-right">
                  {viewRow.upgradation_fee > 0
                    ? viewRow.upgradation_fee_paid
                      ? <Badge className="bg-green-100 text-green-700">Paid</Badge>
                      : <Badge variant="destructive">Pending</Badge>
                    : <span className="text-muted-foreground">—</span>}
                </dd>
              </div>
              {viewRow.notes && (
                <div className="flex justify-between gap-4">
                  <dt className="text-muted-foreground">Notes</dt>
                  <dd className="font-medium text-right">{viewRow.notes}</dd>
                </div>
              )}
              <div className="flex justify-between gap-4">
                <dt className="text-muted-foreground">Performed on</dt>
                <dd className="font-medium text-right">{isoToDisplay(viewRow.created_at)}</dd>
              </div>
            </dl>

            {/* Payments timeline — useful for partial payments where each
                receipt has its own row + amount. */}
            {viewRow.upgradation_fee > 0 && (
              <div className="mt-5 pt-4 border-t">
                <p className="text-sm font-semibold mb-2">Payment History</p>
                {viewPaymentsLoading ? (
                  <p className="text-xs text-muted-foreground flex items-center gap-2"><Loader2 className="h-3 w-3 animate-spin" /> Loading…</p>
                ) : viewPayments.length === 0 ? (
                  <p className="text-xs text-muted-foreground">No payments recorded yet.</p>
                ) : (
                  <ul className="space-y-1.5 max-h-56 overflow-y-auto">
                    {viewPayments.map(p => (
                      <li key={p.payment_id} className="flex items-center justify-between gap-2 text-xs px-2 py-1.5 rounded-lg bg-slate-50 border border-slate-100">
                        <div className="min-w-0">
                          <p className="font-medium text-slate-900">
                            Rs.{fmt(p.amount)} <span className="font-normal text-muted-foreground">· {fmtPaymentMethod(p.payment_method)}</span>
                          </p>
                          <p className="text-[10px] text-muted-foreground truncate">
                            {isoToDisplay(p.payment_date || p.created_at)}
                            {p.receipt_number && <> · {p.receipt_number}</>}
                          </p>
                        </div>
                        <Button
                          size="sm" variant="ghost" className="h-7 px-2 text-xs shrink-0"
                          onClick={() => openReceiptPreview(p.payment_id, p.receipt_number)}
                          title="Preview / download receipt"
                        >
                          <Download className="h-3.5 w-3.5" />
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            <div className="flex justify-end pt-4">
              <Button variant="outline" onClick={() => setViewRow(null)}>Close</Button>
            </div>
          </div>
        </div>
      )}

      {/* ── Reject Confirmation Dialog ──────────────────────────────────────── */}
      {rejectId && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50" onClick={() => !approvingId && setRejectId(null)}>
          <div className="bg-white rounded-2xl p-6 max-w-md w-full mx-4 space-y-4" onClick={(e) => e.stopPropagation()}>
            <h3 className="font-semibold text-lg">Reject Upgrade Request</h3>
            <p className="text-sm text-muted-foreground">
              The student will remain in their current class. This action cannot be undone.
            </p>
            <div className="space-y-1">
              <Label>Reason (optional)</Label>
              <Input
                value={rejectReason}
                onChange={(e) => setRejectReason(e.target.value)}
                placeholder="e.g. Fees still pending"
              />
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setRejectId(null)} disabled={!!approvingId}>Cancel</Button>
              <Button
                className="bg-red-600 hover:bg-red-700 text-white"
                onClick={rejectUpgrade}
                disabled={!!approvingId}
              >
                {approvingId === rejectId && <Loader2 className="h-4 w-4 animate-spin mr-2" />}
                Confirm Reject
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Receipt preview shown right after a successful Collect Fee */}
      {receiptPreview && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-2xl w-full max-w-3xl max-h-[90vh] flex flex-col shadow-xl overflow-hidden">
            <div className="flex items-center justify-between px-4 py-3 border-b">
              <div className="flex items-center gap-2">
                <CheckCircle2 className="h-5 w-5 text-green-600" />
                <span className="font-semibold text-sm">Payment recorded</span>
                {receiptPreview.receiptNumber && (
                  <span className="text-xs font-mono text-muted-foreground ml-2">
                    Receipt: {receiptPreview.receiptNumber}
                  </span>
                )}
              </div>
              <button onClick={closeReceiptPreview} className="text-slate-400 hover:text-slate-900" aria-label="Close">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="flex-1 min-h-[60vh] bg-slate-100">
              <iframe src={receiptPreview.url} title="Fee receipt" className="w-full h-full min-h-[60vh] border-0" />
            </div>
            <div className="flex justify-end gap-2 p-3 border-t">
              <Button variant="outline" size="sm" onClick={() => window.open(receiptPreview.url, '_blank')}>
                <Eye className="h-4 w-4 mr-2" /> Open in new tab
              </Button>
              <Button variant="outline" size="sm" onClick={() => {
                const a = document.createElement('a');
                a.href = receiptPreview.url;
                a.download = `receipt-${receiptPreview.receiptNumber || 'fee'}.pdf`;
                document.body.appendChild(a); a.click(); a.remove();
              }}>
                <Download className="h-4 w-4 mr-2" /> Download PDF
              </Button>
              <Button size="sm" onClick={closeReceiptPreview}>Done</Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
