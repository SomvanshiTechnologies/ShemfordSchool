import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useAuth } from '../contexts/AuthContext';
import { useSession } from '../contexts/SessionContext';
import api from '../lib/api';
import { downloadBlobResponse } from '../lib/download';
import { getCached, setCached, invalidatePrefix } from '../lib/pageCache';
import { PAYMENT_METHODS_WITH_POS, fetchPaymentMethods, fmtPaymentMethod } from '../lib/paymentMethods';
import { clampISODate, todayISO } from '../lib/dateBounds';

const TopProgressBar = ({ active }) =>
  active ? (
    <div className="fixed top-0 left-0 right-0 z-[9999] h-[2px] overflow-hidden" style={{ background: '#fde8c8' }}>
      <div className="h-full w-2/5" style={{ background: '#E88A1A', animation: 'topbar-slide 1.4s ease-in-out infinite' }} />
    </div>
  ) : null;
import { Card, CardContent, CardHeader, CardTitle } from './ui/card';
import { Button } from './ui/button';
import { Input } from './ui/input';
import { Label } from './ui/label';
import { Badge } from './ui/badge';
import { Tabs, TabsContent, TabsList, TabsTrigger } from './ui/tabs';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './ui/select';
import { Popover, PopoverContent, PopoverTrigger } from './ui/popover';
import { Checkbox } from './ui/checkbox';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from './ui/table';
import { toast } from 'sonner';
import {
  Search, CreditCard, FileText, AlertTriangle, Loader2, Mail,
  Settings, TrendingUp, ChevronDown, ChevronRight, CheckCircle2,
  Clock, XCircle, Download, ExternalLink, Printer, Plus, Edit2, RefreshCw, BookOpen,
  Smartphone, Wifi, WifiOff, X, Trash2, Undo2
} from 'lucide-react';
import { useSearchParams } from 'react-router-dom';
import { RazorpayCheckout } from './RazorpayCheckout';
import FeesReports from './FeesReports';
import { DiscountCategoryPicker, DiscountCategoriesDialog } from './DiscountCategories';
import { openReceiptTab, RECEIPT_TAB_BLOCKED_MSG } from '../lib/receiptTab';

const FEE_COMPONENTS = [
  { key: 'registration_fee', label: 'Registration Fee', type: 'one_time', tip: 'One-time fee at time of inquiry/registration' },
  { key: 'admission_fee', label: 'Admission Fee', type: 'one_time', tip: 'One-time fee at time of admission (sibling discount applies, per Fee Config)' },
  { key: 'caution_deposit', label: 'Caution Deposit', type: 'one_time', tip: 'Refundable security deposit' },
  { key: 'annual_charge', label: 'Annual Charge', type: 'yearly', tip: 'Charged once per academic year' },
  { key: 'activity_fee', label: 'Activity Fee', type: 'yearly', tip: 'Charged once per academic year' },
  { key: 'exam_fee', label: 'Exam Fee', type: 'yearly', tip: 'Charged once per academic year' },
  { key: 'lab_fee', label: 'Lab Fee', type: 'yearly', tip: 'For science/computer streams and classes 9–12' },
  { key: 'ai_robotics_fee', label: 'AI & Robotics Fee', type: 'yearly', tip: 'Yearly AI & Robotics fee (Class IX & X only)' },
  { key: 'monthly_tuition', label: 'Monthly Fee (Tuition + E-Learning)', type: 'monthly', tip: 'One amount per month, tuition and e-learning together; 1st month collected at admission; sibling discount applies, per Fee Config' },
  { key: 'upgradation_fee', label: 'Upgradation Fee', type: 'one_time', tip: 'Charged when student is promoted to next class' },
  { key: 'late_fee', label: 'Fine per Day (Tuition)', type: 'monthly', tip: 'Charged for every day after the due date, on tuition only, with no maximum. Leave 0 for no fine.' },
];

const TYPE_COLORS = {
  one_time: 'bg-blue-50 text-blue-700 border-blue-200',
  yearly: 'bg-purple-50 text-purple-700 border-purple-200',
  monthly: 'bg-green-50 text-green-700 border-green-200',
};

const STATUS_COLORS = {
  paid: 'bg-emerald-50 text-emerald-700 border border-emerald-200',
  pending: 'bg-amber-50 text-amber-700 border border-amber-200',
  overdue: 'bg-red-50 text-red-600 border border-red-200',
  waived: 'bg-gray-50 text-gray-500 border border-gray-200',
};

const STATUS_LABELS = {};

const CURRENT_YEAR = (() => {
  const now = new Date();
  return now.getMonth() >= 3 ? `${now.getFullYear()}-${now.getFullYear() + 1}` : `${now.getFullYear() - 1}-${now.getFullYear()}`;
})();

const ACADEMIC_YEARS = [CURRENT_YEAR,
  (() => { const [s] = CURRENT_YEAR.split('-'); return `${+s + 1}-${+s + 2}`; })(),
  (() => { const [s] = CURRENT_YEAR.split('-'); return `${+s - 1}-${+s}`; })(),
];

// ─── Small helpers ────────────────────────────────────────────────────────────

const fmt = (n) => n != null ? `Rs.${Number(n).toLocaleString('en-IN', { minimumFractionDigits: 0 })}` : '—';

// Date helpers: backend uses YYYY-MM-DD, UI collects/displays DD/MM/YYYY
const isoToDDMMYYYY = (iso) => {
  if (!iso) return '';
  const m = String(iso).match(/^(\d{4})-(\d{2})-(\d{2})/);
  return m ? `${m[3]}/${m[2]}/${m[1]}` : '';
};
const ddmmyyyyToIso = (str) => {
  if (!str) return '';
  const m = String(str).trim().match(/^(\d{2})[-/](\d{2})[-/](\d{4})$/);
  if (!m) return '';
  const [, dd, mm, yyyy] = m;
  const d = new Date(`${yyyy}-${mm}-${dd}T00:00:00`);
  if (Number.isNaN(d.getTime()) || d.getDate() !== +dd || d.getMonth() + 1 !== +mm) return '';
  return `${yyyy}-${mm}-${dd}`;
};
const todayDDMMYYYY = () => isoToDDMMYYYY(new Date().toISOString().slice(0, 10));

const StatusBadge = ({ status }) => (
  <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium capitalize ${STATUS_COLORS[status] || 'bg-gray-50 text-gray-600 border border-gray-200'}`}>
    {status === 'paid' && <CheckCircle2 className="h-3 w-3" />}
    {status === 'overdue' && <AlertTriangle className="h-3 w-3" />}
    {status === 'pending' && <Clock className="h-3 w-3" />}
    {STATUS_LABELS[status] || status}
  </span>
);

// ─── Main Component ───────────────────────────────────────────────────────────

const FeesPage = () => {
  const { user } = useAuth();
  const { viewSession, sessionBounds, availableSessions } = useSession();
  const [searchParams] = useSearchParams();
  const isParent = user?.role === 'parent';
  const isStudent = user?.role === 'student';
  const isAdmin = user?.role === 'admin' || user?.role === 'accountant';
  // Accountants: payments are always recorded with today's date, and they cannot set discounts.
  const isAccountantOnly = user?.role === 'accountant';
  const noDiscountAccess = isAccountantOnly && !user?.can_apply_discount;     // an admin controls this per accountant account
  const canGiveDiscount = isAdmin && !noDiscountAccess;                        // admin, or an accountant an admin has allowed

  const [activeTab, setActiveTab] = useState(
    searchParams.get('tab') || (isParent || isStudent ? 'my-fees' : 'collect')
  );
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  // Fee component config state
  const [feeConfigs, setFeeConfigs] = useState([]);
  const [classes, setClasses] = useState([]);
  const [selectedYear, setSelectedYear] = useState(viewSession || CURRENT_YEAR);
  const [showConfigDialog, setShowConfigDialog] = useState(false);
  const [editingConfig, setEditingConfig] = useState(null);
  const [configForm, setConfigForm] = useState({});
  const [savingConfig, setSavingConfig] = useState(false);

  // Annual increase
  const [showIncreaseDialog, setShowIncreaseDialog] = useState(false);
  const [increasePercent, setIncreasePercent] = useState(10);
  const [applyingIncrease, setApplyingIncrease] = useState(false);

  // Student ledger / collect
  const [students, setStudents] = useState([]);
  // /fees?student=<id> (the Students page "Collect Fees" item) opens that student's fees straight away
  const [selectedStudentId, setSelectedStudentId] = useState(() => (isAdmin ? (searchParams.get('student') || '') : ''));
  const prevViewSession = useRef(null);
  const [studentLedger, setStudentLedger] = useState(null);
  const [loadingLedger, setLoadingLedger] = useState(false);
  const [myChildren, setMyChildren] = useState([]);
  const [collectClassFilter, setCollectClassFilter] = useState('all');
  const [collectSectionFilter, setCollectSectionFilter] = useState('all');
  const COLLECT_PAGE_SIZE = 10;
  const [collectPage, setCollectPage] = useState(1);

  // Payment dialog
  const [showPayDialog, setShowPayDialog] = useState(false);
  const [payLedgerIds, setPayLedgerIds] = useState([]);
  const freshPayForm = () => ({ method: 'cash', transaction_id: '', remarks: '', payment_date: todayDDMMYYYY(), split_cash: '', split_online: '', partial_amount: '',
    discount_heads: {}, discount_mode: 'amount', discount_total: '', discount_category: '', discount_reason: '',
    discount_open: false });
  // discount_heads: { fee_component: 'rupees' } typed by the person collecting. discount_total (Rs or %) is used ONLY when no fee
  // has an amount typed against it - then it is taken off the total of the selected fees.
  const [payForm, setPayForm] = useState(freshPayForm);
  const payCatRef = useRef(null);
  const [processingPayment, setProcessingPayment] = useState(false);
  const [payingAction, setPayingAction] = useState('');   // which button was pressed: 'collect' | 'print' (only that one shows the spinner)

  // Admission fee payment dialog
  const [showAdmissionPayDialog, setShowAdmissionPayDialog] = useState(false);
  const [admissionPayForm, setAdmissionPayForm] = useState({ method: 'cash', transaction_id: '', remarks: '', split_cash: '', split_online: '' });
  const [processingAdmissionPay, setProcessingAdmissionPay] = useState(false);

  // Collect tab: all active students (sorted by most recently paid first)
  const [collectChart, setCollectChart] = useState([]);
  // Due chart
  const [dueChart, setDueChart] = useState([]);
  const [dueSearch, setDueSearch] = useState('');
  // Fee Type filter (category only) — list of fee_component names.
  const [dueFeeSelections, setDueFeeSelections] = useState([]);
  // Duration filter (month) — 'all' or 1-12. Resolved to YYYY-MM at fetch.
  const [dueMonth, setDueMonth] = useState('all');
  // Class / section / session filters, work together with the fee-type multi-select
  const [dueClass, setDueClass] = useState('all');
  const [dueSection, setDueSection] = useState('all');
  const [dueSession, setDueSession] = useState('all');
  const [dueSessions, setDueSessions] = useState([]); // distinct academic years from DB

  // Receipt preview shown immediately after a successful Collect Fee
  const [receiptPreview, setReceiptPreview] = useState(null); // { url, paymentId, receiptNumber }

  // Payment methods (admin-configurable; DB-backed with a static fallback)
  const [paymentMethods, setPaymentMethods] = useState(PAYMENT_METHODS_WITH_POS);
  useEffect(() => { fetchPaymentMethods({ withPos: true }).then(setPaymentMethods); }, []);

  // Concessions
  const [concessions, setConcessions] = useState([]);
  const [showConcessionDialog, setShowConcessionDialog] = useState(false);
  const emptyConcessionForm = { student_id: '', heads: {}, reason: '', category_id: '' };   // heads: { fee_component: 'amount' }
  const [concessionForm, setConcessionForm] = useState(emptyConcessionForm);
  const [showCategoriesDialog, setShowCategoriesDialog] = useState(false);
  const [concessionCategories, setConcessionCategories] = useState(null);   // enabled categories, loaded from the API
  const [discountLocked, setDiscountLocked] = useState(false);   // opened from a student's own page: student is fixed, no search
  const [concessionTried, setConcessionTried] = useState(false);            // show validation only after a submit attempt
  const [concessionStudentSearch, setConcessionStudentSearch] = useState('');
  const [applyingConcession, setApplyingConcession] = useState(false);

  // Reminders
  const [sendingReminders, setSendingReminders] = useState(false);

  // Refresh overdue
  const [refreshingOverdue, setRefreshingOverdue] = useState(false);

  // Student search bar (Collect tab)
  const [studentSearch, setStudentSearch] = useState('');
  const [studentSearchResults, setStudentSearchResults] = useState([]);
  const [searchingStudents, setSearchingStudents] = useState(false);
  const [showSearchDropdown, setShowSearchDropdown] = useState(false);
  const searchDebounceRef = useRef(null);
  const searchInputRef = useRef(null);

  // POS terminal payment
  const [showPosDialog, setShowPosDialog] = useState(false);
  const [posForm, setPosForm] = useState({ device_id: '', mode: 'ALL' });
  const [posOrderId, setPosOrderId] = useState(null);
  const [posStatus, setPosStatus] = useState('idle'); // idle|polling|success|failed|cancelled
  const [posReceipt, setPosReceipt] = useState(null);
  const [posPaymentId, setPosPaymentId] = useState(null);
  const [posMessage, setPosMessage] = useState('');
  const posPollingRef = useRef(null);

  // ── Fetch data ────────────────────────────────────────────────────────────

  const fetchConfigs = useCallback(async () => {
    try {
      const [cfgRes, clsRes] = await Promise.all([
        api.get('/fees/components', { params: { academic_year: selectedYear } }).catch(() => ({ data: [] })),
        api.get('/classes').catch(() => ({ data: [] })),
      ]);
      setFeeConfigs(cfgRes.data);
      setClasses(clsRes.data);
    } catch {}
  }, [selectedYear]);

  const fetchAdminData = useCallback(async () => {
    // SWR: show cached immediately if present
    const cached = getCached('fees:admin-data');
    if (cached) {
      setStudents(cached.students);
      setCollectChart(cached.collect ?? []);
      setConcessions(cached.concessions);
      setLoading(false);
    }
    setRefreshing(true);
    try {
      const ay = viewSession ? { academic_year: viewSession } : {};
      const [studRes, collectRes, concRes, sessRes] = await Promise.all([
        api.get('/students', { params: { is_active: true, limit: 500, ...ay } }).catch(() => ({ data: [] })),
        api.get('/fees/due-chart', { params: ay }).catch(() => ({ data: [] })),
        api.get('/fees/concessions').catch(() => ({ data: [] })),
        api.get('/fees/sessions').catch(() => ({ data: [] })),
      ]);
      const studArr    = studRes.data.students ?? (Array.isArray(studRes.data) ? studRes.data : []);
      const collectArr = Array.isArray(collectRes.data) ? collectRes.data : [];
      const concArr    = Array.isArray(concRes.data) ? concRes.data : [];
      setStudents(studArr);
      setCollectChart(collectArr);
      setConcessions(concArr);
      setDueSessions(Array.isArray(sessRes.data) ? sessRes.data : []);
      setCached('fees:admin-data', { students: studArr, collect: collectArr, concessions: concArr });
    } catch {}
    finally { setRefreshing(false); }
  }, [viewSession]);

  // Refetch the due chart whenever any due-tab filter changes.
  // Admin/accountant only — /fees/due-chart is staff-scoped, so running it for
  // a student/parent would 403 ("Access denied") on their My Fees page.
  useEffect(() => {
    if (!isAdmin) return;
    let active = true;
    const params = {};
    if (dueFeeSelections.length > 0) {
      params.fee_selections = dueFeeSelections.join(',');
    }
    if (dueClass && dueClass !== 'all') params.class_name = dueClass;
    if (dueSection && dueSection !== 'all') params.section = dueSection;
    // Due-tab session filter wins; otherwise scope to the global session.
    const ay = (dueSession && dueSession !== 'all') ? dueSession : viewSession;
    if (ay) params.academic_year = ay;
    // Duration filter → YYYY-MM. Indian academic year: Apr-Dec use the start
    // year, Jan-Mar use the next year.
    if (dueMonth && dueMonth !== 'all' && ay) {
      const startYear = Number(String(ay).split('-')[0]);
      const m = Number(dueMonth);
      const y = m >= 4 ? startYear : startYear + 1;
      params.month = `${y}-${String(m).padStart(2, '0')}`;
    }
    api.get('/fees/due-chart', { params })
      .then(r => { if (active) setDueChart(Array.isArray(r.data) ? r.data : []); })
      .catch(() => {});
    return () => { active = false; };
  }, [dueFeeSelections, dueClass, dueSection, dueSession, dueMonth, viewSession]);

  const fetchParentData = useCallback(async () => {
    try {
      const res = await api.get('/students');
      // For role=student the backend returns {students: [...], total, page, pages};
      // for role=parent it returns a flat array. Handle both shapes.
      const list = res.data?.students ?? (Array.isArray(res.data) ? res.data : []);
      setMyChildren(list);
      // Only set default child once — use functional update to avoid stale closure
      setSelectedStudentId(prev => prev || list[0]?.student_id || '');
    } catch {}
  }, []);

  useEffect(() => {
    setLoading(true);
    // Bust cache on mount so schema changes (new fields like total_paid) are
    // picked up immediately instead of serving a stale sessionStorage entry.
    invalidatePrefix('fees:');
    const init = async () => {
      if (isParent || isStudent) {
        await fetchParentData();
      } else {
        await Promise.all([fetchConfigs(), fetchAdminData()]);
      }
      setLoading(false);
    };
    init();
    // Run once on mount only. The fetch callbacks change with selectedYear /
    // viewSession, but re-running this init on those changes would re-trigger the
    // full loading spinner — the dedicated effects below handle those updates.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (isAdmin) fetchConfigs();
  }, [selectedYear, isAdmin, fetchConfigs]);

  useEffect(() => {
    if (!selectedStudentId) return;
    setPayLedgerIds([]);
    setStudentLedger(null);
    setLoadingLedger(true);
    const controller = new AbortController();
    api.get(`/fees/ledger/${selectedStudentId}`, { signal: controller.signal })
      .then(res => setStudentLedger(res.data))
      .catch(err => { if (!controller.signal.aborted) setStudentLedger(null); })
      .finally(() => { if (!controller.signal.aborted) setLoadingLedger(false); });
    return () => controller.abort();
  }, [selectedStudentId]);

  // When the admin switches academic session, clear the selected student so a
  // previous session's student/ledger doesn't linger under the new session.
  // Also follow the session for the fee-config year, so configs default to the
  // selected session rather than the calendar year.
  useEffect(() => {
    if (viewSession) setSelectedYear(viewSession);
    // Only clear the selected student for admins — parents/students stay on
    // their own record regardless of which session is viewed.
    if (isAdmin) {
      // only a real switch from one session to another clears the student; page load does not (so a student chosen through
      // /fees?student=<id> stays)
      if (prevViewSession.current && prevViewSession.current !== viewSession) {
        setSelectedStudentId('');
        setStudentLedger(null);
        setStudentSearch('');
        setStudentSearchResults([]);
      }
    }
    prevViewSession.current = viewSession;
    setPayLedgerIds([]);
    // Refresh the bulk student/concession list for the newly selected session
    // so it doesn't linger on the previous year's data (the due chart and
    // fee configs already refetch via their own session-keyed effects).
    if (isAdmin) fetchAdminData();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewSession]);

  // ── Config form helpers ───────────────────────────────────────────────────

  const openConfigDialog = (existing = null, classDefault = '') => {
    if (existing) {
      setEditingConfig(existing);
      // one monthly amount: an older configuration's tuition + e-learning are shown (and saved) added together
      setConfigForm({ ...existing, monthly_tuition: (Number(existing.monthly_tuition) || 0) + (Number(existing.e_learning_fee) || 0), e_learning_fee: 0, monthly_fee_combined: true });
    } else {
      setEditingConfig(null);
      setConfigForm({
        class_name: classDefault,
        stream: null,
        academic_year: selectedYear,
        registration_fee: 0, admission_fee: 0, caution_deposit: 0,
        annual_charge: 0, activity_fee: 0, exam_fee: 0, lab_fee: 0,
        monthly_tuition: 0, e_learning_fee: 0, monthly_fee_combined: true, upgradation_fee: 0,
        due_day: 10, grace_days: 0, late_fee: 0, late_fee_enabled: false,
        sibling_admission_discount_amount: 0,
        sibling_tuition_discount_amount: 0,
        notes: '',
      });
    }
    setShowConfigDialog(true);
  };

  const saveConfig = async () => {
    if (!configForm.class_name) { toast.error('Class is required'); return; }
    setSavingConfig(true);
    try {
      if (editingConfig?.config_id) {
        await api.put(`/fees/components/${editingConfig.config_id}`, configForm);
      } else {
        await api.post('/fees/components', configForm);
      }
      toast.success('Fee configuration saved');
      setShowConfigDialog(false);
      fetchConfigs();
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Failed to save configuration');
    } finally { setSavingConfig(false); }
  };

  const deleteConfig = async (cfg) => {
    if (!cfg?.config_id) return;
    const label = `${cfg.class_name}${cfg.stream ? ` (${cfg.stream})` : ''} — ${cfg.academic_year}`;
    if (!window.confirm(`Remove the fee configuration for ${label}? This cannot be undone.`)) return;
    try {
      await api.delete(`/fees/components/${cfg.config_id}`);
      toast.success('Fee configuration removed');
      fetchConfigs();
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Failed to remove configuration');
    }
  };

  const applyAnnualIncrease = async () => {
    setApplyingIncrease(true);
    try {
      const res = await api.post('/fees/components/increase', {
        from_year: selectedYear,
        increase_percent: parseFloat(increasePercent),
      });
      toast.success(res.data.message);
      setShowIncreaseDialog(false);
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Failed to apply increase');
    } finally { setApplyingIncrease(false); }
  };

  // ── Payment helpers ───────────────────────────────────────────────────────

  // printAfter=true is the "Collect & Print" button: the payment is saved FIRST, and only then is the
  // receipt opened in a new tab for printing. Plain "Collect" never opens anything by itself.
  const payInFlight = useRef(false);
  const paySelected = async (printAfter = false) => {
    if (payInFlight.current) return;   // ignore a second click / Enter while the first payment is being saved
    if (!payLedgerIds.length) { toast.error('Select at least one entry to pay'); return; }
    const isoPaymentDate = payForm.payment_date ? ddmmyyyyToIso(payForm.payment_date) : '';
    if (payForm.payment_date && !isoPaymentDate) {
      toast.error('Payment date must be in DD/MM/YYYY format');
      return;
    }
    if (isoPaymentDate && isoPaymentDate > new Date().toISOString().slice(0, 10)) {
      toast.error('Payment date cannot be in the future');
      return;
    }
    payInFlight.current = true;
    setPayingAction(printAfter ? 'print' : 'collect');
    setProcessingPayment(true);
    let discountApplied = false;
    try {
      const payload = {
        student_id: selectedStudentId,
        ledger_ids: payLedgerIds,
        payment_method: payForm.method,
        transaction_id: payForm.transaction_id || undefined,
        remarks: payForm.remarks || undefined,
        payment_date: isoPaymentDate || undefined,
      };
      // Partial amount only valid for single-entry selection.
      const partial = parseFloat(payForm.partial_amount);
      if (payLedgerIds.length === 1 && payForm.partial_amount && partial > 0) {
        payload.amount = partial;
      } else if (payForm.partial_amount && payLedgerIds.length !== 1) {
        toast.error('Partial payment supports exactly one selected entry.');
        setProcessingPayment(false);
        return;
      }
      if (payForm.method === 'split') {
        const cash = parseFloat(payForm.split_cash) || 0;
        const online = parseFloat(payForm.split_online) || 0;
        if (cash <= 0 && online <= 0) { toast.error('Enter at least one split amount'); setProcessingPayment(false); return; }
        payload.payment_method = 'split';
        payload.split_payments = { cash, online };
        // Split total defines the amount being collected (spread across the
        // selected entries oldest-first when it's less than the full due).
        payload.amount = cash + online;
      }
      // A discount typed in this dialog is saved FIRST (same endpoint, category rules and audit trail as "Apply Discount"),
      // then the payment is taken on what is left.
      if (canGiveDiscount && payForm.method !== 'pos_terminal' && payDisc.items.length > 0) {
        if (!payForm.discount_category) {
          toast.error('Choose a discount category');
          payCatRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
          payCatRef.current?.querySelector('button')?.focus({ preventScroll: true });
          return;
        }
        await api.post('/fees/concession', {
          student_id: selectedStudentId,
          discounts: payDisc.items.map(x => ({ fee_component: x.h.comp, amount: x.unit })),
          reason: payForm.discount_reason || 'Discount at fee collection',
          category_id: payForm.discount_category,
        });
        discountApplied = true;
      }
      const res = await api.post('/fees/pay', payload);
      toast.success(res.data.message);
      setShowPayDialog(false);
      setPayLedgerIds([]);
      // Clear the partial/split inputs so the next collection starts blank
      // (pay-in-full) instead of carrying over this payment's amount.
      setPayForm(freshPayForm());
      // Bust the fee cache so the collect table re-sorts from fresh server data,
      // not from the stale cached order.
      invalidatePrefix('fees:');
      // Optimistic update: move the paid student to the top immediately so the
      // user sees the change before the background re-fetch completes.
      const nowIso = new Date().toISOString();
      setCollectChart(prev => {
        const idx = prev.findIndex(s => s.student_id === selectedStudentId);
        if (idx < 0) return prev;
        const updated = { ...prev[idx], last_payment_at: nowIso };
        return [updated, ...prev.filter((_, i) => i !== idx)];
      });
      setCollectPage(1);
      const lr = await api.get(`/fees/ledger/${selectedStudentId}`);
      setStudentLedger(lr.data);
      fetchAdminData();
      openReceiptPreview(res.data.payment?.payment_id, res.data.receipt_number, undefined, printAfter === true);
    } catch (e) {
      if (discountApplied) {
        // the discount is already saved: clear it from the form so a retry does not apply it again, and show the new balance
        toast.error(`${e.response?.data?.detail || 'Payment failed'}. The discount was saved; collect again on the new amount.`);
        setPayForm(f => ({ ...f, discount_heads: {}, discount_category: '', discount_reason: '' }));
        invalidatePrefix('fees:');
        api.get(`/fees/ledger/${selectedStudentId}`).then(lr => setStudentLedger(lr.data)).catch(() => {});
      } else {
        toast.error(e.response?.data?.detail || 'Payment failed');
      }
    } finally { payInFlight.current = false; setProcessingPayment(false); }
  };

  // printAfter=true is "Collect & Print": the payment is saved first, then the receipt opens in a new tab.
  const admissionPayInFlight = useRef(false);
  const payAdmissionFees = async (printAfter = false) => {
    if (admissionPayInFlight.current) return;   // ignore a second click while the first payment is being saved
    admissionPayInFlight.current = true;
    setProcessingAdmissionPay(true);
    try {
      const admPayload = {
        student_id: selectedStudentId,
        payment_method: admissionPayForm.method,
        transaction_id: admissionPayForm.transaction_id || undefined,
        remarks: admissionPayForm.remarks || 'Admission fee collection',
      };
      if (admissionPayForm.method === 'split') {
        const cash = parseFloat(admissionPayForm.split_cash) || 0;
        const online = parseFloat(admissionPayForm.split_online) || 0;
        if (cash <= 0 && online <= 0) { toast.error('Enter at least one split amount'); setProcessingAdmissionPay(false); return; }
        admPayload.split_payments = { cash, online };
      }
      const res = await api.post('/fees/admission-payment', admPayload);
      toast.success(res.data.message);
      setShowAdmissionPayDialog(false);
      invalidatePrefix('fees:');
      const nowIso = new Date().toISOString();
      setCollectChart(prev => {
        const idx = prev.findIndex(s => s.student_id === selectedStudentId);
        if (idx < 0) return prev;
        const updated = { ...prev[idx], last_payment_at: nowIso };
        return [updated, ...prev.filter((_, i) => i !== idx)];
      });
      setCollectPage(1);
      const lr = await api.get(`/fees/ledger/${selectedStudentId}`);
      setStudentLedger(lr.data);
      fetchAdminData();
      openReceiptPreview(res.data.payment?.payment_id || res.data.payment_id, res.data.receipt_number, undefined, printAfter === true);
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Admission payment failed');
    } finally { admissionPayInFlight.current = false; setProcessingAdmissionPay(false); }
  };

  // `ledgerId` scopes the receipt to a single fee row so the PDF shows exactly
  // that fee (not the other fees that shared the payment).
  // One receipt for several paid fees (admin / accountant): lists every ticked fee and the receipts they were paid on
  const openCombinedReceipt = async (studentIdArg, ledgerIds) => {
    try {
      const res = await api.get('/fees/receipt/combined/pdf', { params: { student_id: studentIdArg, ledger_ids: ledgerIds.join(',') }, responseType: 'blob' });
      const url = URL.createObjectURL(new Blob([res.data], { type: 'application/pdf' }));
      setReceiptPreview({ url, paymentId: null, receiptNumber: 'Combined — nothing is recorded or changed', ledgerId: null, blobRes: res, combined: true });
    } catch (err) {
      let msg = 'Could not create the combined receipt';
      try { const t = await err.response?.data?.text?.(); msg = JSON.parse(t)?.detail || msg; } catch { /* keep the generic message */ }
      toast.error(msg);
    }
  };

  const downloadReceipt = async (paymentId, ledgerId) => {
    try {
      const qs = ledgerId ? `?ledger_id=${encodeURIComponent(ledgerId)}` : '';
      const res = await api.get(`/fees/receipt/${paymentId}/pdf${qs}`, { responseType: 'blob' });
      // Reached only from an explicit "Download" click — the preview modal
      // (openReceiptPreview) is what opens on a receipt click. Saves as
      // FeesReceipt_StudentName.pdf, the name the backend sets.
      downloadBlobResponse(res, 'FeesReceipt.pdf');
    } catch {
      toast.error('Failed to load receipt');
    }
  };

  // Receipt for a ledger entry — always scoped to that entry so the PDF matches
  // the fee row the admin clicked. Uses the stamped payment_id when present,
  // otherwise looks up the payment that covers this entry.
  const previewEntryReceipt = async (entry, studentId) => {
    if (entry?.payment_id) return openReceiptPreview(entry.payment_id, entry.receipt_number, entry.ledger_id);
    try {
      const res = await api.get('/fees/payments', { params: { student_id: studentId } });
      const all = Array.isArray(res.data) ? res.data : [];
      const p = all.find(x => (x.installment_ids || []).includes(entry.ledger_id));
      if (p?.payment_id) return openReceiptPreview(p.payment_id, p.receipt_number, entry.ledger_id);
      toast.error('No receipt on record for this partial payment.');
    } catch {
      toast.error('Could not load receipt.');
    }
  };

  // Fetch the receipt PDF and surface it in an inline preview modal —
  // called right after Collect Fee / Admission Payment succeed.
  const openReceiptPreview = async (paymentId, receiptNumber, ledgerId, openTab = false) => {
    if (!paymentId) return;
    try {
      const res = await api.get(`/fees/receipt/${paymentId}/pdf`, { params: ledgerId ? { ledger_id: ledgerId } : {}, responseType: 'blob' });
      const url = URL.createObjectURL(new Blob([res.data], { type: 'application/pdf' }));
      setReceiptPreview({ url, paymentId, receiptNumber, ledgerId, blobRes: res });
      // Right after a payment: open the receipt in a new tab so it can be printed immediately.
      if (openTab && !openReceiptTab(url)) toast.info(RECEIPT_TAB_BLOCKED_MSG);
    } catch {
      toast.error('Receipt generated but preview failed — use the Download button in History.');
    }
  };
  const closeReceiptPreview = () => {
    if (receiptPreview?.url) URL.revokeObjectURL(receiptPreview.url);
    setReceiptPreview(null);
  };

  const selectedStudentIdRef = useRef(selectedStudentId);
  useEffect(() => { selectedStudentIdRef.current = selectedStudentId; }, [selectedStudentId]);

  const handleRazorpaySuccess = useCallback(async () => {
    const sid = selectedStudentIdRef.current;
    if (sid) {
      const lr = await api.get(`/fees/ledger/${sid}`).catch(() => null);
      if (lr) setStudentLedger(lr.data);
    }
    if (isAdmin) fetchAdminData();
    setPayLedgerIds([]);
  }, [isAdmin, fetchAdminData]);

  // Only enabled categories are offered; reload them each time the dialog opens so a category disabled in Fee Config
  // disappears straight away.
  useEffect(() => {
    if (!showConcessionDialog) return;
    setConcessionTried(false);
    setConcessionCategories(null);
    api.get('/fees/discount-categories')
      .then((res) => setConcessionCategories(Array.isArray(res.data) ? res.data : []))
      .catch(() => setConcessionCategories([]));
  }, [showConcessionDialog]);

  // the Collect Payment dialog offers an optional discount too: load the enabled categories when it opens
  useEffect(() => {
    if (!showPayDialog || !canGiveDiscount) return;
    api.get('/fees/discount-categories')
      .then((res) => setConcessionCategories(Array.isArray(res.data) ? res.data : []))
      .catch(() => setConcessionCategories([]));
  }, [showPayDialog, canGiveDiscount]);

  const [discountLedger, setDiscountLedger] = useState(null);
  const [confirmRemoveHead, setConfirmRemoveHead] = useState(null);
  useEffect(() => {
    const sid = concessionForm.student_id;
    if (!showConcessionDialog || !sid) { setDiscountLedger(null); return undefined; }
    let live = true;
    api.get(`/fees/ledger/${sid}`).then(r => { if (live) setDiscountLedger(r.data); }).catch(() => { if (live) setDiscountLedger(null); });
    return () => { live = false; };
  }, [showConcessionDialog, concessionForm.student_id]);

  // One row per fee head that still has something unpaid. A monthly head is discounted in EVERY unpaid month.
  const discountHeads = (() => {
    const L = discountLedger?.ledger;
    if (!L) return [];
    const sibPart = (e) => (/sibling/i.test(e.concession_reason || '') && e.concession_amount > 0 ? Number(e.concession_amount) : 0);
    const map = new Map();
    ['one_time', 'yearly', 'monthly'].flatMap(k => L[k] || [])
      .filter(e => e.status === 'pending' || e.status === 'overdue' || (e.status === 'waived' && e.concession_waived))
      .forEach(e => {
        const comp = e.fee_component || e.fee_type;
        const h = map.get(comp) || { comp, monthly: e.fee_type === 'monthly', label: '', count: 0, top: 0, current: 0 };
        h.label = h.label || (h.monthly ? String(e.description || comp).split(' — ')[0] : String(e.description || comp));
        h.count += 1;
        h.top = Math.max(h.top, Number(e.gross_amount || 0) - sibPart(e));
        h.current = Math.max(h.current, Number(e.concession_amount || 0) - sibPart(e));
        map.set(comp, h);
      });
    return [...map.values()];
  })();

  const removeHeadDiscount = async (comp) => {
    try {
      await api.delete(`/fees/concession/${concessionForm.student_id}`, { params: { fee_component: comp } });
      toast.success('Discount removed');
      setConfirmRemoveHead(null);
      const lr = await api.get(`/fees/ledger/${concessionForm.student_id}`).catch(() => null);
      if (lr) { setDiscountLedger(lr.data); if (concessionForm.student_id === selectedStudentIdRef.current) setStudentLedger(lr.data); }
      invalidatePrefix('fees:');
      fetchAdminData();
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Could not remove the discount');
    }
  };

  // Discount while collecting. The person collecting decides, fee by fee, what comes off: nothing is worked out for them.
  // Only the selected fees that are still unpaid (pending / overdue) can be discounted; a part-paid fee cannot.
  const payDisc = (() => {
    const L = studentLedger?.ledger || {};
    const all = [...(L.one_time || []), ...(L.yearly || []), ...(L.monthly || [])];
    const sibPart = (e) => (/sibling/i.test(e.concession_reason || '') && e.concession_amount > 0 ? Number(e.concession_amount) : 0);
    const dueOf = (e) => Math.max(0, Number(e.remaining_balance > 0 ? e.remaining_balance : (e.net_amount - (e.amount_paid || 0))));
    const selected = all.filter(e => payLedgerIds.includes(e.ledger_id));
    const map = new Map();
    selected.filter(e => e.status === 'pending' || e.status === 'overdue').forEach(e => {
      const comp = e.fee_component || e.fee_type;
      const h = map.get(comp) || { comp, monthly: e.fee_type === 'monthly', label: '', count: 0, top: 0, current: 0, due: 0 };
      h.label = h.label || (h.monthly ? String(e.description || comp).split(' — ')[0] : String(e.description || comp).replace(' (seeded due)', ''));
      h.count += 1;
      h.due += dueOf(e);
      h.top = Math.max(h.top, Number(e.gross_amount || 0) - sibPart(e));
      h.current = Math.max(h.current, Number(e.concession_amount || 0) - sibPart(e));
      map.set(comp, h);
    });
    const heads = [...map.values()];
    // 1) fees the person chose, with the amount they typed for each
    const manual = heads
      .map(h => {
        const typed = parseFloat(payForm.discount_heads?.[h.comp]);
        if (!(typed > 0)) return null;
        const unit = Math.round(Math.min(typed, h.top) * 100) / 100;
        return { h, typed, unit, off: Math.round((unit - h.current) * h.count * 100) / 100 };
      })
      .filter(Boolean);
    // 2) no fee chosen: one total (Rs or %) off everything selected, shared over those fees in proportion to what each still owes
    const base = heads.reduce((t, h) => t + h.due, 0);
    const v = Math.max(0, parseFloat(payForm.discount_total) || 0);
    const wanted = manual.length ? 0 : Math.round(Math.min(payForm.discount_mode === 'percent' ? base * Math.min(v, 100) / 100 : v, base) * 100) / 100;
    let left = wanted;
    const live = heads.filter(h => h.due > 0);
    const auto = wanted > 0 ? live.map((h, i) => {
      const share = i === live.length - 1 ? left : Math.min(left, Math.round(wanted * h.due / base * 100) / 100);
      left = Math.round((left - share) * 100) / 100;
      const unit = Math.round(Math.min(h.current + share / h.count, h.top) * 100) / 100;
      return { h, unit, off: Math.round((unit - h.current) * h.count * 100) / 100 };
    }).filter(x => x.off > 0) : [];
    const items = manual.length ? manual : auto;
    const off = Math.round(items.reduce((t, x) => t + x.off, 0) * 100) / 100;
    const totalDue = Math.round(selected.reduce((t, e) => t + dueOf(e), 0) * 100) / 100;
    return { heads, items, off, totalDue, base, source: manual.length ? 'fees' : 'total', totalTyped: v };
  })();
  const payCatMissing = payDisc.items.length > 0 && !payForm.discount_category;
  // what is left to collect once the discount being entered is taken off, and the amount this collection is for
  const payToCollect = Math.max(0, Math.round((payDisc.totalDue - payDisc.off) * 100) / 100);

  const reloadConcessionCategories = () => api.get('/fees/discount-categories')
    .then((res) => setConcessionCategories(Array.isArray(res.data) ? res.data : []))
    .catch(() => {});

  // Opens the discount form for the student whose fees are on screen (admin only; the server enforces it too).
  const openDiscountFor = (sid) => {
    setConcessionForm({ ...emptyConcessionForm, student_id: sid });
    setConcessionStudentSearch('');
    setConcessionTried(false);
    setDiscountLocked(true);
    setShowConcessionDialog(true);
  };

  const applyConcession = async () => {
    setConcessionTried(true);
    if (!concessionForm.student_id) { toast.error('Select a student'); return; }
    const discounts = Object.entries(concessionForm.heads || {})
      .map(([fee_component, v]) => ({ fee_component, amount: parseFloat(v) || 0 }))
      .filter(d => d.amount > 0);
    if (!discounts.length) { toast.error('Enter a discount amount against at least one fee'); return; }
    if (!concessionForm.category_id) { toast.error('Choose a discount category'); return; }
    if (!(concessionCategories || []).some((c) => c.category_id === concessionForm.category_id)) {
      toast.error('That discount category is no longer available. Choose another.');
      setConcessionForm((f) => ({ ...f, category_id: '' }));
      return;
    }
    setApplyingConcession(true);
    try {
      const res = await api.post('/fees/concession', {
        student_id: concessionForm.student_id,
        discounts,
        reason: concessionForm.reason || 'Scholarship/Concession',
        category_id: concessionForm.category_id,
      });
      toast.success(res.data.message);
      // Reload the open student's fees so the discount shows straight away
      const lr = await api.get(`/fees/ledger/${concessionForm.student_id}`).catch(() => null);
      if (lr && concessionForm.student_id === selectedStudentIdRef.current) setStudentLedger(lr.data);
      setShowConcessionDialog(false);
      setConcessionForm(emptyConcessionForm);
      setConcessionStudentSearch('');
      invalidatePrefix('fees:');
      fetchAdminData();
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Failed to apply concession');
    } finally { setApplyingConcession(false); }
  };

  const sendFeeReminders = async () => {
    setSendingReminders(true);
    try {
      const res = await api.post('/notifications/send-fee-reminders');
      toast.success(`Reminders sent to ${res.data.sent || 0} parent(s)`);
    } catch {
      toast.error('Failed to send reminders');
    } finally { setSendingReminders(false); }
  };

  const refreshOverdue = async () => {
    setRefreshingOverdue(true);
    try {
      const res = await api.post('/fees/refresh-overdue');
      toast.success(res.data.message);
      fetchAdminData();
    } catch {
      toast.error('Failed to refresh overdue');
    } finally { setRefreshingOverdue(false); }
  };

  // ── Student search helpers ────────────────────────────────────────────────

  const handleStudentSearch = (value) => {
    setStudentSearch(value);
    if (searchDebounceRef.current) clearTimeout(searchDebounceRef.current);
    if (!value.trim()) {
      setStudentSearchResults([]);
      setShowSearchDropdown(false);
      return;
    }
    searchDebounceRef.current = setTimeout(async () => {
      setSearchingStudents(true);
      try {
        const res = await api.get('/fees/search-students', { params: { q: value, ...(viewSession && { academic_year: viewSession }) } });
        setStudentSearchResults(res.data || []);
        setShowSearchDropdown(true);
      } catch {
        setStudentSearchResults([]);
      } finally {
        setSearchingStudents(false);
      }
    }, 400);
  };

  const selectSearchResult = (student) => {
    setSelectedStudentId(student.student_id);
    setStudentSearch(`${student.name} (${student.admission_number || student.roll_number || student.student_id})`);
    setShowSearchDropdown(false);
    setStudentSearchResults([]);
  };

  const clearStudentSearch = () => {
    setStudentSearch('');
    setStudentSearchResults([]);
    setShowSearchDropdown(false);
    setSelectedStudentId('');
    if (searchInputRef.current) searchInputRef.current.focus();
  };

  // ── POS payment helpers ───────────────────────────────────────────────────

  const stopPosPolling = () => {
    if (posPollingRef.current) {
      clearInterval(posPollingRef.current);
      posPollingRef.current = null;
    }
  };

  const initiatePosPayment = async () => {
    if (!payLedgerIds.length) { toast.error('Select at least one fee entry'); return; }
    if (!posForm.device_id.trim()) { toast.error('Enter POS device ID'); return; }

    // Ezetap's P2P adapter expects the deviceId as "<DSN>|ezetap_android".
    // Every push that ever succeeded (demo) used this suffixed form; sending the
    // bare DSN returns "DeviceId not found". The operator types just the DSN
    // (S/N printed on the terminal), so append the suffix automatically.
    // Idempotent if a fully-qualified value was already stored/entered.
    const normalizedDeviceId = posForm.device_id.trim().includes('|')
      ? posForm.device_id.trim()
      : `${posForm.device_id.trim()}|ezetap_android`;

    // Calculate total due for selected ledger entries
    const allEntries = [
      ...(studentLedger?.ledger?.one_time || []),
      ...(studentLedger?.ledger?.yearly || []),
      ...(studentLedger?.ledger?.monthly || []),
    ];
    const selected = allEntries.filter(e => payLedgerIds.includes(e.ledger_id));
    const fullRupees = selected.reduce((s, e) => s + (Number(e.remaining_balance || e.net_amount) || 0), 0);

    // Honour the "Amount to collect" field: when the admin types a partial
    // amount (only allowed for a single selected entry, same rule as cash),
    // charge THAT on the machine — not the full balance. Blank = pay in full.
    let chargeRupees = fullRupees;
    const partial = parseFloat(payForm.partial_amount);
    if (payForm.partial_amount && partial > 0) {
      if (payLedgerIds.length !== 1) {
        toast.error('Partial payment supports exactly one selected entry.');
        return;
      }
      if (partial > fullRupees + 0.01) {
        toast.error(`Amount exceeds the balance due (Rs.${fullRupees.toLocaleString('en-IN')}).`);
        return;
      }
      chargeRupees = partial;
    }
    const totalPaise = Math.round(chargeRupees * 100);
    if (totalPaise < 100) { toast.error('Amount must be at least Rs.1.'); return; }

    // Remember the bare DSN (without the |ezetap_android suffix) for next time.
    localStorage.setItem('pos_device_id', posForm.device_id.trim().split('|')[0]);

    setPosStatus('polling');
    setPosMessage('Sending payment request to POS terminal...');
    setPosReceipt(null);
    setPosPaymentId(null);

    try {
      const res = await api.post('/payments/pos/initiate', {
        student_id: selectedStudentId,
        ledger_ids: payLedgerIds,
        amount_paise: totalPaise,
        device_id: normalizedDeviceId,
        mode: posForm.mode,
      });
      const orderId = res.data.pos_order_id;
      setPosOrderId(orderId);
      setPosMessage('Waiting for payment on POS terminal...');

      // Poll every 3 seconds, timeout after 90 seconds
      let elapsed = 0;
      posPollingRef.current = setInterval(async () => {
        elapsed += 3;
        if (elapsed >= 90) {
          stopPosPolling();
          setPosStatus('failed');
          setPosMessage('Payment timed out. Please retry or cancel.');
          return;
        }
        try {
          const statusRes = await api.post('/payments/pos/status', { pos_order_id: orderId });
          const s = statusRes.data.status;
          if (s === 'SUCCESS') {
            stopPosPolling();
            setPosStatus('success');
            setPosReceipt(statusRes.data.receipt_number);
            setPosPaymentId(statusRes.data.fee_payment_id);
            setPosMessage(`Payment successful! Receipt: ${statusRes.data.receipt_number}`);
            toast.success(`POS payment successful — ${statusRes.data.receipt_number}`);
            // Refresh ledger
            const lr = await api.get(`/fees/ledger/${selectedStudentId}`).catch(() => null);
            if (lr) setStudentLedger(lr.data);
            if (isAdmin) fetchAdminData();
            setPayLedgerIds([]);
          } else if (s === 'FAILED' || s === 'CANCELLED') {
            stopPosPolling();
            setPosStatus('failed');
            setPosMessage(statusRes.data.message || 'Payment failed on POS device.');
          }
        } catch { /* ignore transient network errors during polling */ }
      }, 3000);
    } catch (e) {
      setPosStatus('failed');
      setPosMessage(e.response?.data?.detail || 'Failed to send payment to POS device.');
      stopPosPolling();
    }
  };

  const cancelPosPayment = async () => {
    stopPosPolling();
    if (posOrderId) {
      try {
        await api.post('/payments/pos/cancel', { pos_order_id: posOrderId, reason: 'Cancelled by operator' });
      } catch { /* best-effort */ }
    }
    setPosStatus('cancelled');
    setPosMessage('POS payment cancelled.');
  };

  const openPosDialog = () => {
    // Default to the Axis-mapped production DSN 1494931339 (matches the physical
    // A910 S/N printed on the terminal). Migrate the retired 1494493509 default to
    // it, and strip any stored |ezetap_android suffix so the field shows just the number.
    const PROD_DSN = '1494931339';
    let savedDevice = (localStorage.getItem('pos_device_id') || PROD_DSN).split('|')[0];
    if (savedDevice === '1494493509') savedDevice = PROD_DSN;
    setPosForm(f => ({ ...f, device_id: savedDevice }));
    setPosOrderId(null);
    setPosStatus('idle');
    setPosReceipt(null);
    setPosMessage('');
    setShowPosDialog(true);
  };

  // ── Loading state ─────────────────────────────────────────────────────────

  // Only show spinner on first load with no cached data
  if (loading && students.length === 0 && myChildren.length === 0 && collectChart.length === 0 && dueChart.length === 0) return (
    <div className="flex items-center justify-center h-64">
      <div className="animate-spin rounded-full h-8 w-8 border-2 border-slate-900 border-t-transparent" />
    </div>
  );

  const filteredDue = dueChart.filter(d =>
    d.name?.toLowerCase().includes(dueSearch.toLowerCase()) ||
    d.admission_number?.toLowerCase().includes(dueSearch.toLowerCase())
  );

  const displayStudents = isParent ? myChildren : (isStudent ? myChildren : students);

  return (
    <div data-testid="fees-page">
      <TopProgressBar active={refreshing} />
      {/* ── Header ── */}
      <div className="page-header flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 mb-8">
        <div className="page-header-inner">
          <div className="page-header-accent" />
          <div>
            <h1 className="text-2xl font-bold text-slate-900 tracking-tight">Fees Management</h1>
            <p className="text-xs text-muted-foreground mt-0.5">
              {isParent || isStudent
                ? 'View and pay fees — due dates, receipts, and history'
                : 'Component-based fee structure · Ledger · Due chart'}
            </p>
          </div>
        </div>
        {isAdmin && (
          <div className="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={refreshOverdue}
              disabled={refreshingOverdue}
              className="text-xs"
            >
              {refreshingOverdue ? <Loader2 className="h-3 w-3 mr-1.5 animate-spin" /> : <RefreshCw className="h-3 w-3 mr-1.5" />}
              Refresh Overdue
            </Button>
            <Button
              size="sm"
              onClick={sendFeeReminders}
              disabled={sendingReminders}
              className="bg-slate-900 text-white hover:bg-slate-800 text-xs"
            >
              {sendingReminders ? <Loader2 className="h-3 w-3 mr-1.5 animate-spin" /> : <Mail className="h-3 w-3 mr-1.5" />}
              Send Reminders
            </Button>
          </div>
        )}
      </div>

      <Tabs value={activeTab} onValueChange={setActiveTab}>
        <TabsList className="mb-6 rounded-xl h-10 bg-slate-100">
          {isAdmin && (
            <>
              <TabsTrigger value="collect" className="rounded-xl text-xs uppercase tracking-wider font-semibold">
                Collect
              </TabsTrigger>
              <TabsTrigger value="reports" className="rounded-xl text-xs uppercase tracking-wider font-semibold">
                Reports
              </TabsTrigger>
              <TabsTrigger value="config" className="rounded-xl text-xs uppercase tracking-wider font-semibold">
                Fee Config
              </TabsTrigger>
            </>
          )}
          {(isParent || isStudent) && (
            <TabsTrigger value="my-fees" className="rounded-xl text-xs uppercase tracking-wider font-semibold">
              My Fees
            </TabsTrigger>
          )}
        </TabsList>


        {/* ════════════ FEE CONFIG TAB ════════════ */}
        <TabsContent value="config">
          <div className="flex flex-col gap-4">
            {/* Controls */}
            <div className="flex flex-wrap gap-3 items-center justify-end">
              <div className="flex gap-2">
                {user?.role === 'admin' && (
                  <Button variant="outline" size="sm" className="text-xs" onClick={() => setShowCategoriesDialog(true)} data-testid="discount-categories-btn">
                    Discount Categories
                  </Button>
                )}
                <Button
                  variant="outline" size="sm"
                  className="text-xs"
                  onClick={() => setShowIncreaseDialog(true)}
                >
                  <TrendingUp className="h-3 w-3 mr-1.5" />
                  Apply Annual Increase
                </Button>
                <Button
                  size="sm"
                  className="bg-slate-900 hover:bg-slate-800 text-white text-xs"
                  onClick={() => openConfigDialog()}
                >
                  <Plus className="h-3 w-3 mr-1.5" />
                  Add Fee Config
                </Button>
              </div>
            </div>

            {/* Config table */}
            <div className="bg-white border border-slate-200 rounded-2xl overflow-hidden">
              {feeConfigs.length === 0 ? (
                <div className="p-12 text-center text-slate-500">
                  <Settings className="h-10 w-10 mx-auto mb-3 opacity-30" />
                  <p className="text-sm font-medium">No fee configurations for {selectedYear}</p>
                  <p className="text-xs mt-1">Click "Add Fee Config" to set up fees for each class.</p>
                </div>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow className="bg-slate-50">
                      {['Class', 'Stream', 'Registration', 'Admission', 'Caution', 'Annual', 'Activity', 'Exam', 'Lab', 'Monthly Fee (Tuition + E-Learning)', 'Late Fee', 'Actions'].map(h => (
                        <TableHead key={h} className="text-[10px] uppercase tracking-wider font-bold text-slate-500 whitespace-nowrap">{h}</TableHead>
                      ))}
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {feeConfigs.map(cfg => (
                      <TableRow key={cfg.config_id} className="hover:bg-slate-50">
                        <TableCell className="font-semibold text-slate-900">{cfg.class_name}</TableCell>
                        <TableCell>
                          {cfg.stream ? (
                            <span className="text-xs capitalize px-2 py-0.5 bg-indigo-50 text-indigo-700 rounded">{cfg.stream}</span>
                          ) : <span className="text-slate-500">—</span>}
                        </TableCell>
                        {['registration_fee', 'admission_fee', 'caution_deposit', 'annual_charge', 'activity_fee', 'exam_fee', 'lab_fee', 'monthly_tuition'].map(k => {
                          const v = k === 'monthly_tuition' ? (Number(cfg.monthly_tuition) || 0) + (Number(cfg.e_learning_fee) || 0) : cfg[k];
                          return (
                            <TableCell key={k} className="text-sm">
                              {v > 0 ? fmt(v) : <span className="text-[#CCC]">—</span>}
                            </TableCell>
                          );
                        })}
                        <TableCell className="text-sm">
                          {cfg.late_fee_enabled && cfg.late_fee > 0 ? (
                            <span className="text-red-600">{fmt(cfg.late_fee)}/day</span>
                          ) : <span className="text-[#CCC]">Off</span>}
                        </TableCell>
                        <TableCell>
                          <div className="flex items-center gap-1">
                            <Button
                              variant="ghost" size="sm"
                              className="text-xs h-7 px-2"
                              onClick={() => openConfigDialog(cfg)}
                            >
                              <Edit2 className="h-3 w-3 mr-1" /> Edit
                            </Button>
                            <Button
                              variant="ghost" size="sm"
                              className="text-xs h-7 px-2 text-red-600 hover:text-red-700 hover:bg-red-50"
                              onClick={() => deleteConfig(cfg)}
                            >
                              <Trash2 className="h-3 w-3 mr-1" /> Remove
                            </Button>
                          </div>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </div>

          </div>
        </TabsContent>

        {/* ════════════ COLLECT TAB ════════════ */}
        <TabsContent value="collect">
          <div className="space-y-4">
            {/* Student search bar + filters (inline) */}
            <div className="flex flex-wrap gap-4 items-end">
              <div className="flex-1 min-w-[260px] max-w-md relative">
                <Label className="text-xs font-bold uppercase tracking-wider text-slate-900">Search Student</Label>
                <div className="relative mt-1">
                  <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-400 pointer-events-none" strokeWidth={1.5} />
                  <input
                    ref={searchInputRef}
                    type="text"
                    className="w-full pl-9 pr-9 py-2 text-sm border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-slate-900 focus:border-transparent"
                    placeholder="Search by name, roll number, or admission number…"
                    value={studentSearch}
                    onChange={e => handleStudentSearch(e.target.value)}
                    onFocus={() => studentSearchResults.length > 0 && setShowSearchDropdown(true)}
                    onKeyDown={e => {
                      if (e.key === 'Escape') setShowSearchDropdown(false);
                    }}
                    autoComplete="off"
                  />
                  {(searchingStudents) && (
                    <Loader2 className="absolute right-3 top-2.5 h-4 w-4 animate-spin text-slate-400" />
                  )}
                  {(!searchingStudents && studentSearch) && (
                    <button
                      className="absolute right-3 top-2.5 text-slate-400 hover:text-slate-700"
                      onClick={clearStudentSearch}
                      tabIndex={-1}
                    >
                      <X className="h-4 w-4" />
                    </button>
                  )}
                </div>
                {/* Results dropdown */}
                {showSearchDropdown && (
                  <div className="absolute z-50 w-full mt-1 bg-white border border-slate-200 rounded-xl shadow-lg overflow-hidden">
                    {studentSearchResults.length === 0 ? (
                      <div className="px-4 py-3 text-sm text-slate-500">No students found</div>
                    ) : studentSearchResults.map(s => (
                      <button
                        key={s.student_id}
                        className="w-full text-left px-4 py-2.5 hover:bg-slate-50 border-b border-slate-100 last:border-0 focus:bg-slate-50 focus:outline-none"
                        onClick={() => selectSearchResult(s)}
                      >
                        <div className="flex items-center justify-between">
                          <div>
                            <span className="font-semibold text-sm text-slate-900">{s.name}</span>
                            <span className="ml-2 text-xs text-slate-500">{s.class_name}-{s.section}{s.stream ? ` (${s.stream})` : ''}</span>
                          </div>
                          <div className="text-right text-xs text-slate-500">
                            <div>Adm: {s.admission_number || '—'}</div>
                            <div>Roll: {s.roll_number || '—'}</div>
                          </div>
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <div>
                <Label className="text-[10px] font-bold uppercase tracking-wider text-slate-500">Class</Label>
                <Select value={collectClassFilter} onValueChange={v => { setCollectClassFilter(v); setCollectSectionFilter('all'); setCollectPage(1); }}>
                  <SelectTrigger className="h-10 w-[160px] text-sm mt-1"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">All Classes</SelectItem>
                    {classes.map(c => <SelectItem key={c.name || c} value={c.name || c}>Class {c.name || c}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label className="text-[10px] font-bold uppercase tracking-wider text-slate-500">Section</Label>
                <Select value={collectSectionFilter} onValueChange={v => { setCollectSectionFilter(v); setCollectPage(1); }}>
                  <SelectTrigger className="h-10 w-[140px] text-sm mt-1"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">All Sections</SelectItem>
                    {(() => {
                      if (collectClassFilter === 'all') {
                        const set = new Set();
                        classes.forEach(c => (c.sections || []).forEach(s => set.add(s.section_name || s)));
                        return Array.from(set).filter(Boolean).sort().map(sec => <SelectItem key={sec} value={sec}>{sec}</SelectItem>);
                      }
                      if (['11th', '12th'].includes(collectClassFilter)) {
                        return ['Science', 'Humanities'].map(sec => <SelectItem key={sec} value={sec}>{sec}</SelectItem>);
                      }
                      const cls = classes.find(c => c.name === collectClassFilter);
                      return (cls?.sections || []).map(s => s.section_name || s).filter(Boolean).map(sec => <SelectItem key={sec} value={sec}>{sec}</SelectItem>);
                    })()}
                  </SelectContent>
                </Select>
              </div>
            </div>

            {/* Default list — students with pending/overdue fees */}
            {!selectedStudentId && !loadingLedger && (() => {
              const sectionsForFilter = (() => {
                if (collectClassFilter === 'all') {
                  // Union of section_names across all classes
                  const set = new Set();
                  classes.forEach(c => (c.sections || []).forEach(s => set.add(s.section_name || s)));
                  return Array.from(set).filter(Boolean).sort();
                }
                if (['11th', '12th'].includes(collectClassFilter)) return ['Science', 'Humanities'];
                const cls = classes.find(c => c.name === collectClassFilter);
                return (cls?.sections || []).map(s => s.section_name || s).filter(Boolean);
              })();
              const filteredCollect = collectChart
                .filter(s => {
                  if (collectClassFilter !== 'all' && s.class_name !== collectClassFilter) return false;
                  if (collectSectionFilter !== 'all' && s.section !== collectSectionFilter) return false;
                  return true;
                })
                .sort((a, b) => {
                  const ta = a.last_payment_at || '';
                  const tb = b.last_payment_at || '';
                  if (tb !== ta) return tb > ta ? 1 : -1;
                  return (b.total_due || 0) - (a.total_due || 0);
                });
              return (
              <div className="space-y-2">
                <p className="text-xs font-bold uppercase tracking-wider text-slate-500">
                  Students ({filteredCollect.length}{filteredCollect.length !== collectChart.length ? ` of ${collectChart.length}` : ''})
                </p>
                {filteredCollect.length === 0 ? (
                  <div className="flex items-center gap-2 text-sm text-emerald-600 bg-emerald-50 border border-emerald-200 rounded-xl px-4 py-3">
                    <CheckCircle2 className="h-4 w-4 shrink-0" /> {collectChart.length === 0 ? 'No active students found.' : 'No students match the selected filters.'}
                  </div>
                ) : (
                  <div className="border border-slate-200 rounded-xl overflow-hidden">
                    <div className="grid grid-cols-7 gap-4 px-4 py-2 bg-slate-50 border-b border-slate-200 text-[11px] font-bold uppercase tracking-wider text-slate-500">
                      <span>Admission No.</span><span>Student</span><span>Class</span><span>Section</span><span>Academic Year</span><span>Paid</span><span>Pending</span>
                    </div>
                    {filteredCollect.slice((collectPage - 1) * COLLECT_PAGE_SIZE, collectPage * COLLECT_PAGE_SIZE).map(s => (
                      <button
                        key={s.student_id}
                        onClick={() => selectSearchResult({ student_id: s.student_id, name: s.name, admission_number: s.admission_number, class_name: s.class_name, section: s.section, stream: s.stream })}
                        className="w-full text-left grid grid-cols-7 gap-4 px-4 py-3 hover:bg-orange-50 border-b border-slate-100 last:border-0 items-center transition-colors"
                      >
                        <p className="text-sm text-slate-600 font-mono">{s.admission_number || '—'}</p>
                        <p className="text-sm font-semibold text-slate-900 truncate">{s.name}</p>
                        <p className="text-sm text-slate-600">{s.class_name || '—'}{s.stream ? ` (${s.stream})` : ''}</p>
                        <p className="text-sm text-slate-600">{s.section || '—'}</p>
                        <p className="text-sm text-slate-600">{s.academic_year || viewSession || '—'}</p>
                        <p className="text-sm font-semibold text-green-600">{(s.total_paid > 0) ? `Rs.${Number(s.total_paid).toLocaleString('en-IN')}` : '—'}</p>
                        <div>
                          <p className="text-sm font-bold text-red-600">Rs.{Number(s.total_due || 0).toLocaleString('en-IN')}</p>
                          {s.entries_overdue > 0 && <p className="text-[10px] text-red-400">{s.entries_overdue} overdue</p>}
                        </div>
                      </button>
                    ))}
                    {filteredCollect.length > COLLECT_PAGE_SIZE && (
                      <div className="flex items-center justify-between gap-3 px-4 py-2 bg-slate-50 border-t border-slate-200">
                        <span className="text-xs text-slate-500">
                          Showing {(collectPage - 1) * COLLECT_PAGE_SIZE + 1}–{Math.min(collectPage * COLLECT_PAGE_SIZE, filteredCollect.length)} of {filteredCollect.length}
                        </span>
                        <div className="flex items-center gap-1">
                          <Button variant="outline" size="sm" className="h-8 px-3"
                            disabled={collectPage <= 1}
                            onClick={() => setCollectPage(p => Math.max(1, p - 1))}>Prev</Button>
                          <span className="text-xs px-2">Page {collectPage} of {Math.ceil(filteredCollect.length / COLLECT_PAGE_SIZE)}</span>
                          <Button variant="outline" size="sm" className="h-8 px-3"
                            disabled={collectPage >= Math.ceil(filteredCollect.length / COLLECT_PAGE_SIZE)}
                            onClick={() => setCollectPage(p => Math.min(Math.ceil(filteredCollect.length / COLLECT_PAGE_SIZE), p + 1))}>Next</Button>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
              );
            })()}

            {loadingLedger && (
              <div className="flex justify-center py-10">
                <Loader2 className="h-6 w-6 animate-spin text-slate-900" />
              </div>
            )}

            {!loadingLedger && selectedStudentId && studentLedger && (
              <>
                <button
                  onClick={clearStudentSearch}
                  className="flex items-center gap-1.5 text-xs text-slate-500 hover:text-slate-800 transition mb-1"
                >
                  ← Back to all students
                </button>
                <LedgerView
                  ledger={studentLedger}
                  isAdmin={isAdmin}
                  studentId={selectedStudentId}
                  payLedgerIds={payLedgerIds}
                  setPayLedgerIds={setPayLedgerIds}
                  onPaySelected={() => { setPayForm(freshPayForm()); setShowPayDialog(true); }}
                  onPayAdmission={() => setShowAdmissionPayDialog(true)}
                  onApplyDiscount={openDiscountFor}
                  onDownloadReceipt={openReceiptPreview}
                  onDownloadEntryReceipt={previewEntryReceipt}
                  onCombinedReceipt={openCombinedReceipt}
                  onRazorpaySuccess={handleRazorpaySuccess}
                />
              </>
            )}
          </div>
        </TabsContent>

        {/* ════════════ DUE CHART TAB ════════════ */}
        <TabsContent value="due">
          <div className="space-y-4">
            <div className="flex flex-wrap gap-3 items-center">
              <div className="relative flex-1 min-w-[200px] max-w-sm">
                <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-500" strokeWidth={1.5} />
                <Input
                  placeholder="Search by name or admission no."
                  className="pl-9 h-9 text-sm"
                  value={dueSearch}
                  onChange={e => setDueSearch(e.target.value)}
                />
              </div>
              <Select value={dueSession} onValueChange={setDueSession}>
                <SelectTrigger className="h-9 w-[160px] text-sm" data-testid="due-session-filter">
                  <SelectValue placeholder="All Sessions" />
                </SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                  <SelectItem value="all">All Sessions</SelectItem>
                  {dueSessions.map(y => (
                    <SelectItem key={y} value={y}>{y}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Select value={dueClass} onValueChange={v => { setDueClass(v); setDueSection('all'); }}>
                <SelectTrigger className="h-9 w-[140px] text-sm" data-testid="due-class-filter">
                  <SelectValue placeholder="All Classes" />
                </SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                  <SelectItem value="all">All Classes</SelectItem>
                  {classes.map(c => (
                    <SelectItem key={c.name || c} value={c.name || c}>Class {c.name || c}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Select value={dueSection} onValueChange={setDueSection} disabled={dueClass === 'all'}>
                <SelectTrigger className="h-9 w-[140px] text-sm" data-testid="due-section-filter">
                  <SelectValue placeholder="All Sections" />
                </SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                  <SelectItem value="all">All Sections</SelectItem>
                  {(['11th', '12th'].includes(dueClass)
                    ? [{ section_name: 'Science' }, { section_name: 'Humanities' }]
                    : (classes.find(c => (c.name || c) === dueClass)?.sections || [])
                  ).map(s => (
                    <SelectItem key={s.section_name} value={s.section_name}>
                      {['11th', '12th'].includes(dueClass) ? s.section_name : `Section ${s.section_name}`}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Select value={dueMonth} onValueChange={setDueMonth}>
                <SelectTrigger className="h-9 w-[150px] text-sm" data-testid="due-month-filter">
                  <SelectValue placeholder="All Months" />
                </SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                  <SelectItem value="all">All Durations</SelectItem>
                  {[1,2,3,4,5,6,7,8,9,10,11,12].map(m => (
                    <SelectItem key={m} value={String(m)}>
                      {new Date(2000, m - 1, 1).toLocaleString('en-IN', { month: 'long' })}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {(() => {
                // Fee-type options: the fee components the school configures
                // (no per-month options). Tuition is a single "Tuition Fee"
                // entry matching any month.
                const KEY_TO_COMPONENT = {
                  registration_fee: 'registration',
                  admission_fee: 'admission',
                  caution_deposit: 'caution_deposit',
                  annual_charge: 'annual_charge',
                  activity_fee: 'activity_fee',
                  exam_fee: 'exam_fee',
                  lab_fee: 'lab_fee',
                  ai_robotics_fee: 'ai_robotics_fee',
                  monthly_tuition: 'tuition',
                  e_learning_fee: 'e_learning',
                  upgradation_fee: 'upgradation',
                };
                const COMPONENT_LABELS = { monthly_tuition: 'Tuition + E-Learning Fee' };
                const feeOpts = FEE_COMPONENTS
                  .filter(c => KEY_TO_COMPONENT[c.key])
                  .map(c => ({
                    id: KEY_TO_COMPONENT[c.key],
                    label: COMPONENT_LABELS[c.key] || c.label,
                  }));
                const toggle = (id) =>
                  setDueFeeSelections(prev =>
                    prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]
                  );
                const selectedCount = dueFeeSelections.length;
                const triggerLabel = selectedCount === 0
                  ? 'All Fee Types'
                  : selectedCount === 1
                    ? feeOpts.find(o => o.id === dueFeeSelections[0])?.label || '1 selected'
                    : `${selectedCount} types selected`;
                return (
                  <Popover>
                    <PopoverTrigger asChild>
                      <Button variant="outline" className="h-9 w-[220px] text-sm justify-between font-normal" data-testid="due-fee-type-filter">
                        <span className="truncate text-left">{triggerLabel}</span>
                        <ChevronDown className="h-4 w-4 text-slate-400 shrink-0 ml-2" />
                      </Button>
                    </PopoverTrigger>
                    <PopoverContent className="w-[260px] p-0" align="start">
                      <div className="flex items-center justify-between px-3 py-2 border-b">
                        <span className="text-xs font-semibold text-slate-700">Fee Types</span>
                        {selectedCount > 0 && (
                          <button
                            type="button"
                            className="text-[11px] text-slate-500 hover:text-slate-900"
                            onClick={() => setDueFeeSelections([])}
                          >
                            Clear all
                          </button>
                        )}
                      </div>
                      <div className="max-h-72 overflow-y-auto py-1">
                        {feeOpts.length === 0 && (
                          <p className="px-3 py-2 text-xs text-slate-400">No pending fee types in the system.</p>
                        )}
                        {feeOpts.map(opt => {
                          const checked = dueFeeSelections.includes(opt.id);
                          return (
                            <label
                              key={opt.id}
                              className="flex items-center gap-2 px-3 py-1.5 text-sm hover:bg-slate-50 cursor-pointer"
                            >
                              <Checkbox checked={checked} onCheckedChange={() => toggle(opt.id)} />
                              <span className="truncate">{opt.label}</span>
                            </label>
                          );
                        })}
                      </div>
                    </PopoverContent>
                  </Popover>
                );
              })()}
              <div className="text-sm text-slate-500">
                {filteredDue.length} students with dues
              </div>
            </div>

            <div className="bg-white border border-slate-200 rounded-2xl overflow-hidden">
              <Table>
                <TableHeader>
                  <TableRow className="bg-slate-50">
                    {['Admission No.', 'Name', 'Class', 'Academic Year', 'Paid', 'Total Due', 'Entries Pending', 'Overdue', 'Oldest Due', 'Status', 'Action'].map(h => (
                      <TableHead key={h} className="text-[10px] uppercase tracking-wider font-bold text-slate-500">{h}</TableHead>
                    ))}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {filteredDue.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={11} className="text-center py-12 text-slate-500">
                        <CheckCircle2 className="h-8 w-8 mx-auto mb-2 text-green-500" />
                        No pending dues found
                      </TableCell>
                    </TableRow>
                  ) : filteredDue.map(d => (
                    <TableRow key={d.student_id} className="hover:bg-slate-50">
                      <TableCell className="text-xs font-mono">{d.admission_number || '—'}</TableCell>
                      <TableCell className="font-medium">{d.name}</TableCell>
                      <TableCell className="text-sm">{d.class_name}-{d.section} {d.stream ? `(${d.stream})` : ''}</TableCell>
                      <TableCell className="text-xs text-slate-600">{d.academic_year || viewSession || '—'}</TableCell>
                      <TableCell className="font-semibold text-green-600">{d.total_paid ? fmt(d.total_paid) : '—'}</TableCell>
                      <TableCell className="font-bold text-red-600">{fmt(d.total_due)}</TableCell>
                      <TableCell>{d.entries_pending}</TableCell>
                      <TableCell>
                        {d.entries_overdue > 0 ? (
                          <span className="text-red-600 font-semibold">{d.entries_overdue}</span>
                        ) : '0'}
                      </TableCell>
                      <TableCell className="text-xs text-slate-500">{d.oldest_due || '—'}</TableCell>
                      <TableCell><StatusBadge status={d.fee_status} /></TableCell>
                      <TableCell>
                        <div className="flex gap-1">
                          <Button
                            variant="ghost" size="sm" className="text-xs h-7 px-2"
                            onClick={() => {
                              setSelectedStudentId(d.student_id);
                              setStudentSearch('');
                              setActiveTab('collect');
                            }}
                          >
                            View
                          </Button>
                          <Button
                            size="sm" className="text-xs h-7 px-2 bg-slate-900 hover:bg-slate-800 text-white"
                            onClick={() => {
                              setSelectedStudentId(d.student_id);
                              setStudentSearch('');
                              setActiveTab('collect');
                            }}
                          >
                            <CreditCard className="h-3 w-3 mr-1" />
                            Collect
                          </Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </div>
        </TabsContent>

        {/* ════════════ REPORTS (Collection / Due) ════════════ */}
        {isAdmin && (
          <TabsContent value="reports">
            <FeesReports groups={['fee']} />
          </TabsContent>
        )}

        {/* ════════════ MY FEES / STUDENT VIEW ════════════ */}
        <TabsContent value="my-fees">
          <div className="space-y-4">
            {(isParent || isStudent) && myChildren.length === 0 && (
              <div className="flex flex-col items-center justify-center py-16 text-center gap-3">
                <div className="h-14 w-14 rounded-2xl bg-slate-100 flex items-center justify-center">
                  <CreditCard className="h-7 w-7 text-slate-400" strokeWidth={1.5} />
                </div>
                <p className="text-sm font-bold text-slate-700">
                  {isParent ? 'No children linked to your account' : 'No student record linked to your account'}
                </p>
                <p className="text-xs text-slate-400 max-w-xs">
                  Please contact the school administrator to link {isParent ? "your child's record" : 'your student record'} to this account.
                </p>
              </div>
            )}
            {(isParent || isStudent) && myChildren.length > 1 && (
              <div className="max-w-sm">
                <Label className="text-xs font-bold uppercase tracking-wider">Select Child</Label>
                <Select value={selectedStudentId} onValueChange={setSelectedStudentId}>
                  <SelectTrigger className="mt-1">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {myChildren.map(c => (
                      <SelectItem key={c.student_id} value={c.student_id}>
                        {c.first_name} {c.last_name} — {c.class_name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
            {/* Admin / Accountant: search bar (same as Collect tab) */}
            {isAdmin && (
              <div className="max-w-md relative">
                <Label className="text-xs font-bold uppercase tracking-wider">Search Student</Label>
                <div className="relative mt-1">
                  <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-400 pointer-events-none" strokeWidth={1.5} />
                  <input
                    type="text"
                    className="w-full pl-9 pr-9 py-2 text-sm border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-slate-900 focus:border-transparent"
                    placeholder="Search by name, roll number, or admission number…"
                    value={studentSearch}
                    onChange={e => handleStudentSearch(e.target.value)}
                    onFocus={() => studentSearchResults.length > 0 && setShowSearchDropdown(true)}
                    onKeyDown={e => { if (e.key === 'Escape') setShowSearchDropdown(false); }}
                    autoComplete="off"
                  />
                  {searchingStudents && <Loader2 className="absolute right-3 top-2.5 h-4 w-4 animate-spin text-slate-400" />}
                  {(!searchingStudents && studentSearch) && (
                    <button className="absolute right-3 top-2.5 text-slate-400 hover:text-slate-700" onClick={clearStudentSearch} tabIndex={-1}>
                      <X className="h-4 w-4" />
                    </button>
                  )}
                </div>
                {showSearchDropdown && (
                  <div className="absolute z-50 w-full mt-1 bg-white border border-slate-200 rounded-xl shadow-lg overflow-hidden">
                    {studentSearchResults.length === 0
                      ? <div className="px-4 py-3 text-sm text-slate-500">No students found</div>
                      : studentSearchResults.map(s => (
                        <button key={s.student_id} className="w-full text-left px-4 py-2.5 hover:bg-slate-50 border-b border-slate-100 last:border-0 focus:bg-slate-50 focus:outline-none" onClick={() => selectSearchResult(s)}>
                          <div className="flex items-center justify-between">
                            <div>
                              <span className="font-semibold text-sm text-slate-900">{s.name}</span>
                              <span className="ml-2 text-xs text-slate-500">{s.class_name}-{s.section}{s.stream ? ` (${s.stream})` : ''}</span>
                            </div>
                            <div className="text-right text-xs text-slate-500">
                              <div>Adm: {s.admission_number || '—'}</div>
                              <div>Roll: {s.roll_number || '—'}</div>
                            </div>
                          </div>
                        </button>
                      ))
                    }
                  </div>
                )}
              </div>
            )}

            {/* Admin: show pending students list by default */}
            {isAdmin && !selectedStudentId && !loadingLedger && (
              <div className="space-y-2">
                <p className="text-xs font-bold uppercase tracking-wider text-slate-500">
                  Students with Pending Fees ({dueChart.length})
                </p>
                {dueChart.length === 0 ? (
                  <div className="flex items-center gap-2 text-sm text-emerald-600 bg-emerald-50 border border-emerald-200 rounded-xl px-4 py-3">
                    <CheckCircle2 className="h-4 w-4 shrink-0" /> All fees collected — no pending dues.
                  </div>
                ) : (
                  <div className="border border-slate-200 rounded-xl overflow-hidden">
                    <div className="grid grid-cols-4 gap-4 px-4 py-2 bg-slate-50 border-b border-slate-200 text-[11px] font-bold uppercase tracking-wider text-slate-500">
                      <span>Student</span><span>Admission No.</span><span>Class</span><span className="text-right">Pending</span>
                    </div>
                    {dueChart.slice(0, 50).map(s => (
                      <button
                        key={s.student_id}
                        onClick={() => selectSearchResult({ student_id: s.student_id, name: s.name, admission_number: s.admission_number, class_name: s.class_name, section: s.section, stream: s.stream })}
                        className="w-full text-left grid grid-cols-4 gap-4 px-4 py-3 hover:bg-orange-50 border-b border-slate-100 last:border-0 items-center transition-colors"
                      >
                        <p className="text-sm font-semibold text-slate-900 truncate">{s.name}</p>
                        <p className="text-sm text-slate-600 font-mono">{s.admission_number || '—'}</p>
                        <p className="text-sm text-slate-600">{s.class_name}-{s.section}{s.stream ? ` (${s.stream})` : ''}</p>
                        <div className="text-right">
                          <p className="text-sm font-bold text-red-600">Rs.{Number(s.total_due || 0).toLocaleString('en-IN')}</p>
                          {s.entries_overdue > 0 && <p className="text-[10px] text-red-400">{s.entries_overdue} overdue</p>}
                        </div>
                      </button>
                    ))}
                    {dueChart.length > 50 && (
                      <div className="px-4 py-2 text-xs text-slate-400 text-center bg-slate-50">
                        Showing 50 of {dueChart.length} — use search to find others
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}

            {loadingLedger && (
              <div className="flex justify-center py-10">
                <Loader2 className="h-6 w-6 animate-spin text-slate-900" />
              </div>
            )}

            {!loadingLedger && selectedStudentId && studentLedger && (
              <LedgerView
                ledger={studentLedger}
                isAdmin={isAdmin}
                studentId={selectedStudentId}
                payLedgerIds={payLedgerIds}
                setPayLedgerIds={setPayLedgerIds}
                onPaySelected={() => { setPayForm(freshPayForm()); setShowPayDialog(true); }}
                onPayAdmission={() => setShowAdmissionPayDialog(true)}
                onApplyDiscount={openDiscountFor}
                onDownloadReceipt={openReceiptPreview}
                onDownloadEntryReceipt={previewEntryReceipt}
                onCombinedReceipt={openCombinedReceipt}
                onRazorpaySuccess={handleRazorpaySuccess}
                readOnly={isParent || isStudent}
              />
            )}
          </div>
        </TabsContent>
      </Tabs>

      {/* ════════════ DIALOGS ════════════ */}

      {/* Fee Config Dialog */}
      <Dialog open={showConfigDialog} onOpenChange={setShowConfigDialog}>
        <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{editingConfig ? 'Edit Fee Configuration' : 'Add Fee Configuration'}</DialogTitle>
            <DialogDescription>
              Set fee amounts for each component. Leave at 0 to exclude.
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-4 py-2">
            <div className="grid grid-cols-3 gap-3">
              <div>
                <Label className="text-xs font-bold uppercase tracking-wider">Class *</Label>
                <Select
                  value={configForm.class_name || ''}
                  onValueChange={v => setConfigForm(f => ({ ...f, class_name: v, stream: null }))}
                >
                  <SelectTrigger className="mt-1 h-9">
                    <SelectValue placeholder="Select class" />
                  </SelectTrigger>
                  <SelectContent>
                    {classes.map(c => (
                      <SelectItem key={c.class_id || c.name} value={c.name}>{c.display_name || c.name}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label className="text-xs font-bold uppercase tracking-wider">Stream</Label>
                <Select
                  value={configForm.stream || 'none'}
                  onValueChange={v => setConfigForm(f => ({ ...f, stream: v === 'none' ? null : v }))}
                >
                  <SelectTrigger className="mt-1 h-9">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {/* "None" applies the config to the whole class. 11th/12th
                        expose their streams (Science/Humanities); other classes
                        expose their sections (Violet/Indigo/…) so the admin can
                        make a config specific to one group. All DB-backed. */}
                    <SelectItem value="none">None (applies to all)</SelectItem>
                    {(() => {
                      const cls = classes.find(c => c.name === configForm.class_name);
                      const opts = (cls?.streams?.length
                        ? cls.streams
                        : (cls?.sections || []).map(s => s.section_name));
                      return opts.map(opt => (
                        <SelectItem key={opt} value={String(opt).toLowerCase()}>{opt}</SelectItem>
                      ));
                    })()}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label className="text-xs font-bold uppercase tracking-wider">Academic Year *</Label>
                <Select
                  value={configForm.academic_year || selectedYear}
                  onValueChange={v => setConfigForm(f => ({ ...f, academic_year: v }))}
                  disabled={!!editingConfig}
                >
                  <SelectTrigger className="mt-1 h-9">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {/* only academic sessions that exist (Manage Academic Sessions); never invented years */}
                    {(availableSessions && availableSessions.length ? availableSessions : [selectedYear]).map(y => <SelectItem key={y} value={y}>{y}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
            </div>

            <div className="border border-slate-200 rounded-2xl overflow-hidden">
              <div className="bg-slate-50 px-3 py-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                Fee Components
              </div>
              <div className="p-3 grid grid-cols-2 gap-3">
                {FEE_COMPONENTS.map(comp => (
                  <div key={comp.key}>
                    <Label className="text-xs font-semibold text-slate-900">{comp.label}</Label>
                    <div className="flex items-center mt-1 gap-1.5">
                      <span className="text-xs text-slate-500">Rs.</span>
                      <Input
                        type="number"
                        min={0}
                        className="h-8 text-sm"
                        value={configForm[comp.key] ? configForm[comp.key] : ''}
                        placeholder="0"
                        disabled={comp.key === 'late_fee' && isAccountantOnly}
                        title={comp.key === 'late_fee' ? (isAccountantOnly ? 'Only an admin can set the fine' : comp.tip) : undefined}
                        onChange={e => setConfigForm(f => ({ ...f, [comp.key]: parseFloat(e.target.value) || 0 }))}
                      />
                      <span className={`text-[9px] px-1.5 py-0.5 rounded border font-bold ${TYPE_COLORS[comp.type]}`}>
                        {comp.type.replace('_', '-')}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label className="text-xs font-bold uppercase tracking-wider">Due Day</Label>
                <Input
                  type="number" min={1} max={28}
                  className="mt-1 h-8 text-sm"
                  value={configForm.due_day ?? ''}
                  placeholder="10"
                  onChange={e => setConfigForm(f => ({ ...f, due_day: parseInt(e.target.value) || 10 }))}
                />
              </div>
              <div>
                <Label className="text-xs font-bold uppercase tracking-wider">Grace Days</Label>
                <Input
                  type="number" min={0} max={30}
                  className="mt-1 h-8 text-sm"
                  value={configForm.grace_days ? configForm.grace_days : ''}
                  placeholder="0"
                  onChange={e => setConfigForm(f => ({ ...f, grace_days: parseInt(e.target.value) || 0 }))}
                />
              </div>
              <SiblingDiscountField
                label="Sibling — Admission Disc"
                baseLabel="Admission Fee"
                base={configForm.admission_fee}
                amount={configForm.sibling_admission_discount_amount}
                onAmountChange={(v) => setConfigForm(f => ({ ...f, sibling_admission_discount_amount: v }))}
                disabled={noDiscountAccess}
                title={noDiscountAccess ? 'Ask an admin to allow you to give discounts' : undefined}
                testId="sibling-admission"
              />
              <SiblingDiscountField
                label="Sibling — Monthly Fee Disc"
                baseLabel="Monthly Fee"
                base={configForm.monthly_tuition}
                amount={configForm.sibling_tuition_discount_amount}
                onAmountChange={(v) => setConfigForm(f => ({ ...f, sibling_tuition_discount_amount: v }))}
                disabled={noDiscountAccess}
                title={noDiscountAccess ? 'Ask an admin to allow you to give discounts' : undefined}
                testId="sibling-tuition"
              />
            </div>

            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Notes</Label>
              <Input
                className="mt-1 text-sm"
                value={configForm.notes || ''}
                onChange={e => setConfigForm(f => ({ ...f, notes: e.target.value }))}
                placeholder="Optional notes"
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowConfigDialog(false)}>Cancel</Button>
            <Button
              onClick={saveConfig}
              disabled={savingConfig}
              className="bg-slate-900 hover:bg-slate-800 text-white"
            >
              {savingConfig ? <Loader2 className="h-3 w-3 mr-2 animate-spin" /> : null}
              Save Configuration
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Annual Increase Dialog */}
      <Dialog open={showIncreaseDialog} onOpenChange={setShowIncreaseDialog}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>Apply Annual Fee Increase</DialogTitle>
            <DialogDescription>
              This will create new fee configurations for the next academic year with the specified increase.
            </DialogDescription>
          </DialogHeader>
          <div className="py-4 space-y-4">
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">From Year</Label>
              <Input value={selectedYear} disabled className="mt-1 h-9 text-sm" />
            </div>
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Increase %</Label>
              <Input
                type="number" min={1} max={100}
                className="mt-1 h-9 text-sm"
                value={increasePercent}
                onChange={e => setIncreasePercent(e.target.value)}
              />
              <p className="text-xs text-slate-500 mt-1">Enter 10 for a 10% increase. Applies to all fee components.</p>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowIncreaseDialog(false)}>Cancel</Button>
            <Button
              onClick={applyAnnualIncrease}
              disabled={applyingIncrease}
              className="bg-slate-900 hover:bg-slate-800 text-white"
            >
              {applyingIncrease ? <Loader2 className="h-3 w-3 mr-2 animate-spin" /> : <TrendingUp className="h-3 w-3 mr-2" />}
              Apply {increasePercent}% Increase
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Pay Fee Dialog */}
      <Dialog open={showPayDialog} onOpenChange={(open) => {
        setShowPayDialog(open);
        if (!open) setPayForm(freshPayForm());
      }}>
        <DialogContent className="max-w-md max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Collect Payment</DialogTitle>
            <DialogDescription>
              {payLedgerIds.length} {payLedgerIds.length === 1 ? 'entry' : 'entries'} selected · <strong className="text-slate-900" data-testid="pay-selected-amount">Rs.{payToCollect.toLocaleString('en-IN', { maximumFractionDigits: 2 })}</strong> to collect{payDisc.off > 0 ? ' (after the discount below)' : ''}
            </DialogDescription>
          </DialogHeader>
          <div className="py-3 space-y-3">
            {/* Selected fee head (single-fee collection): what is being paid and what is still due */}
            {payLedgerIds.length === 1 && (() => {
              const all = [
                ...(studentLedger?.ledger?.one_time || []),
                ...(studentLedger?.ledger?.yearly || []),
                ...(studentLedger?.ledger?.monthly || []),
              ];
              const e = all.find(x => x.ledger_id === payLedgerIds[0]);
              if (!e) return null;
              const due = Number(e.remaining_balance > 0 ? e.remaining_balance : (e.net_amount - (e.amount_paid || 0)));
              return (
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm" data-testid="pay-fee-summary">
                  <p className="font-bold text-slate-900">{(e.description || '').replace(' (seeded due)', '')}</p>
                  <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                    <span className="text-slate-500">Total fee</span><span className="text-right font-medium">{fmt(e.gross_amount)}</span>
                    <span className="text-slate-500">Discount</span><span className="text-right font-medium text-green-700">{e.concession_amount > 0 ? `-${fmt(e.concession_amount)}` : '—'}</span>
                    <span className="text-slate-500">Fine</span><span className="text-right font-medium text-red-600">{e.late_fee_applied > 0 ? `+${fmt(e.late_fee_applied)}` : '—'}</span>
                    {e.amount_paid > 0 && (<><span className="text-slate-500">Already paid</span><span className="text-right font-medium">{fmt(e.amount_paid)}</span></>)}
                    <span className="font-bold text-slate-900 border-t pt-1">Balance due</span><span className="text-right font-bold border-t pt-1">{fmt(due)}</span>
                  </div>
                </div>
              );
            })()}
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Payment Date</Label>
              <Input
                type="date"
                lang="en-IN"
                className="mt-1 h-9 text-sm"
                max={todayISO()}
                value={payForm.payment_date ? ddmmyyyyToIso(payForm.payment_date) : ''}
                onChange={e => { const iso = clampISODate(e.target.value, { max: todayISO() }); setPayForm(f => ({ ...f, payment_date: iso ? isoToDDMMYYYY(iso) : '' })); }}
              />
              <p className="text-[10px] text-slate-400 mt-1">Pick the date from the calendar. Any earlier date can be chosen (a back-dated payment).</p>
            </div>
            {/* Partial amount — only when exactly one entry is selected; with Split the Cash + Online amounts ARE the amount, so it is hidden */}
            {payLedgerIds.length === 1 && payForm.method !== 'split' && (() => {
              const all = [
                ...(studentLedger?.ledger?.one_time || []),
                ...(studentLedger?.ledger?.yearly || []),
                ...(studentLedger?.ledger?.monthly || []),
              ];
              const entry = all.find(e => e.ledger_id === payLedgerIds[0]);
              const remaining = Number(entry?.remaining_balance ?? entry?.net_amount ?? 0);
              return (
                <div>
                  <Label className="text-xs font-bold uppercase tracking-wider">
                    Amount to collect <span className="text-slate-400 font-normal normal-case">(leave blank to pay in full)</span>
                  </Label>
                  <Input
                    type="number"
                    min="0"
                    step="0.01"
                    max={remaining}
                    readOnly={payForm.method === 'split'}
                    className={`mt-1 h-9 text-sm ${payForm.method === 'split' ? 'bg-slate-50 text-slate-500 cursor-not-allowed' : ''}`}
                    placeholder={`Full: Rs.${remaining.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`}
                    value={payForm.method === 'split'
                      ? (((parseFloat(payForm.split_cash) || 0) + (parseFloat(payForm.split_online) || 0)) || '')
                      : payForm.partial_amount}
                    onChange={e => setPayForm(f => ({ ...f, partial_amount: e.target.value }))}
                  />
                  <p className="text-[10px] text-slate-400 mt-1">
                    Remaining on this entry: Rs.{remaining.toLocaleString('en-IN', { maximumFractionDigits: 2 })}.
                    Enter a smaller amount to record a partial payment.
                  </p>
                </div>
              );
            })()}
            {/* Optional discount while collecting: admin, or an accountant an admin has allowed. Collapsed until wanted. */}
            {(() => {
              const inr = (n) => Number(n).toLocaleString('en-IN', { maximumFractionDigits: 2 });
              const numOnly = (s) => { const x = s.replace(/[^0-9.]/g, ''); const i = x.indexOf('.'); return i < 0 ? x : x.slice(0, i + 1) + x.slice(i + 1).replace(/\./g, ''); };
              const discountShown = canGiveDiscount && payForm.method !== 'pos_terminal' && payDisc.heads.length > 0;
              const discountOpen = payForm.discount_open || payDisc.items.length > 0;
              if (!discountShown) return null;
              return (
              <section data-testid="collect-discount">
                <button type="button" onClick={() => setPayForm(f => ({ ...f, discount_open: !discountOpen }))}
                  className="w-full flex items-center justify-between rounded-xl border border-slate-200 px-3 py-2 text-left hover:bg-slate-50" data-testid="collect-discount-toggle" aria-expanded={discountOpen}>
                  <span>
                    <span className="block text-sm font-semibold text-slate-900">Apply Discount (Optional)</span>
                    <span className="block text-[11px] text-slate-500">{discountOpen ? 'Choose the fee, or enter one total.' : 'Expand to apply or modify a discount.'}</span>
                  </span>
                  <span className="flex items-center gap-2 shrink-0">
                    {payDisc.off > 0 && <span className="text-xs font-bold text-green-700">−Rs.{inr(payDisc.off)}</span>}
                    {discountOpen ? <ChevronDown className="h-4 w-4 text-slate-500" /> : <ChevronRight className="h-4 w-4 text-slate-500" />}
                  </span>
                </button>
                {discountOpen && (
                  <div className="mt-2 border border-slate-200 rounded-xl p-3 space-y-3">
                    <div className="rounded-lg bg-slate-50 px-3 py-2 text-[11px] text-slate-600 space-y-0.5">
                      <p>A new amount replaces any discount the fee already has.</p>
                      <p>On a monthly fee the discount applies to <b>every unpaid month</b> and stays until someone removes it.</p>
                    </div>
                    <div className="grid grid-cols-2 gap-3">
                      <div ref={payCatRef}>
                        <Label className="text-xs font-bold uppercase tracking-wider">Category{payCatMissing && <span className="text-red-600"> *</span>}</Label>
                        <div className={payCatMissing ? 'rounded-md ring-2 ring-red-500' : ''}>
                          <DiscountCategoryPicker
                            value={payForm.discount_category}
                            onChange={v => setPayForm(f => ({ ...f, discount_category: v }))}
                            categories={concessionCategories}
                            testId="collect-discount-category"
                          />
                        </div>
                        {payCatMissing && <p className="text-[11px] text-red-600 mt-1" data-testid="collect-discount-category-error">Choose a category for this discount (required).</p>}
                      </div>
                      <div>
                        <Label className="text-xs font-bold uppercase tracking-wider">Reason</Label>
                        <Input className="mt-1 h-9 text-sm" placeholder="e.g. Scholarship" value={payForm.discount_reason}
                          onChange={e => setPayForm(f => ({ ...f, discount_reason: e.target.value }))} data-testid="collect-discount-reason" />
                      </div>
                    </div>

                    <div>
                      <Label className="text-xs font-bold uppercase tracking-wider">Discount on a fee <span className="text-slate-400 font-normal normal-case">(you choose which)</span></Label>
                      <div className="mt-1 border border-slate-200 rounded-lg divide-y divide-slate-100" data-testid="collect-discount-heads">
                        {payDisc.heads.map(h => {
                          const raw = payForm.discount_heads?.[h.comp] ?? '';
                          const amt = parseFloat(raw) || 0;
                          return (
                            <div key={h.comp} className="px-3 py-1.5">
                              <div className="flex items-center gap-3">
                                <div className="flex-1 min-w-0">
                                  <div className="text-sm font-medium truncate">{h.label}</div>
                                  <div className="text-[11px] text-slate-500">
                                    Rs.{inr(h.top)}{h.monthly ? ' a month' : ''}{h.current > 0 ? ` · discount now Rs.${inr(h.current)}` : ''}
                                  </div>
                                </div>
                                <div className="relative w-24">
                                  <span className="absolute left-2 top-1/2 -translate-y-1/2 text-[11px] text-slate-400 pointer-events-none">Rs.</span>
                                  <Input type="text" inputMode="decimal" placeholder="0" className="h-8 text-sm pl-8 text-right" value={raw}
                                    onChange={e => { const v = numOnly(e.target.value); setPayForm(f => ({ ...f, discount_heads: { ...(f.discount_heads || {}), [h.comp]: v } })); }}
                                    data-testid={`collect-discount-${h.comp}`} />
                                </div>
                              </div>
                              {amt > h.top && <p className="text-[11px] text-red-600">More than the fee (Rs.{inr(h.top)}); only that much will be taken off.</p>}
                            </div>
                          );
                        })}
                      </div>
                    </div>

                    <div>
                      <Label className="text-xs font-bold uppercase tracking-wider">Or one total discount <span className="text-slate-400 font-normal normal-case">(used only if no fee above has an amount)</span></Label>
                      <div className="mt-1 flex items-center gap-2">
                        <div className="relative flex-1">
                          <span className="absolute left-2 top-1/2 -translate-y-1/2 text-[11px] text-slate-400 pointer-events-none">{payForm.discount_mode === 'percent' ? '%' : 'Rs.'}</span>
                          <Input type="text" inputMode="decimal" placeholder="0" className="h-9 text-sm pl-8 text-right" value={payForm.discount_total}
                            disabled={payDisc.source === 'fees'}
                            onChange={e => { const v = numOnly(e.target.value); setPayForm(f => ({ ...f, discount_total: v })); }}
                            data-testid="collect-discount-total" />
                        </div>
                        <div className="flex rounded-lg border border-slate-200 overflow-hidden h-9" role="group" aria-label="Discount type">
                          {[['amount', 'Rs.'], ['percent', '%']].map(([m, t]) => (
                            <button key={m} type="button" onClick={() => setPayForm(f => ({ ...f, discount_mode: m, discount_total: '' }))}
                              className={`px-3 text-sm font-semibold ${payForm.discount_mode === m ? 'bg-slate-900 text-white' : 'bg-white text-slate-600'}`}
                              data-testid={`collect-discount-mode-${m}`}>{t}</button>
                          ))}
                        </div>
                      </div>
                      {payDisc.source === 'fees' && <p className="text-[11px] text-slate-500 mt-1">Amounts are typed against fees above, so those are used.</p>}
                      {payDisc.source === 'total' && payForm.discount_mode === 'percent' && payDisc.totalTyped > 100 && <p className="text-[11px] text-red-600 mt-1">A discount cannot be more than 100%; 100% will be used.</p>}
                      {payDisc.source === 'total' && payForm.discount_mode !== 'percent' && payDisc.totalTyped > payDisc.base && <p className="text-[11px] text-red-600 mt-1">More than what is due (Rs.{inr(payDisc.base)}); only that much will be taken off.</p>}
                    </div>

                    {payDisc.source === 'total' && payDisc.items.length > 0 && (
                      <div className="border border-slate-200 rounded-lg divide-y divide-slate-100" data-testid="collect-discount-split">
                        <p className="px-3 py-1 text-[11px] font-bold uppercase tracking-wider text-slate-500 bg-slate-50">Shared over the selected fees</p>
                        {payDisc.items.map(x => (
                          <div key={x.h.comp} className="px-3 py-1 flex items-center gap-3 text-sm">
                            <span className="flex-1 min-w-0 truncate">{x.h.label}</span>
                            <span className="text-[11px] text-slate-500">{x.h.monthly ? `Rs.${inr(x.unit)} a month` : ''}</span>
                            <span className="font-medium">-Rs.{inr(x.off)}</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {payDisc.items.length > 0 && (
                      <div className="rounded-lg bg-slate-50 px-3 py-2 text-sm" data-testid="collect-discount-summary">
                        Discount <b className="text-green-700">−Rs.{inr(payDisc.off)}</b> · Balance due <b>Rs.{inr(payToCollect)}</b>
                      </div>
                    )}
                  </div>
                )}
              </section>
              );
            })()}
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Payment Method</Label>
              <Select value={payForm.method} onValueChange={v => setPayForm(f => ({ ...f, method: v }))}>
                <SelectTrigger className="mt-1 h-9">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {paymentMethods.map(m => <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            {payForm.method === 'split' && (
              <div className="grid grid-cols-2 gap-3 p-3 rounded-xl border border-orange-200 bg-orange-50">
                <div>
                  <Label className="text-xs font-bold uppercase tracking-wider">Cash Amount</Label>
                  <Input type="number" min={0} step="0.01" className="mt-1 h-9 text-sm" value={payForm.split_cash} onChange={e => setPayForm(f => ({ ...f, split_cash: e.target.value }))} placeholder="0" />
                </div>
                <div>
                  <Label className="text-xs font-bold uppercase tracking-wider">Online Amount</Label>
                  <Input type="number" min={0} step="0.01" className="mt-1 h-9 text-sm" value={payForm.split_online} onChange={e => setPayForm(f => ({ ...f, split_online: e.target.value }))} placeholder="0" />
                </div>
                <div className="col-span-2">
                  <Label className="text-xs font-bold uppercase tracking-wider">Online Transaction Ref / UTR No.</Label>
                  <Input
                    className="mt-1 h-9 text-sm bg-white"
                    value={payForm.transaction_id}
                    onChange={e => setPayForm(f => ({ ...f, transaction_id: e.target.value }))}
                    placeholder="UPI Ref / UTR / NEFT / Cheque no."
                  />
                  <p className="text-[10px] text-slate-500 mt-1">Collect the online portion (UPI / NEFT / Razorpay) separately and enter the reference here. Cash + Online must equal the total amount.</p>
                </div>
              </div>
            )}
            {payForm.method === 'pos_terminal' ? (
              <div className="bg-slate-50 border border-slate-200 rounded-xl p-3 text-sm text-slate-700">
                <p className="font-medium flex items-center gap-2"><Smartphone className="h-4 w-4" /> POS Terminal Payment</p>
                <p className="text-xs text-slate-500 mt-1">Click "Send to POS" below to open the POS terminal dialog.</p>
              </div>
            ) : (
              payForm.method !== 'cash' && payForm.method !== 'split' && (
                <div>
                  <Label className="text-xs font-bold uppercase tracking-wider">Transaction ID / Ref No.</Label>
                  <Input
                    className="mt-1 h-9 text-sm"
                    value={payForm.transaction_id}
                    onChange={e => setPayForm(f => ({ ...f, transaction_id: e.target.value }))}
                    placeholder="UTR / Cheque no."
                  />
                </div>
              )
            )}
            {payForm.method !== 'pos_terminal' && (
              <div>
                <Label className="text-xs font-bold uppercase tracking-wider">Note</Label>
                <Input
                  className="mt-1 h-9 text-sm"
                  value={payForm.remarks}
                  onChange={e => setPayForm(f => ({ ...f, remarks: e.target.value }))}
                  placeholder="Optional"
                />
              </div>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowPayDialog(false)}>Cancel</Button>
            {payForm.method === 'pos_terminal' ? (
              <Button
                onClick={() => { setShowPayDialog(false); openPosDialog(); }}
                className="bg-indigo-600 hover:bg-indigo-700 text-white"
              >
                <Smartphone className="h-3 w-3 mr-2" />
                Send to POS
              </Button>
            ) : (
              <>
                <Button
                  onClick={() => paySelected(false)}
                  disabled={processingPayment}
                  className="bg-slate-900 hover:bg-slate-800 text-white"
                  data-testid="collect-btn"
                >
                  {processingPayment && payingAction === 'collect' ? <Loader2 className="h-3 w-3 mr-2 animate-spin" /> : <CreditCard className="h-3 w-3 mr-2" />}
                  Collect
                </Button>
                <Button
                  onClick={() => paySelected(true)}
                  disabled={processingPayment}
                  className="bg-orange-500 hover:bg-orange-600 text-white"
                  data-testid="collect-print-btn"
                >
                  {processingPayment && payingAction === 'print' ? <Loader2 className="h-3 w-3 mr-2 animate-spin" /> : <Printer className="h-3 w-3 mr-2" />}
                  Collect &amp; Print
                </Button>
              </>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* POS Terminal Dialog */}
      <Dialog open={showPosDialog} onOpenChange={v => { if (!v) stopPosPolling(); setShowPosDialog(v); }}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Smartphone className="h-5 w-5 text-indigo-600" />
              POS Terminal Payment
            </DialogTitle>
            <DialogDescription>
              Sends payment request to your Ezetap card/UPI terminal.
            </DialogDescription>
          </DialogHeader>
          <div className="py-3 space-y-4">
            {posStatus === 'idle' && (
              <>
                <div>
                  <Label className="text-xs font-bold uppercase tracking-wider">Device ID *</Label>
                  <Input
                    className="mt-1 h-9 text-sm font-mono"
                    value={posForm.device_id}
                    onChange={e => setPosForm(f => ({ ...f, device_id: e.target.value }))}
                    placeholder="e.g. 1494931339"
                  />
                  <p className="text-xs text-slate-500 mt-1">Enter the DSN / serial (S/N) printed on the back of the Ezetap terminal — just the number. The “|ezetap_android” suffix is added automatically.</p>
                </div>
                <div>
                  <Label className="text-xs font-bold uppercase tracking-wider">Payment Mode</Label>
                  <Select value={posForm.mode} onValueChange={v => setPosForm(f => ({ ...f, mode: v }))}>
                    <SelectTrigger className="mt-1 h-9">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="ALL">All modes</SelectItem>
                      <SelectItem value="CARD">Card only</SelectItem>
                      <SelectItem value="UPI">UPI only</SelectItem>
                      <SelectItem value="BHARATQR">BharatQR</SelectItem>
                      <SelectItem value="CASH">Cash (via POS)</SelectItem>
                      <SelectItem value="CHEQUE">Cheque (via POS)</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
              </>
            )}

            {posStatus === 'polling' && (
              <div className="flex flex-col items-center py-4 gap-4">
                <div className="relative">
                  <Wifi className="h-12 w-12 text-indigo-500" />
                  <Loader2 className="absolute -bottom-1 -right-1 h-5 w-5 animate-spin text-indigo-600" />
                </div>
                <p className="text-sm font-medium text-slate-700 text-center">{posMessage}</p>
                <div className="flex gap-2 text-xs text-slate-500">
                  <span className="inline-flex items-center gap-1 bg-indigo-50 px-2 py-1 rounded-full text-indigo-700">
                    <span className="h-1.5 w-1.5 rounded-full bg-indigo-500 animate-pulse" />
                    Checking every 3 seconds…
                  </span>
                </div>
              </div>
            )}

            {posStatus === 'success' && (
              <div className="flex flex-col items-center py-4 gap-3">
                <CheckCircle2 className="h-12 w-12 text-emerald-500" />
                <p className="text-sm font-semibold text-emerald-700">{posMessage}</p>
                {posReceipt && (
                  <p className="text-xs text-slate-500">Receipt: <strong>{posReceipt}</strong></p>
                )}
                {posPaymentId && (
                  <Button
                    size="sm"
                    variant="outline"
                    className="text-xs"
                    onClick={() => openReceiptPreview(posPaymentId)}
                  >
                    <Download className="h-3 w-3 mr-1.5" />
                    Download Receipt
                  </Button>
                )}
              </div>
            )}

            {(posStatus === 'failed' || posStatus === 'cancelled') && (
              <div className="flex flex-col items-center py-4 gap-3">
                <WifiOff className="h-12 w-12 text-red-400" />
                <p className="text-sm font-medium text-red-600 text-center">{posMessage}</p>
              </div>
            )}
          </div>
          <DialogFooter>
            {posStatus === 'idle' && (
              <>
                <Button variant="outline" onClick={() => setShowPosDialog(false)}>Cancel</Button>
                <Button onClick={initiatePosPayment} className="bg-indigo-600 hover:bg-indigo-700 text-white">
                  <Smartphone className="h-3 w-3 mr-2" />
                  Send to POS
                </Button>
              </>
            )}
            {posStatus === 'polling' && (
              <Button variant="destructive" onClick={cancelPosPayment}>
                <XCircle className="h-3 w-3 mr-2" />
                Cancel Transaction
              </Button>
            )}
            {(posStatus === 'success' || posStatus === 'failed' || posStatus === 'cancelled') && (
              <Button onClick={() => { stopPosPolling(); setShowPosDialog(false); }}>
                Close
              </Button>
            )}
            {(posStatus === 'failed') && (
              <Button variant="outline" onClick={() => { setPosStatus('idle'); setPosOrderId(null); }}>
                Retry
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Admission Fee Payment Dialog */}
      <Dialog open={showAdmissionPayDialog} onOpenChange={setShowAdmissionPayDialog}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>Collect Admission Fees</DialogTitle>
            <DialogDescription>
              This will mark all one-time, yearly, and first-month tuition entries as paid.
            </DialogDescription>
          </DialogHeader>
          <div className="py-3 space-y-3">
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Payment Method</Label>
              <Select value={admissionPayForm.method} onValueChange={v => setAdmissionPayForm(f => ({ ...f, method: v }))}>
                <SelectTrigger className="mt-1 h-9">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {paymentMethods.map(m => <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            {admissionPayForm.method === 'split' && (
              <div className="grid grid-cols-2 gap-3 p-3 rounded-xl border border-orange-200 bg-orange-50">
                <div>
                  <Label className="text-xs font-bold uppercase tracking-wider">Cash Amount</Label>
                  <Input type="number" min={0} step="0.01" className="mt-1 h-9 text-sm" value={admissionPayForm.split_cash} onChange={e => setAdmissionPayForm(f => ({ ...f, split_cash: e.target.value }))} placeholder="0" />
                </div>
                <div>
                  <Label className="text-xs font-bold uppercase tracking-wider">Online Amount</Label>
                  <Input type="number" min={0} step="0.01" className="mt-1 h-9 text-sm" value={admissionPayForm.split_online} onChange={e => setAdmissionPayForm(f => ({ ...f, split_online: e.target.value }))} placeholder="0" />
                </div>
                <div className="col-span-2">
                  <Label className="text-xs font-bold uppercase tracking-wider">Online Transaction Ref / UTR No.</Label>
                  <Input
                    className="mt-1 h-9 text-sm bg-white"
                    value={admissionPayForm.transaction_id}
                    onChange={e => setAdmissionPayForm(f => ({ ...f, transaction_id: e.target.value }))}
                    placeholder="UPI Ref / UTR / NEFT / Cheque no."
                  />
                  <p className="text-[10px] text-slate-500 mt-1">Collect the online portion separately and enter the reference here. Cash + Online must equal the total amount.</p>
                </div>
              </div>
            )}
            {admissionPayForm.method !== 'cash' && admissionPayForm.method !== 'split' && (
              <div>
                <Label className="text-xs font-bold uppercase tracking-wider">Transaction ID</Label>
                <Input
                  className="mt-1 h-9 text-sm"
                  value={admissionPayForm.transaction_id}
                  onChange={e => setAdmissionPayForm(f => ({ ...f, transaction_id: e.target.value }))}
                />
              </div>
            )}
            {studentLedger && (
              <div className="bg-slate-50 rounded-xl p-3 text-sm">
                <p className="text-xs text-slate-500 uppercase tracking-wider font-bold mb-1">Admission Time Fee</p>
                <p className="text-xl font-bold text-slate-900">
                  {fmt((() => {
                    // Same set the server collects: pending one-time + yearly, plus the first month's Tuition and E-Learning.
                    const pend = (l) => (l || []).filter(e => e.status === 'pending');
                    const monthly = pend(studentLedger.ledger?.monthly).filter(e => e.fee_component === 'tuition' || e.fee_component === 'e_learning');
                    const firstMonth = monthly.map(e => e.month).filter(Boolean).sort()[0];
                    return [...pend(studentLedger.ledger?.one_time), ...pend(studentLedger.ledger?.yearly), ...monthly.filter(e => e.month === firstMonth)]
                      .reduce((s, e) => s + e.net_amount, 0);
                  })())}
                </p>
                <p className="text-xs text-slate-500 mt-1">Includes registration, admission, caution deposit, yearly fees + 1st month tuition</p>
              </div>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" className="whitespace-nowrap" onClick={() => setShowAdmissionPayDialog(false)}>Cancel</Button>
            <Button
              onClick={() => payAdmissionFees(false)}
              disabled={processingAdmissionPay}
              className="bg-slate-900 hover:bg-slate-800 text-white whitespace-nowrap"
            >
              {processingAdmissionPay ? <Loader2 className="h-3 w-3 mr-2 animate-spin" /> : <CreditCard className="h-3 w-3 mr-2" />}
              Collect Admission Fee
            </Button>
            <Button
              onClick={() => payAdmissionFees(true)}
              disabled={processingAdmissionPay}
              className="bg-orange-500 hover:bg-orange-600 text-white whitespace-nowrap"
              data-testid="admission-collect-print-btn"
            >
              {processingAdmissionPay ? <Loader2 className="h-3 w-3 mr-2 animate-spin" /> : <Printer className="h-3 w-3 mr-2" />}
              Collect &amp; Print
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <DiscountCategoriesDialog open={showCategoriesDialog} onOpenChange={(open) => { setShowCategoriesDialog(open); if (!open) reloadConcessionCategories(); }} />

      {/* Concession Dialog */}
      <Dialog open={showConcessionDialog} onOpenChange={(open) => { setShowConcessionDialog(open); if (!open) { setConcessionForm(emptyConcessionForm); setConcessionStudentSearch(''); setDiscountLocked(false); } }}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Apply Fee Concession</DialogTitle>
            <DialogDescription>Take a fixed amount off any fee. It stays on the student until someone removes it here.</DialogDescription>
          </DialogHeader>
          <div className="py-3 space-y-3">
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Student</Label>
              {discountLocked ? (() => {
                const st = students.find(x => x.student_id === concessionForm.student_id);
                return (
                  <div className="mt-1 h-9 px-3 flex items-center rounded-md border border-slate-200 bg-slate-50 text-sm font-medium text-slate-800" data-testid="concession-student-fixed">
                    {st ? `${st.first_name} ${st.last_name} — ${st.class_name}${st.section ? ` (${st.section})` : ''}${st.admission_number ? ` · ${st.admission_number}` : ''}` : concessionForm.student_id}
                  </div>
                );
              })() : (
              <>
              <Input
                className="mt-1 h-9 text-sm"
                placeholder="Search by name or admission number"
                value={concessionStudentSearch}
                onChange={(e) => setConcessionStudentSearch(e.target.value)}
                data-testid="concession-student-search"
              />
              <Select value={concessionForm.student_id} onValueChange={v => setConcessionForm(f => ({ ...f, student_id: v }))}>
                <SelectTrigger className="mt-2 h-9" data-testid="concession-student">
                  <SelectValue placeholder="Choose a student" />
                </SelectTrigger>
                <SelectContent>
                  {students
                    .filter((s) => {
                      const q = concessionStudentSearch.trim().toLowerCase();
                      return !q || `${s.first_name} ${s.last_name} ${s.admission_number || ''}`.toLowerCase().includes(q);
                    })
                    .map(s => (
                      <SelectItem key={s.student_id} value={s.student_id}>
                        {s.first_name} {s.last_name} — {s.class_name}{s.section ? ` (${s.section})` : ''}{s.admission_number ? ` · ${s.admission_number}` : ''}
                      </SelectItem>
                    ))}
                </SelectContent>
              </Select>
              </>
              )}
              {concessionTried && !concessionForm.student_id && <p className="text-[11px] text-red-600 mt-1">Select a student.</p>}
            </div>
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Discount Category <span className="text-red-500">*</span></Label>
              <DiscountCategoryPicker
                value={concessionForm.category_id}
                onChange={v => setConcessionForm(f => ({ ...f, category_id: v }))}
                categories={concessionCategories}
                testId="concession-category"
              />
              {concessionCategories !== null && concessionCategories.length === 0 && (
                <p className="text-[11px] text-amber-700 mt-1">No discount categories are enabled. Add or switch one on in Fee Config.</p>
              )}
              {concessionTried && !concessionForm.category_id && concessionCategories?.length > 0 && (
                <p className="text-[11px] text-red-600 mt-1" data-testid="concession-category-error">Choose a discount category.</p>
              )}
            </div>
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Discount (₹) on each fee</Label>
              {!concessionForm.student_id ? (
                <p className="text-[11px] text-slate-400 mt-1">Choose a student to see their fees.</p>
              ) : discountHeads.length === 0 ? (
                <p className="text-[11px] text-slate-400 mt-1">{discountLedger ? 'This student has no unpaid fees to discount.' : 'Loading fees…'}</p>
              ) : (
                <div className="mt-1 border border-slate-200 rounded-lg divide-y divide-slate-100" data-testid="concession-heads">
                  {discountHeads.map(h => {
                    const raw = concessionForm.heads?.[h.comp] ?? '';
                    const amt = parseFloat(raw) || 0;
                    const inr = (n) => Number(n).toLocaleString('en-IN');
                    return (
                      <div key={h.comp} className="px-3 py-2">
                        <div className="flex items-center gap-3">
                          <div className="flex-1 min-w-0">
                            <div className="text-sm font-medium truncate">{h.label}</div>
                            <div className="text-[11px] text-slate-500">
                              {h.monthly ? `Rs.${inr(h.top)} a month · off each of ${h.count} unpaid month${h.count === 1 ? '' : 's'}` : `Rs.${inr(h.top)}`}
                            </div>
                          </div>
                          <div className="relative w-28">
                            <span className="absolute left-2 top-1/2 -translate-y-1/2 text-[11px] text-slate-400 pointer-events-none">Rs.</span>
                            <Input
                              type="text" inputMode="decimal" placeholder="0"
                              className="h-8 text-sm pl-8 text-right"
                              value={raw}
                              onChange={e => {
                                const x = e.target.value.replace(/[^0-9.]/g, '');
                                const i = x.indexOf('.');
                                const v = i < 0 ? x : x.slice(0, i + 1) + x.slice(i + 1).replace(/\./g, '');
                                setConcessionForm(f => ({ ...f, heads: { ...(f.heads || {}), [h.comp]: v } }));
                              }}
                              data-testid={`concession-head-${h.comp}`}
                            />
                          </div>
                        </div>
                        {amt > h.top && <p className="text-[11px] text-red-600 mt-1">More than the fee (Rs.{inr(h.top)}).</p>}
                        {amt > 0 && amt <= h.top && h.monthly && <p className="text-[11px] text-slate-500 mt-1">Rs.{inr(h.top)} − Rs.{inr(amt)} = Rs.{inr(h.top - amt)} a month</p>}
                        {h.current > 0 && (
                          <div className="mt-1 flex items-center justify-between text-[11px] text-amber-700">
                            <span>Discount on this fee now: Rs.{inr(h.current)}{h.monthly ? ' a month' : ''}. A new amount replaces it.</span>
                            {confirmRemoveHead === h.comp ? (
                              <span className="flex gap-2">
                                <button type="button" className="font-semibold text-red-700 underline" onClick={() => removeHeadDiscount(h.comp)} data-testid={`concession-remove-confirm-${h.comp}`}>Yes, remove</button>
                                <button type="button" className="text-slate-500 underline" onClick={() => setConfirmRemoveHead(null)}>Keep</button>
                              </span>
                            ) : (
                              <button type="button" className="font-semibold text-red-700 underline" onClick={() => setConfirmRemoveHead(h.comp)} data-testid={`concession-remove-${h.comp}`}>Remove discount</button>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Reason</Label>
              <Input
                className="mt-1 h-9 text-sm"
                value={concessionForm.reason}
                onChange={e => setConcessionForm(f => ({ ...f, reason: e.target.value }))}
                placeholder="e.g. RTE, Scholarship, Staff ward"
                data-testid="concession-reason"
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowConcessionDialog(false)}>Cancel</Button>
            <Button
              onClick={applyConcession}
              disabled={applyingConcession}
              className="bg-slate-900 hover:bg-slate-800 text-white whitespace-nowrap"
              data-testid="concession-submit"
            >
              {applyingConcession ? <Loader2 className="h-3 w-3 mr-2 animate-spin" /> : null}
              Apply Concession
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Receipt preview shown right after a successful Collect Fee */}
      <Dialog open={!!receiptPreview} onOpenChange={(open) => { if (!open) closeReceiptPreview(); }}>
        <DialogContent className="max-w-3xl max-h-[90vh] flex flex-col p-0 gap-0">
          <DialogHeader className="p-4 border-b">
            <DialogTitle className="flex items-center gap-2">
              <CheckCircle2 className="h-5 w-5 text-green-600" />
              {receiptPreview?.combined ? 'Combined receipt' : 'Payment recorded'}
              {receiptPreview?.receiptNumber && (
                <span className="text-xs font-mono text-muted-foreground ml-2">
                  Receipt: {receiptPreview.receiptNumber}
                </span>
              )}
            </DialogTitle>
          </DialogHeader>
          <div className="flex-1 min-h-[60vh] bg-slate-100">
            {receiptPreview?.url && (
              <iframe
                src={receiptPreview.url}
                title="Fee receipt"
                className="w-full h-full min-h-[60vh] border-0"
              />
            )}
          </div>
          <DialogFooter className="p-3 border-t gap-2">
            <Button variant="outline" size="sm"
                    onClick={() => receiptPreview?.url && window.open(receiptPreview.url, '_blank')}>
              <ExternalLink className="h-4 w-4 mr-2" /> Open in new tab
            </Button>
            <Button variant="outline" size="sm"
                    onClick={() => (receiptPreview?.blobRes ? downloadBlobResponse(receiptPreview.blobRes, 'FeesReceipt.pdf') : downloadReceipt(receiptPreview?.paymentId, receiptPreview?.ledgerId))}>
              <Download className="h-4 w-4 mr-2" /> Download
            </Button>
            <Button size="sm" onClick={closeReceiptPreview}>Done</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

    </div>
  );
};

// ─── Fee Type Dropdown (Monthly / Yearly) ────────────────────────────────────

// Sibling discount: a fixed amount in rupees only (no percentage), never more than the fee it applies to.
const SiblingDiscountField = ({ label, baseLabel, base, amount, onAmountChange, disabled, title, testId }) => {
  const baseNum = Number(base) || 0;
  const clean = (t) => { const x = String(t).replace(/[^0-9.]/g, ''); const i = x.indexOf('.'); return i < 0 ? x : x.slice(0, i + 1) + x.slice(i + 1).replace(/\./g, ''); };
  const [text, setText] = useState(Number(amount) > 0 ? String(amount) : '');

  // changed from outside (another configuration loaded into the dialog)
  useEffect(() => {
    if ((Number(amount) || 0) !== (parseFloat(text) || 0)) setText(Number(amount) > 0 ? String(amount) : '');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [amount]);

  const onChange = (e) => {
    let t = clean(e.target.value);
    let a = Math.max(0, parseFloat(t) || 0);
    if (baseNum > 0 && a > baseNum) { a = baseNum; t = String(baseNum); }       // a discount cannot exceed the fee
    setText(t);
    onAmountChange(a);
  };

  return (
    <div>
      <Label className="text-xs font-bold uppercase tracking-wider">{label}</Label>
      <div className="mt-1 relative">
        <span className="absolute left-2.5 top-1/2 -translate-y-1/2 text-xs text-slate-400 pointer-events-none">Rs.</span>
        <Input type="text" inputMode="decimal" className="h-8 text-sm pl-8" placeholder="Amount (₹)" disabled={disabled} title={title}
          value={text} onChange={onChange} data-testid={`${testId}-amount`} />
      </div>
      {baseNum > 0 && Number(amount) > 0 && (
        <p className="mt-1 text-[11px] text-slate-500">{baseLabel} Rs.{baseNum.toLocaleString('en-IN')} − Rs.{Number(amount).toLocaleString('en-IN')} = Rs.{(baseNum - Number(amount)).toLocaleString('en-IN')} payable</p>
      )}
    </div>
  );
};

const FeeTypeDropdown = ({ label, entries, payLedgerIds, setPayLedgerIds }) => {
  const [open, setOpen] = React.useState(false);
  const ref = React.useRef(null);

  React.useEffect(() => {
    const h = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    document.addEventListener('mousedown', h);
    return () => document.removeEventListener('mousedown', h);
  }, []);

  if (!entries.length) return null;

  const idsOf = (e) => e.ids || [e.ledger_id];            // a combined Tuition + E-Learning row carries both ids
  const isOn = (e) => idsOf(e).every(id => payLedgerIds.includes(id));
  const selectedIds = entries.flatMap(idsOf);
  const selectedCount = entries.filter(isOn).length;
  const selectedTotal = entries
    .filter(isOn)
    .reduce((s, e) => s + (e.remaining_balance > 0 ? e.remaining_balance : e.net_amount), 0);
  const allSelected = selectedCount === entries.length;
  const hasOverdue = entries.some(e => e.status === 'overdue');

  const toggleAll = () => {
    if (allSelected) setPayLedgerIds(prev => prev.filter(id => !selectedIds.includes(id)));
    else setPayLedgerIds(prev => [...new Set([...prev, ...selectedIds])]);
  };

  return (
    <div ref={ref} className="relative">
      <button
        onClick={() => setOpen(o => !o)}
        className={`text-xs px-2.5 py-1 rounded-lg font-medium transition border flex items-center gap-1.5 ${
          selectedCount > 0
            ? 'bg-orange-100 border-orange-300 text-orange-700'
            : hasOverdue
              ? 'bg-red-50 border-red-200 text-red-600 hover:bg-red-100'
              : 'bg-white border-slate-200 hover:bg-slate-50 text-slate-600'
        }`}
      >
        {label} {selectedCount > 0 ? `(${selectedCount} selected — ${fmt(selectedTotal)})` : `(${entries.length})`}
        <ChevronDown className={`h-3 w-3 transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <div className="absolute top-full left-0 mt-1 z-50 bg-white border border-slate-200 rounded-xl shadow-lg w-72 overflow-hidden">
          <label className="flex items-center gap-3 px-3 py-2.5 border-b border-slate-100 cursor-pointer hover:bg-slate-50 bg-slate-50">
            <input type="checkbox" checked={allSelected} onChange={toggleAll} className="rounded cursor-pointer shrink-0" />
            <span className="text-xs font-bold text-slate-600">Select all</span>
            <span className="ml-auto text-xs text-slate-400">{entries.length} item{entries.length !== 1 ? 's' : ''}</span>
          </label>
          <div className="max-h-56 overflow-y-auto">
          {entries.map(e => {
            const isSel = isOn(e);
            const entryLabel = (e.description || e.month || e.ledger_id).replace(' (seeded due)', '');
            const amount = e.remaining_balance > 0 ? e.remaining_balance : e.net_amount;
            return (
              <label key={e.ledger_id} className={`flex items-center gap-3 px-3 py-2.5 border-b border-slate-50 last:border-0 cursor-pointer hover:bg-orange-50 ${isSel ? 'bg-orange-50/50' : ''}`}>
                <input
                  type="checkbox"
                  checked={isSel}
                  onChange={() => setPayLedgerIds(prev => isSel ? prev.filter(id => !idsOf(e).includes(id)) : [...new Set([...prev, ...idsOf(e)])])}
                  className="rounded cursor-pointer shrink-0"
                />
                <span className={`flex-1 text-xs font-medium truncate ${e.status === 'overdue' ? 'text-red-600' : 'text-slate-700'}`}>
                  {entryLabel}
                </span>
                <div className="flex items-center gap-1.5 shrink-0">
                  {e.status === 'overdue' && <span className="text-[10px] bg-red-100 text-red-600 px-1.5 py-0.5 rounded-full font-medium">overdue</span>}
                  <span className="text-xs font-semibold text-slate-900">{fmt(amount)}</span>
                </div>
              </label>
            );
          })}
          </div>
        </div>
      )}
    </div>
  );
};

// ─── Ledger View Component ────────────────────────────────────────────────────

const LedgerView = ({
  ledger, isAdmin, studentId, payLedgerIds, setPayLedgerIds,
  onPaySelected, onPayAdmission, onApplyDiscount, onCombinedReceipt, onDownloadReceipt, onDownloadEntryReceipt, onRazorpaySuccess, readOnly = false
}) => {
  const [expandedSections, setExpandedSections] = useState({ one_time: true, yearly: true, monthly: true });
  const { user: authUser } = useAuth();
  // Reverse a payment (admin only): its fees go back to unpaid; the system refunds nothing
  const canCombine = (authUser?.role === 'admin' || authUser?.role === 'accountant') && !readOnly && !!onCombinedReceipt;
  const [combineIds, setCombineIds] = useState([]);          // paid fees ticked for ONE combined receipt
  const toggleCombine = (id) => setCombineIds(cur => (cur.includes(id) ? cur.filter(x => x !== id) : [...cur, id]));
  const canReverse = authUser?.role === 'admin' && !readOnly;
  const [revDialog, setRevDialog] = useState(null);       // { paymentId, receipt, fees: [{description, amount}], total }
  const [revReason, setRevReason] = useState('');
  const [reversing, setReversing] = useState(false);
  const submitReversal = async () => {
    if (!revDialog || reversing) return;
    if (revReason.trim().length < 3) { toast.error('Please give a reason'); return; }
    setReversing(true);
    try {
      const res = await api.post(`/fees/payments/${revDialog.paymentId}/reverse`, { reason: revReason.trim(), ...(revDialog.ledgerId ? { ledger_ids: [revDialog.ledgerId] } : {}) });
      toast.success(res.data.message);
      setRevDialog(null);
      setRevReason('');
      if (onRazorpaySuccess) await onRazorpaySuccess();      // reload this student's fees
    } catch (err) {
      toast.error(err.response?.data?.detail || 'Could not reverse the payment');
    } finally { setReversing(false); }
  };
  const canWaive = authUser?.role === 'admin' && !readOnly;                                        // waive a late fee: admin only
  const canDiscount = (authUser?.role === 'admin' || (authUser?.role === 'accountant' && authUser?.can_apply_discount)) && !readOnly;   // admin, or an accountant an admin has allowed
  const [waiveEntry, setWaiveEntry] = useState(null);
  const [waiveAmount, setWaiveAmount] = useState('');
  const [waiveReason, setWaiveReason] = useState('');
  const [waiving, setWaiving] = useState(false);
  const openWaive = (entry) => { setWaiveEntry(entry); setWaiveAmount(String(entry.late_fee_applied)); setWaiveReason(''); };
  const submitWaive = async () => {
    const amt = parseFloat(waiveAmount);
    if (!(amt > 0) || amt > waiveEntry.late_fee_applied) { toast.error(`Enter an amount up to ${waiveEntry.late_fee_applied}.`); return; }
    if (!waiveReason.trim()) { toast.error('Enter a reason for waiving the fine.'); return; }
    setWaiving(true);
    try {
      const res = await api.post('/fees/fine/waive', { ledger_id: waiveEntry.ledger_id, amount: amt, reason: waiveReason.trim() });
      toast.success(res.data.message);
      setWaiveEntry(null);
      if (onRazorpaySuccess) await onRazorpaySuccess();
    } catch (e) { toast.error(e.response?.data?.detail || 'Could not waive the fine'); }
    finally { setWaiving(false); }
  };

  const toggleSection = (sec) => setExpandedSections(s => ({ ...s, [sec]: !s[sec] }));

  const { student, summary, ledger: grouped, payments } = ledger;

  // DISPLAY ONLY: a month's tuition and e-learning fee are shown as ONE row. Each merged row keeps the ids
  // of both ledger entries (`ids`), so selecting / collecting it still pays exactly those two entries.
  const monthlyCombined = (() => {
    const list = grouped.monthly || [];
    const monthOf = (e) => String(e.month || e.due_date || '').slice(0, 7);
    const out = []; const tuitionAt = {};
    const remainingOf = (e) => (e.status === 'paid' ? 0 : (e.remaining_balance > 0 ? e.remaining_balance : e.net_amount));
    list.forEach(e => {
      const k = monthOf(e);
      if (e.fee_component === 'e_learning' && k && tuitionAt[k] !== undefined && e.status !== 'waived') {
        const t = out[tuitionAt[k]];
        if (t.status === 'waived') { out.push({ ...e, ids: [e.ledger_id] }); return; }
        const sum = (f) => (Number(t[f]) || 0) + (Number(e[f]) || 0);
        const stats = [t.status, e.status];
        const status = stats.includes('overdue') ? 'overdue'
          : stats.every(x => x === 'paid') ? 'paid'
          : stats.includes('partially_paid') || stats.includes('paid') ? 'partially_paid' : t.status;
        out[tuitionAt[k]] = {
          ...t, ids: [...t.ids, e.ledger_id], status,
          description: (t.description || '').replace(/^Tuition/, 'Tuition + E-Learning'),
          gross_amount: sum('gross_amount'), concession_amount: sum('concession_amount'),
          late_fee_applied: sum('late_fee_applied'), fine_waived: sum('fine_waived'),
          net_amount: sum('net_amount'), amount_paid: sum('amount_paid'),
          remaining_balance: remainingOf(t) + remainingOf(e),
        };
        return;
      }
      if (e.fee_component === 'tuition' && k) tuitionAt[k] = out.length;
      out.push({ ...e, ids: [e.ledger_id] });
    });
    return out;
  })();
  const view = { ...grouped, monthly: monthlyCombined };

  const allEntries = [
    ...(grouped.one_time || []),
    ...(grouped.yearly  || []),
    ...(grouped.monthly || []),
  ];

  const payableEntries   = allEntries.filter(e => ['pending', 'overdue'].includes(e.status));
  const overdueEntries   = allEntries.filter(e => e.status === 'overdue');

  const hasAdmissionPending = (
    (grouped.one_time || []).some(e => e.status === 'pending') ||
    (grouped.yearly   || []).some(e => e.status === 'pending')
  );

  const toggleLedgerId = (id) =>
    setPayLedgerIds(prev => prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]);

  const selectAll     = () => setPayLedgerIds(payableEntries.map(e => e.ledger_id));
  const selectOverdue = () => setPayLedgerIds(overdueEntries.map(e => e.ledger_id));
  const clearAll      = () => setPayLedgerIds([]);
  const canTick = isAdmin && !readOnly;
  const isPayable = (e) => ['pending', 'overdue', 'partially_paid'].includes(e.status);
  const toggleMany = (ids, on) =>
    setPayLedgerIds(prev => on ? Array.from(new Set([...prev, ...ids])) : prev.filter(x => !ids.includes(x)));

  const selectedTotal = allEntries
    .filter(e => payLedgerIds.includes(e.ledger_id))
    .reduce((s, e) => s + (e.remaining_balance > 0 ? e.remaining_balance : e.net_amount), 0);

  return (
    <div className="space-y-4">
      <Dialog open={!!waiveEntry} onOpenChange={(open) => { if (!open) setWaiveEntry(null); }}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>Waive Fine</DialogTitle>
            <DialogDescription>
              {waiveEntry ? `${(waiveEntry.description || '').replace(' (seeded due)', '')} has a fine of ${fmt(waiveEntry.late_fee_applied)}.` : ''}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Amount to waive (Rs.)</Label>
              <Input type="number" className="mt-1 h-9 text-sm" value={waiveAmount} onChange={(e) => setWaiveAmount(e.target.value)} data-testid="waive-amount" />
            </div>
            <div>
              <Label className="text-xs font-bold uppercase tracking-wider">Reason <span className="text-red-500">*</span></Label>
              <Input className="mt-1 h-9 text-sm" value={waiveReason} onChange={(e) => setWaiveReason(e.target.value)} data-testid="waive-reason" />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setWaiveEntry(null)}>Cancel</Button>
            <Button className="bg-slate-900 hover:bg-slate-800 text-white" disabled={waiving} onClick={submitWaive} data-testid="waive-submit">Waive fine</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {/* Student header card */}
      <Card className="rounded-2xl border-slate-200">
        <CardContent className="pt-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <div>
              <h2 className="text-lg font-bold text-slate-900">{student.name}</h2>
              <p className="text-sm text-slate-500">
                {student.class_name}-{student.section}
                {student.stream && ` · ${student.stream}`}
                {student.admission_number && ` · Admission no: ${student.admission_number}`}
                {` · ${student.academic_year}`}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <div className="text-right">
                <p className="text-xs text-slate-500 uppercase tracking-wider">Total Pending</p>
                <p className="text-base sm:text-xl font-bold text-red-600">{fmt(summary.total_pending)}</p>
              </div>
              {summary.total_overdue > 0 && (
                <div className="text-right">
                  <p className="text-xs text-slate-500 uppercase tracking-wider">Overdue</p>
                  <p className="text-base sm:text-xl font-bold text-red-700">{fmt(summary.total_overdue)}</p>
                </div>
              )}
              <div className="text-right">
                <p className="text-xs text-slate-500 uppercase tracking-wider">Paid</p>
                <p className="text-base sm:text-xl font-bold text-green-600">{fmt(summary.total_paid)}</p>
              </div>
            </div>
          </div>

          {/* Summary chips */}
          <div className="flex flex-wrap gap-2 mt-3">
            <span className="text-xs px-2 py-1 bg-slate-100 rounded text-slate-600">
              Gross: {fmt(summary.total_gross)}
            </span>
            {summary.total_concession > 0 && (
              <span className="text-xs px-2 py-1 bg-green-50 text-green-700 rounded">
                Concession: -{fmt(summary.total_concession)}
              </span>
            )}
            {summary.total_late_fees > 0 && (
              <span className="text-xs px-2 py-1 bg-orange-50 text-orange-700 rounded">
                Late fees: +{fmt(summary.total_late_fees)}
              </span>
            )}
            <span className="text-xs px-2 py-1 bg-slate-100 rounded text-slate-600">
              Months paid: {summary.months_paid} / {summary.months_paid + summary.months_pending}
            </span>
            <StatusBadge status={student.fee_status} />
          </div>

          {canDiscount && onApplyDiscount && (
            <div className="mt-3">
              <Button size="sm" variant="outline" className="text-xs h-8 border-slate-300"
                onClick={() => onApplyDiscount(studentId)} data-testid="apply-discount-btn">
                Apply Discount
              </Button>
              <span className="ml-2 text-[11px] text-slate-400">A fixed amount off this student's unpaid fees</span>
            </div>
          )}

          {/* ── Admin / Accountant: Collect Payment ───────────────────────── */}
          {isAdmin && !readOnly && (
            <div className="mt-4 pt-4 border-t border-slate-100">
              {payableEntries.length > 0 ? (
                <>
                  <div className="flex flex-wrap items-center gap-2 justify-between">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-xs font-bold uppercase tracking-wider text-slate-500">Quick select:</span>
                      <button onClick={selectAll} className="text-xs px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 font-medium transition">
                        All due ({payableEntries.length})
                      </button>
                      <FeeTypeDropdown label="One-Time" entries={(grouped.one_time || []).filter(e => ['pending','overdue','partially_paid'].includes(e.status))} payLedgerIds={payLedgerIds} setPayLedgerIds={setPayLedgerIds} />
                      <FeeTypeDropdown label="Yearly"   entries={(grouped.yearly   || []).filter(e => ['pending','overdue','partially_paid'].includes(e.status))} payLedgerIds={payLedgerIds} setPayLedgerIds={setPayLedgerIds} />
                      <FeeTypeDropdown label="Monthly"  entries={(view.monthly  || []).filter(e => ['pending','overdue','partially_paid'].includes(e.status))} payLedgerIds={payLedgerIds} setPayLedgerIds={setPayLedgerIds} />
                      {overdueEntries.length > 0 && (
                        <button onClick={selectOverdue} className="text-xs px-2.5 py-1 rounded-lg bg-red-50 hover:bg-red-100 text-red-700 font-medium transition border border-red-200">
                          Overdue only ({overdueEntries.length})
                        </button>
                      )}
                      {payLedgerIds.length > 0 && (
                        <button onClick={clearAll} className="text-xs px-2.5 py-1 rounded-lg bg-slate-50 hover:bg-slate-100 text-slate-400 font-medium transition">Clear</button>
                      )}
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      {hasAdmissionPending && (
                        <Button size="sm" variant="outline" className="text-xs h-9 border-slate-300" onClick={onPayAdmission}>
                          <CreditCard className="h-3 w-3 mr-1.5" />Collect Admission Fee
                        </Button>
                      )}
                      <Button
                        size="sm"
                        className="bg-slate-900 hover:bg-slate-800 text-white text-xs h-9 disabled:opacity-50"
                        onClick={onPaySelected}
                        disabled={payLedgerIds.length === 0}
                      >
                        <CreditCard className="h-3 w-3 mr-1.5" />
                        Collect Payment{payLedgerIds.length > 0 ? ` — ${fmt(selectedTotal)}` : ''}
                      </Button>
                    </div>
                  </div>
                  {payLedgerIds.length === 0 && (
                    <p className="text-xs text-slate-400 italic mt-1.5">Select entries above or use the Collect button on individual rows</p>
                  )}
                </>
              ) : (
                <span className="inline-flex items-center gap-1.5 text-xs text-emerald-700 bg-emerald-50 px-3 py-1.5 rounded-lg border border-emerald-200">
                  <CheckCircle2 className="h-3.5 w-3.5" /> All fees paid
                </span>
              )}
            </div>
          )}

          {/* ── Parent / Student: Pay Online ──────────────────────────────── */}
          {readOnly && (
            <div className="mt-4 pt-4 border-t border-slate-100 space-y-3">
              {payableEntries.length > 0 ? (
                <>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs font-bold uppercase tracking-wider text-slate-500">Select to pay:</span>
                    <button onClick={selectAll} className="text-xs px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 font-medium transition">
                      All due ({payableEntries.length})
                    </button>
                    <FeeTypeDropdown label="One-Time" entries={(grouped.one_time || []).filter(e => ['pending','overdue','partially_paid'].includes(e.status))} payLedgerIds={payLedgerIds} setPayLedgerIds={setPayLedgerIds} />
                    <FeeTypeDropdown label="Yearly"   entries={(grouped.yearly   || []).filter(e => ['pending','overdue','partially_paid'].includes(e.status))} payLedgerIds={payLedgerIds} setPayLedgerIds={setPayLedgerIds} />
                    <FeeTypeDropdown label="Monthly" entries={(view.monthly || []).filter(e => ['pending','overdue','partially_paid'].includes(e.status))} payLedgerIds={payLedgerIds} setPayLedgerIds={setPayLedgerIds} />
                    {payLedgerIds.length > 0 && (
                      <button onClick={clearAll} className="text-xs text-slate-400 underline ml-1">Clear</button>
                    )}
                  </div>
                  {payLedgerIds.length > 0 ? (
                    <RazorpayCheckout studentId={studentId} ledgerIds={payLedgerIds} onSuccess={onRazorpaySuccess} onCancel={() => {}}>
                      <CreditCard className="h-4 w-4 mr-2" />
                      Pay {fmt(selectedTotal)} Online
                    </RazorpayCheckout>
                  ) : (
                    <p className="text-xs text-slate-400 italic">Use the Pay button on individual rows or select multiple to pay together</p>
                  )}
                </>
              ) : (
                <span className="inline-flex items-center gap-1.5 text-xs text-emerald-700 bg-emerald-50 px-3 py-1.5 rounded-lg border border-emerald-200">
                  <CheckCircle2 className="h-3.5 w-3.5" /> No pending fees — you're all clear!
                </span>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Ledger sections */}
      {[
        { key: 'one_time', label: 'One-Time Fees', desc: 'Registration · Admission · Caution Deposit' },
        { key: 'yearly', label: 'Yearly Fees', desc: 'Annual · Activity · Exam · Lab' },
        { key: 'monthly', label: 'Monthly Fees (Tuition + E-Learning)', desc: '12 installments' },
      ].map(sec => {
        // Paid fees are listed in Payment History below; these tabs show only what is still due.
        const entries = (view[sec.key] || []).filter(e => e.status !== 'paid');
        if (entries.length === 0) return null;
        const expanded = expandedSections[sec.key];
        // A partly paid entry counts only for what is still due (same rule as the totals above).
        const secTotal = entries.filter(e => e.status !== 'paid').reduce((s, e) => s + (e.remaining_balance > 0 ? e.remaining_balance : e.net_amount), 0);

        return (
          <div key={sec.key} className="border border-slate-200 rounded-2xl overflow-hidden">
            <button
              className="w-full flex items-center justify-between px-4 py-3 bg-slate-50 hover:bg-slate-100 transition"
              onClick={() => toggleSection(sec.key)}
            >
              <div className="flex items-center gap-2">
                {expanded ? <ChevronDown className="h-4 w-4 text-slate-500" /> : <ChevronRight className="h-4 w-4 text-slate-500" />}
                <span className="font-bold text-sm text-slate-900">{sec.label}</span>
                <span className="text-xs text-slate-500">— {sec.desc}</span>
              </div>
              <div className="flex items-center gap-3 text-xs text-slate-500">
                {secTotal > 0 && <span className="text-red-600 font-semibold">Pending: {fmt(secTotal)}</span>}
                <span>{entries.length} entries</span>
              </div>
            </button>

            {expanded && (
              <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow className="bg-white border-b border-slate-100">
                    {canTick && (() => {
                      const ids = entries.filter(isPayable).flatMap(e => e.ids || [e.ledger_id]);
                      const all = ids.length > 0 && ids.every(id => payLedgerIds.includes(id));
                      return (
                        <TableHead className="w-8">
                          {ids.length > 0 && (
                            <input type="checkbox" checked={all} onChange={() => toggleMany(ids, !all)}
                              className="rounded cursor-pointer" title="Select all unpaid fees in this group"
                              aria-label={`Select all unpaid ${sec.label}`} data-testid={`select-all-${sec.key}`} />
                          )}
                        </TableHead>
                      );
                    })()}
                    <TableHead className="text-[10px] uppercase tracking-wider font-bold text-slate-500">Description</TableHead>
                    <TableHead className="text-[10px] uppercase tracking-wider font-bold text-slate-500">Gross</TableHead>
                    <TableHead className="text-[10px] uppercase tracking-wider font-bold text-slate-500">Discount</TableHead>
                    <TableHead className="text-[10px] uppercase tracking-wider font-bold text-slate-500">Late Fee</TableHead>
                    <TableHead className="text-[10px] uppercase tracking-wider font-bold text-slate-500">Net Due</TableHead>
                    <TableHead className="text-[10px] uppercase tracking-wider font-bold text-slate-500">Due Date</TableHead>
                    <TableHead className="text-[10px] uppercase tracking-wider font-bold text-slate-500">Status</TableHead>
                    <TableHead className="text-[10px] uppercase tracking-wider font-bold text-slate-500 w-[150px]">Action</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {entries.map(entry => (
                    <TableRow
                      key={entry.ledger_id}
                      className={`hover:bg-slate-50 ${entry.status === 'overdue' ? 'bg-red-50/40 border-l-2 border-red-400' : ''}`}
                    >
                      {canTick && (
                        <TableCell className="w-8">
                          {isPayable(entry) && (
                            <input type="checkbox" checked={(entry.ids || [entry.ledger_id]).every(id => payLedgerIds.includes(id))}
                              onChange={() => toggleMany(entry.ids || [entry.ledger_id], !(entry.ids || [entry.ledger_id]).every(id => payLedgerIds.includes(id)))} className="rounded cursor-pointer"
                              aria-label={`Select ${(entry.description || '').replace(' (seeded due)', '')}`}
                              data-testid={`fee-check-${entry.ledger_id}`} />
                          )}
                        </TableCell>
                      )}
                      <TableCell className="text-sm font-medium">
                        {(entry.description || '').replace(' (seeded due)', '')}
                      </TableCell>
                      <TableCell className="text-sm">{fmt(entry.gross_amount)}</TableCell>
                      <TableCell className="text-sm">
                        {entry.concession_amount > 0 ? (
                          <span className="text-green-700" title={entry.concession_reason || 'Discount applied'}>
                            -{fmt(entry.concession_amount)}
                            <span className="block text-[10px] font-normal text-green-600 leading-tight">
                              {entry.concession_reason || 'Discount'}
                            </span>
                          </span>
                        ) : '—'}
                      </TableCell>
                      <TableCell className="text-sm text-red-600">
                        {entry.late_fee_applied > 0 ? `+${fmt(entry.late_fee_applied)}` : '—'}
                        {entry.fine_waived > 0 && (
                          <span className="block text-[10px] font-normal text-green-700 leading-tight">Waived {fmt(entry.fine_waived)}</span>
                        )}
                        {canWaive && entry.late_fee_applied > 0 && entry.status !== 'paid' && (
                          <button type="button" className="block text-[10px] font-semibold text-slate-500 hover:text-slate-900 underline"
                            onClick={() => openWaive(entry)} data-testid={`waive-fine-${entry.ledger_id}`}>Waive</button>
                        )}
                      </TableCell>
                      <TableCell className="font-bold text-sm">
                        {fmt(entry.net_amount)}
                        {entry.amount_paid > 0 && entry.status !== 'paid' && (
                          <p className="text-[10px] font-normal text-blue-600 mt-0.5">
                            Paid {fmt(entry.amount_paid)} · {fmt(entry.remaining_balance ?? (entry.net_amount - entry.amount_paid))} due
                          </p>
                        )}
                      </TableCell>
                      <TableCell className="text-xs text-slate-500">
                        {entry.due_date ? new Date(entry.due_date).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' }) : '—'}
                      </TableCell>
                      <TableCell><StatusBadge status={entry.status} /></TableCell>
                      <TableCell className="w-[150px]">
                        {entry.status === 'paid' ? (
                          <Button variant="ghost" size="sm" className="h-7 px-2 text-xs"
                            onClick={() => (onDownloadEntryReceipt ? onDownloadEntryReceipt(entry, studentId) : onDownloadReceipt(entry.payment_id, entry.ledger_id))}>
                            <Download className="h-3 w-3 mr-1" />PDF
                          </Button>
                        ) : entry.status === 'waived' ? (
                          <span className="text-xs text-slate-400">—</span>
                        ) : readOnly ? (
                          <RazorpayCheckout studentId={studentId} ledgerIds={entry.ids || [entry.ledger_id]} onSuccess={onRazorpaySuccess} onCancel={() => {}} className="h-8 px-3 text-xs">
                            <CreditCard className="h-3 w-3 mr-1" />Pay Now
                          </RazorpayCheckout>
                        ) : (
                          <div className="flex items-center gap-1">
                            <Button size="sm"
                              className="h-7 px-2.5 text-xs bg-orange-500 hover:bg-orange-600 text-white"
                              onClick={() => { setPayLedgerIds(entry.ids || [entry.ledger_id]); onPaySelected && onPaySelected(); }}
                            >
                              <CreditCard className="h-3 w-3 mr-1" />Collect
                            </Button>
                            {entry.amount_paid > 0 && (
                              <Button variant="ghost" size="sm" className="h-7 px-2 text-xs"
                                title="Preview latest receipt"
                                onClick={() => (onDownloadEntryReceipt ? onDownloadEntryReceipt(entry, studentId) : onDownloadReceipt(entry.payment_id, entry.ledger_id))}>
                                <Download className="h-3 w-3 mr-1" />PDF
                              </Button>
                            )}
                          </div>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              </div>
            )}
          </div>
        );
      })}

      {/* Payment history — every fee paid in full, and every part-payment taken on a fee that is not fully paid yet */}
      {(() => {
        const payById = Object.fromEntries((payments || []).map(p => [p.payment_id, p]));
        const paidRows = ['one_time', 'yearly', 'monthly'].flatMap(k => view[k] || [])
          .filter(e => e.status === 'paid')
          .sort((x, y) => String(y.paid_date || '').localeCompare(String(x.paid_date || '')));
        // A fee with money paid but a balance left: one line per payment taken on it (a split or partial payment is listed too).
        const partRows = ['one_time', 'yearly', 'monthly'].flatMap(k => view[k] || [])
          .filter(e => e.status !== 'paid' && (Number(e.amount_paid) || 0) > 0.005)
          .flatMap(e => {
            const bal = Math.max(0, Math.round(((Number(e.net_amount) || 0) - (Number(e.amount_paid) || 0)) * 100) / 100);
            const allocs = (e.payment_allocations || []).filter(a => a.payment_id && Number(a.amount) > 0);
            return (allocs.length ? allocs : [{ payment_id: e.payment_id, amount: e.amount_paid }])
              .map(a => ({ e, payId: a.payment_id, amount: Number(a.amount), partial: true, balance: bal }));
          });
        const historyRows = [
          ...paidRows.map(e => ({ e, payId: e.payment_id, amount: e.amount_paid || e.net_amount, partial: false })),
          ...partRows,
        ].sort((x, y) => String((payById[y.payId] || {}).payment_date || y.e.paid_date || '').localeCompare(String((payById[x.payId] || {}).payment_date || x.e.paid_date || '')));
        if (historyRows.length === 0) return null;
        const dmy = (d) => (d ? (isoToDDMMYYYY(String(d).slice(0, 10)) || d) : '—');
        return (
          <div className="border border-slate-200 rounded-2xl overflow-hidden">
            <div className="px-4 py-3 bg-slate-50 font-bold text-sm text-slate-900 flex flex-wrap items-center justify-between gap-2">
              <span>
                Payment History
                <span className="ml-2 text-xs font-normal text-slate-500">{paidRows.length} paid{partRows.length > 0 ? ` · ${partRows.length} part-payment${partRows.length === 1 ? '' : 's'}` : ''}</span>
              </span>
              {canCombine && (
                <span className="flex items-center gap-2">
                  {combineIds.length > 0 && (
                    <button type="button" className="text-[11px] font-semibold text-slate-500 hover:text-slate-900 underline" onClick={() => setCombineIds([])}>Clear</button>
                  )}
                  <Button size="sm" className="h-8 text-xs" disabled={combineIds.length === 0} data-testid="combine-receipt-btn"
                    onClick={() => onCombinedReceipt(studentId, paidRows.filter(r => combineIds.includes(r.ledger_id)).flatMap(r => r.ids || [r.ledger_id]))}>
                    <Printer className="h-3 w-3 mr-1.5" />
                    {combineIds.length > 0 ? `Print one receipt (${combineIds.length} fee${combineIds.length === 1 ? '' : 's'})` : 'Tick fees to print one receipt'}
                  </Button>
                </span>
              )}
            </div>
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow className="bg-white border-b border-slate-100">
                    {canCombine && (
                      <TableHead className="w-8">
                        <input type="checkbox" className="rounded cursor-pointer" aria-label="Select all paid fees"
                          checked={paidRows.length > 0 && paidRows.every(r => combineIds.includes(r.ledger_id))}
                          onChange={() => setCombineIds(paidRows.every(r => combineIds.includes(r.ledger_id)) ? [] : paidRows.map(r => r.ledger_id))} />
                      </TableHead>
                    )}
                    {['Receipt No.', 'Description', 'Due Date', 'Paid Date', 'Amount', 'Payment Method', 'TXN ID', 'Receipt', ...(canReverse ? ['Reverse'] : [])].map(h => (
                      <TableHead key={h} className="text-[10px] uppercase tracking-wider font-bold text-slate-500">{h}</TableHead>
                    ))}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {historyRows.map(({ e, payId, amount, partial, balance }) => {
                    const pay = payById[payId] || {};
                    return (
                      <TableRow key={`${e.ledger_id}:${payId}`} className="hover:bg-slate-50" data-testid={partial ? `part-row-${e.ledger_id}` : `paid-row-${e.ledger_id}`}>
                        {canCombine && (
                          <TableCell className="w-8">
                            {!partial && (
                              <input type="checkbox" className="rounded cursor-pointer" checked={combineIds.includes(e.ledger_id)}
                                onChange={() => toggleCombine(e.ledger_id)} aria-label={`Include ${(e.description || '').replace(' (seeded due)', '')} on one receipt`}
                                data-testid={`combine-${e.ledger_id}`} />
                            )}
                          </TableCell>
                        )}
                        <TableCell className="text-xs font-mono font-semibold text-slate-900">{(partial ? pay.receipt_number : (e.receipt_number || pay.receipt_number)) || '—'}</TableCell>
                        <TableCell className="text-sm font-medium">
                          {(e.description || '').replace(' (seeded due)', '')}
                          {partial && <span className="ml-2 text-[10px] font-bold uppercase tracking-wider px-1.5 py-0.5 rounded bg-amber-100 text-amber-800">Part payment · {fmt(balance)} still due</span>}
                        </TableCell>
                        <TableCell className="text-xs text-slate-500">{dmy(e.due_date)}</TableCell>
                        <TableCell className="text-sm">{dmy(partial ? pay.payment_date : (e.paid_date || pay.payment_date))}</TableCell>
                        <TableCell className="font-bold text-green-700">{fmt(amount)}</TableCell>
                        <TableCell className="text-sm">{pay.payment_method ? fmtPaymentMethod(pay.payment_method) : '—'}</TableCell>
                        <TableCell className="text-xs text-slate-500">{pay.transaction_id || '—'}</TableCell>
                        <TableCell>
                          <Button variant="ghost" size="sm" className="h-7 px-2 text-xs"
                            onClick={() => (partial || !onDownloadEntryReceipt ? onDownloadReceipt(payId, e.ledger_id) : onDownloadEntryReceipt(e, studentId))}>
                            <Download className="h-3 w-3 mr-1" />PDF
                          </Button>
                        </TableCell>
                        {canReverse && (
                          <TableCell>
                            <Button variant="ghost" size="sm" className="h-7 px-2 text-xs text-red-600 hover:text-red-700"
                              title="Reverse this payment (admin only)" data-testid={`reverse-${e.ledger_id}`}
                              onClick={() => {
                                // Only THIS fee is reversed, even when the receipt covered several fees.
                                const share = partial ? amount : Number((e.payment_allocations || []).find(a => a.payment_id === e.payment_id)?.amount ?? (e.amount_paid || e.net_amount) ?? 0);
                                setRevReason('');
                                setRevDialog({
                                  paymentId: payId, ledgerId: e.ledger_id, receipt: (partial ? pay.receipt_number : (e.receipt_number || pay.receipt_number)) || '',
                                  fees: [{ description: (e.description || '').replace(' (seeded due)', ''), amount: share }],
                                  total: share,
                                });
                              }}>
                              <Undo2 className="h-3 w-3 mr-1" />Reverse
                            </Button>
                          </TableCell>
                        )}
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
          </div>
        );
      })()}

      {/* Reverse a payment (admin only) */}
      <Dialog open={!!revDialog} onOpenChange={(open) => { if (!open && !reversing) setRevDialog(null); }}>
        <DialogContent className="max-w-md max-h-[90vh] flex flex-col gap-3 overflow-hidden" data-testid="reverse-dialog">
          <DialogHeader>
            <DialogTitle>{revDialog?.ledgerId ? 'Reverse this fee?' : 'Reverse this payment?'}</DialogTitle>
            <DialogDescription>Receipt {revDialog?.receipt}</DialogDescription>
          </DialogHeader>
          {revDialog && (
            <div className="space-y-3 text-sm min-h-0 flex-1 overflow-y-auto pr-1">
              <div className="rounded-xl border border-slate-200 bg-slate-50 overflow-hidden">
                <p className="px-3 pt-3 pb-1 text-xs font-bold uppercase tracking-wider text-slate-500">{revDialog.ledgerId ? 'Fee being reversed' : `This payment covered (${revDialog.fees.length} fee${revDialog.fees.length === 1 ? '' : 's'})`}</p>
                <div className="px-3 pb-2 space-y-0.5">
                  {revDialog.fees.map((f, i) => (
                    <div key={i} className="flex justify-between gap-3"><span className="min-w-0">{f.description}</span><span className="font-medium whitespace-nowrap">{fmt(f.amount)}</span></div>
                  ))}
                </div>
                <div className="flex justify-between px-3 py-2 border-t border-slate-200 bg-white font-bold"><span>Total</span><span>{fmt(revDialog.total)}</span></div>
              </div>
              <div>
                <Label className="text-xs font-bold uppercase tracking-wider">Reason <span className="text-red-500">*</span></Label>
                <Input className="mt-1 h-9 text-sm" value={revReason} onChange={e => setRevReason(e.target.value)}
                  placeholder="e.g. Collected from the wrong student" data-testid="reverse-reason" />
              </div>
              <p className="text-amber-800 bg-amber-50 border border-amber-200 rounded-lg p-2 text-xs">
                {revDialog?.ledgerId ? 'Only this fee' : 'These fees'} will go back to <b>unpaid</b>{revDialog?.ledgerId ? '; the other fees on the receipt stay paid' : ''}. The system does <b>not refund any money</b> — if the student should get money back, give it to them yourself (for example in cash).
              </p>
            </div>
          )}
          <DialogFooter className="gap-2 sm:gap-2 pt-1 shrink-0">
            <Button variant="outline" onClick={() => setRevDialog(null)} disabled={reversing}>Cancel</Button>
            <Button className="bg-red-600 hover:bg-red-700 text-white" onClick={submitReversal} disabled={reversing} data-testid="reverse-confirm">
              {reversing ? <Loader2 className="h-3 w-3 mr-2 animate-spin" /> : <Undo2 className="h-3 w-3 mr-2" />}{revDialog?.ledgerId ? "Reverse this fee" : "Reverse payment"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
};

export default FeesPage;
