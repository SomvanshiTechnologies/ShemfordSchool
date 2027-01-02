import React, { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import api from '../lib/api';
import { useSession } from '../contexts/SessionContext';
import ReportDatePicker from './ReportDatePicker';
import { resolveDuration } from '../lib/sessionDates';
import { getCached, setCached, invalidatePrefix } from '../lib/pageCache';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog';
import { Card, CardContent } from './ui/card';
import { Button } from './ui/button';
import { Tabs, TabsList, TabsTrigger } from './ui/tabs';
import { useAuth } from '../contexts/AuthContext';
import { Input } from './ui/input';
import { Label } from './ui/label';
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from './ui/select';
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from './ui/table';
import { Search, Loader2, FileSpreadsheet, FileText, ChevronLeft, ChevronRight } from 'lucide-react';
import { toast } from 'sonner';

// ─── Small helpers ───────────────────────────────────────────────────────────

// Use "Rs." rather than the Rs. glyph — Excel's HTML-as-xls reader falls back
// to Windows-1252 and renders the 3-byte UTF-8 Rs. as tofu in downloaded files.
const inr = (n) => (n == null || isNaN(n) ? '—' : `Rs. ${Number(n).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`);

// Display dates as DD/MM/YYYY. Backend stores YYYY-MM-DD strings.
const fmtDate = (s) => {
  if (!s) return '—';
  const m = String(s).match(/^(\d{4})-(\d{2})-(\d{2})/);
  return m ? `${m[3]}/${m[2]}/${m[1]}` : String(s);
};

// Match the labels used in the Fees Type filter dropdown so column ↔ filter stay aligned
const FEE_TYPE_LABELS = { one_time: 'One Time', monthly: 'Monthly', yearly: 'Yearly' };
const fmtFeeType = (v) => FEE_TYPE_LABELS[v] || v || '—';

// Backend returns a comma-joined list of fee_type slugs (e.g. "monthly, one_time").
// Re-format each slug through the same label map and re-join for display.
const fmtFeeTypeList = (v) => {
  if (!v) return '—';
  const parts = String(v).split(',').map((p) => p.trim()).filter(Boolean);
  if (!parts.length) return '—';
  return parts.map((p) => FEE_TYPE_LABELS[p] || p).join(', ');
};

const csvCell = (v) => {
  const s = v == null ? '' : String(v);
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
};

const downloadBlob = (content, mime, filename) => {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = filename; document.body.appendChild(a); a.click();
  document.body.removeChild(a); URL.revokeObjectURL(url);
};

// Render a tabular HTML preview of the report rows in a new browser tab.
// Browsers can't natively preview XLSX, so we render an Excel-styled HTML page
// the user can view, copy from, or print/save as PDF themselves.
const escapeHtml = (v) => {
  if (v == null) return '';
  return String(v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
};

const PREVIEW_SPLASH = `<!doctype html><html><head><meta charset="utf-8"><title>Loading report…</title>
<style>body{font-family:Segoe UI,Arial,sans-serif;margin:0;display:flex;align-items:center;justify-content:center;height:100vh;background:#f8fafc;color:#475569}
.box{text-align:center}.spin{display:inline-block;width:28px;height:28px;border:3px solid #e2e8f0;border-top-color:#E88A1A;border-radius:50%;animation:r 0.8s linear infinite;margin-bottom:10px}
@keyframes r{to{transform:rotate(360deg)}}</style></head>
<body><div class="box"><div class="spin"></div><div>Preparing report…</div></div></body></html>`;

const openExcelPreview = (rows, columns, title) => {
  // 1. Open the tab synchronously so the browser doesn't block it as a pop-up
  //    and the user sees the new tab appear instantly.
  const w = window.open('', '_blank');
  if (!w) { toast.error('Pop-up blocked — allow pop-ups to view the report'); return; }
  w.document.write(PREVIEW_SPLASH); w.document.close();

  if (!rows || rows.length === 0) {
    w.document.body.innerHTML = '<div style="font-family:Arial;padding:40px;color:#64748b;text-align:center">No data to preview — load the report first.</div>';
    return;
  }
  const cols = columns || [];

  // 2. Defer the heavy HTML build/inject to the next tick so the splash actually
  //    paints (otherwise the synchronous string-build can hold the main thread).
  setTimeout(() => {
    const head = `<tr>${cols.map(c => `<th>${escapeHtml(c.label)}</th>`).join('')}</tr>`;
    const body = rows.map(r =>
      `<tr>${cols.map(c => {
        let v = c.render ? c.render(r) : c.value(r);
        if (v != null && typeof v === 'object') v = c.value(r);   // a React element cannot be written into the sheet
        return `<td>${escapeHtml(v ?? '')}</td>`;
      }).join('')}</tr>`
    ).join('');
    const safeFile = String(title).toLowerCase().replace(/\s+/g, '-').replace(/[^a-z0-9-]/g, '');
    const html = `<!doctype html><html><head><meta charset="utf-8"><title>${escapeHtml(title)}</title>
      <style>
        body{font-family:'Segoe UI',Arial,sans-serif;margin:0;padding:0;color:#0f172a;background:#f8fafc}
        .banner{background:#0F172A;color:#fff;padding:14px 24px;font-size:18px;font-weight:700;text-align:center}
        .subtitle{background:#E88A1A;color:#fff;padding:8px 24px;font-size:13px;font-weight:600;text-align:center}
        .toolbar{display:flex;gap:8px;justify-content:flex-end;padding:10px 24px;background:#fff;border-bottom:1px solid #e2e8f0;position:sticky;top:0;z-index:10}
        .toolbar button{font:600 12px 'Segoe UI',Arial,sans-serif;background:#0F172A;color:#fff;border:0;border-radius:6px;padding:8px 14px;cursor:pointer;display:inline-flex;align-items:center;gap:6px}
        .toolbar button.alt{background:#E88A1A}
        .toolbar button:hover{opacity:.9}
        .meta{padding:6px 24px;font-size:11px;color:#64748b;text-align:right}
        .wrap{padding:0 24px 24px;overflow-x:auto}
        table{border-collapse:collapse;width:100%;background:#fff;font-size:12px;box-shadow:0 1px 3px rgba(0,0,0,.05)}
        th{background:#0F172A;color:#fff;padding:10px 8px;text-align:left;font-weight:600;border:1px solid #1e293b}
        td{padding:8px;border:1px solid #e2e8f0;white-space:nowrap}
        tr:nth-child(even) td{background:#f8fafc}
        @media print{.toolbar{display:none}.banner,.subtitle,.meta{background:#fff !important;color:#0f172a !important}}
      </style></head>
      <body>
        <div class="banner">Shemford Futuristic School</div>
        <div class="subtitle">${escapeHtml(title)}</div>
        <div class="toolbar">
          <button onclick="window.print()">🖨 Print</button>
          <button class="alt" id="dl-xls">⬇ Download Excel</button>
        </div>
        <script>
          document.getElementById('dl-xls').addEventListener('click', function () {
            var tbl = document.querySelector('table').outerHTML;
            var html = '<html><head><meta charset="utf-8"></head><body>' + tbl + '</body></html>';
            // Prepend a UTF-8 BOM so Excel decodes non-ASCII correctly (Excel
            // otherwise falls back to Windows-1252 when reading .xls HTML files).
            var blob = new Blob(['﻿', html], { type: 'application/vnd.ms-excel' });
            var url = URL.createObjectURL(blob);
            var a = document.createElement('a');
            a.href = url;
            a.download = '${safeFile}.xls';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            setTimeout(function () { URL.revokeObjectURL(url); }, 500);
          });
        </script>
        <div class="wrap"><table>${head}${body}</table></div>
      </body></html>`;
    try {
      w.document.open();
      w.document.write(html);
      w.document.close();
    } catch (_) { /* tab closed during build — ignore */ }
  }, 0);
};

const ExportBar = ({ apiPath, params, filename, rows, columns, title }) => {
  const [busy, setBusy] = useState(false);
  // PDF: open a tab IMMEDIATELY with a splash, fetch the blob, then swap the
  // tab to the blob URL. The user sees the new tab appear instantly even
  // though the backend takes a moment to render the PDF.
  const openPdf = async () => {
    const w = window.open('', '_blank');
    if (!w) { toast.error('Pop-up blocked — allow pop-ups to view the report'); return; }
    w.document.write(PREVIEW_SPLASH); w.document.close();
    setBusy(true);
    try {
      const res = await api.get(`${apiPath}/pdf`, { params, responseType: 'blob' });
      const url = URL.createObjectURL(new Blob([res.data], { type: 'application/pdf' }));
      try { w.location.replace(url); } catch (_) { /* tab closed */ }
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch (err) {
      try { w.document.body.innerHTML = `<div style="font-family:Arial;padding:40px;color:#dc2626;text-align:center">Failed to load PDF.</div>`; } catch (_) {}
      toast.error(err.response?.data?.detail || 'Failed to open PDF');
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex items-center gap-1 ml-auto">
      <Button type="button" size="sm" variant="outline" className="h-8 gap-1.5" title="Open Excel preview"
        disabled={busy} onClick={() => openExcelPreview(rows || [], columns || [], title || 'Report')}>
        <FileSpreadsheet className="h-3.5 w-3.5" />
        <span className="text-xs">Excel</span>
      </Button>
      <Button type="button" size="sm" variant="outline" className="h-8 gap-1.5" title="Open PDF preview"
        disabled={busy} onClick={openPdf}>
        {busy
          ? <Loader2 className="h-3.5 w-3.5 animate-spin" />
          : <FileText className="h-3.5 w-3.5" />}
        <span className="text-xs">PDF</span>
      </Button>
    </div>
  );
};


// ─── Shared filter helpers ───────────────────────────────────────────────────

const DURATIONS = [
  { value: 'today', label: 'Today' },
  { value: 'yesterday', label: 'Yesterday' },
  { value: 'this_week', label: 'This Week' },
  { value: 'last_week', label: 'Last Week' },
  { value: 'this_month', label: 'This Month' },
  { value: 'last_month', label: 'Last Month' },
  { value: 'this_year', label: 'This Year' },
  { value: 'all_time', label: 'All Time' },
  { value: 'custom', label: 'Custom Range' },
];

// Specific fee categories for the reports filter: 12 calendar months of
// tuition (matched by due-date month, any year) + each fee component.
// Value format: "tuition:MM" for a month, or a bare fee_component id.
const FEE_TYPES = [
  { value: 'tuition', label: 'Tuition + E-Learning Fee' },
  { value: 'admission', label: 'Admission Fee' },
  { value: 'registration', label: 'Registration Fee' },
  { value: 'annual_charge', label: 'Annual Charge' },
  { value: 'activity_fee', label: 'Activity Fee' },
  { value: 'exam_fee', label: 'Exam Fee' },
  { value: 'lab_fee', label: 'Lab Fee' },
  { value: 'ai_robotics_fee', label: 'AI & Robotics Fee' },
  { value: 'caution_deposit', label: 'Caution Deposit' },
  { value: 'upgradation', label: 'Upgradation Fee' },
];

// Convert a FEE_TYPES value into backend query params.
// "tuition:04" → { fee_component: 'tuition', fee_month: '04' }
// "exam_fee"   → { fee_component: 'exam_fee' }
const feeCategoryParams = (value) => {
  if (!value) return {};
  if (value.includes(':')) {
    const [comp, mm] = value.split(':');
    return { fee_component: comp, fee_month: mm };
  }
  return { fee_component: value };
};

// Payment methods recorded on FeePayment.payment_method
const PAYMENT_METHODS = [
  { value: 'cash', label: 'Cash' },
  { value: 'online', label: 'Online' },
  { value: 'upi', label: 'UPI' },
  { value: 'cheque', label: 'Cheque' },
  { value: 'bank_transfer', label: 'Bank Transfer' },
  { value: 'pos_terminal', label: 'POS Terminal (Ezetap)' },
  { value: 'split', label: 'Split (Cash + Online)' },
];

// The filter lists the payment methods the application really has: the admin-managed list (Settings → Payment Methods) plus any
// method that appears on a recorded payment. The static list above is only the fallback if the request fails.
// The people who have collected fees (for the Collect By filter).
const useCollectors = () => {
  const [list, setList] = useState([]);
  useEffect(() => {
    let live = true;
    api.get('/fees/reports/collectors').then((r) => { if (live) setList(Array.isArray(r.data) ? r.data : []); }).catch(() => {});
    return () => { live = false; };
  }, []);
  return list;
};

const roleLabel = (r) => (r ? r.charAt(0).toUpperCase() + r.slice(1) : '');
// What is sent as collected_by: the chosen person, else everyone of the chosen role (their ids, comma separated), else nothing.
const collectedByParam = (f, collectors) => {
  if (f.collected_by) return f.collected_by;
  if (f.collector_role) return collectors.filter((c) => c.role === f.collector_role).map((c) => c.user_id).join(',') || 'none';
  return '';
};
// User Role, then Collect By (only the people of that role).
const CollectByFields = ({ collectors, filters, setFilters }) => {
  const roles = [...new Set(collectors.map((c) => c.role).filter(Boolean))].sort();
  const people = collectors.filter((c) => !filters.collector_role || c.role === filters.collector_role);
  return (
    <>
      <div>
        <Label className="text-[10px] font-bold uppercase tracking-wider">User Role</Label>
        <Select value={filters.collector_role || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, collector_role: v === 'all' ? '' : v, collected_by: '' }))}>
          <SelectTrigger className="h-9 text-sm mt-1" data-testid="collector-role-filter"><SelectValue placeholder="Select" /></SelectTrigger>
          <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
            <SelectItem value="all">All Roles</SelectItem>
            {roles.map((r) => <SelectItem key={r} value={r}>{roleLabel(r)}</SelectItem>)}
          </SelectContent>
        </Select>
      </div>
      <div>
        <Label className="text-[10px] font-bold uppercase tracking-wider">Collect By</Label>
        <Select value={filters.collected_by || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, collected_by: v === 'all' ? '' : v }))}>
          <SelectTrigger className="h-9 text-sm mt-1" data-testid="collect-by-filter"><SelectValue placeholder="Select" /></SelectTrigger>
          <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
            <SelectItem value="all">{filters.collector_role ? `All ${roleLabel(filters.collector_role)}s` : 'Everyone'}</SelectItem>
            {people.map((c) => <SelectItem key={c.user_id} value={c.user_id}>{c.name}</SelectItem>)}
          </SelectContent>
        </Select>
      </div>
    </>
  );
};

const usePaymentMethodOptions = () => {
  const [opts, setOpts] = useState(PAYMENT_METHODS);
  useEffect(() => {
    let live = true;
    api.get('/fees/reports/payment-methods')
      .then((r) => { if (live && Array.isArray(r.data) && r.data.length) setOpts(r.data); })
      .catch(() => {});
    return () => { live = false; };
  }, []);
  return opts;
};

// ─── Collection Report ───────────────────────────────────────────────────────

// 11th & 12th use stream sections (Science/Humanities) instead of the colour
// sections used by lower classes.
const sectionOptionsFor = (className, sections) =>
  ['11th', '12th'].includes(className) ? ['Science', 'Humanities'] : sections;

const COLLECTION_DEFAULTS = {
  duration: 'all_time', start_date: '', end_date: '',
  class_name: '', section: '', fee_type: '', payment_method: '', collected_by: '', collector_role: '',
};

// Convert "2026-04" → "April 2026"; "2025-26" → "2025-26"
const fmtPeriod = (s, rollup) => {
  if (!s) return '—';
  if (rollup === 'yearly') return s;
  const m = String(s).match(/^(\d{4})-(\d{2})$/);
  if (!m) return s;
  const months = ['January','February','March','April','May','June','July','August','September','October','November','December'];
  return `${months[parseInt(m[2], 10) - 1]} ${m[1]}`;
};

const CollectionReport = ({ classes, sections }) => {
  const paymentMethods = usePaymentMethodOptions();
  const collectors = useCollectors();
  const { viewSession, sessionBounds, sessionToday } = useSession();
  const [filters, setFilters] = useState(COLLECTION_DEFAULTS);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [searchTerm, setSearchTerm] = useState('');
  const [searched, setSearched] = useState(false);

  const runFetch = async (f) => {
    // Resolve the duration to a concrete range anchored to the session, then
    // send it as a custom range so the backend never anchors to the live clock.
    const range = resolveDuration(f.duration, sessionToday, sessionBounds, { start: f.start_date, end: f.end_date });
    const params = {
      ...(viewSession && { academic_year: f.duration === 'custom' ? 'all' : viewSession }),
      ...(range ? { duration: 'custom', start_date: range.start, end_date: range.end } : { duration: 'all_time' }),
      ...(f.class_name && { class_name: f.class_name }),
      ...(f.section && { section: f.section }),
      ...feeCategoryParams(f.fee_type),
      ...(f.payment_method && { payment_method: f.payment_method }),
      ...(collectedByParam(f, collectors) && { collected_by: collectedByParam(f, collectors) }),
    };
    const cacheKey = 'fees-collection:' + JSON.stringify(params);

    // SWR-style: show cached data instantly, refresh in background
    const cached = getCached(cacheKey);
    if (cached) {
      setRows(cached);
      setSearched(true);
      setLoading(false);
    } else {
      setLoading(true);
    }

    try {
      const res = await api.get('/fees/reports/collection', { params });
      const data = Array.isArray(res.data) ? res.data : [];
      setRows(data);
      setSearched(true);
      setCached(cacheKey, data);
    } catch (err) {
      if (!cached) toast.error(err.response?.data?.detail || 'Failed to load report');
    } finally {
      setLoading(false);
    }
  };

  const fetchData = useCallback(() => runFetch(filters), [filters]);
  // Clear Filters → reset to defaults AND show the default (all-time) view
  const clearAndFetch = () => { setFilters(COLLECTION_DEFAULTS); runFetch(COLLECTION_DEFAULTS); };

  // Apply filters instantly: refetch whenever any filter (or the session)
  // changes. A short debounce coalesces rapid changes; an incomplete custom
  // date range is skipped until both ends are set.
  useEffect(() => {
    if (filters.duration === 'custom' && (!filters.start_date || !filters.end_date)) return;
    const t = setTimeout(() => runFetch(filters), 150);
    return () => clearTimeout(t);
    /* eslint-disable-next-line */
  }, [filters, viewSession]);

  // Build the param object the way the backend expects — used for both fetching
  // and for the Excel/PDF export URLs.
  const exportParams = useMemo(() => {
    const range = resolveDuration(filters.duration, sessionToday, sessionBounds, { start: filters.start_date, end: filters.end_date });
    return {
      ...(viewSession && { academic_year: filters.duration === 'custom' ? 'all' : viewSession }),
      ...(range ? { duration: 'custom', start_date: range.start, end_date: range.end } : { duration: 'all_time' }),
      ...(filters.class_name && { class_name: filters.class_name }),
      ...(filters.section && { section: filters.section }),
      ...feeCategoryParams(filters.fee_type),
      ...(filters.payment_method && { payment_method: filters.payment_method }),
      ...(collectedByParam(filters, collectors) && { collected_by: collectedByParam(filters, collectors) }),
    };
  }, [filters, collectors, viewSession, sessionBounds, sessionToday]);

  const columns = useMemo(() => [
    { key: 'admission',       label: 'Admission No',     value: (r) => r.admission_number },
    { key: 'name',            label: 'Student Name',     value: (r) => r.student_name },
    { key: 'mobile',          label: 'Mobile Number',    value: (r) => r.mobile },
    { key: 'class',           label: 'Class (Section)',  value: (r) => r.class_section },
    { key: 'fee_types',       label: 'Fees Type',        value: (r) => fmtFeeTypeList(r.fee_types) },
    { key: 'due_date',        label: 'Due Date',         value: (r) => fmtDate(r.due_date), render: (r) => fmtDate(r.due_date) },
    { key: 'last',            label: 'Last Payment',     value: (r) => fmtDate(r.last_payment_date), render: (r) => fmtDate(r.last_payment_date) },
    { key: 'collected_by',    label: 'Collected By',     value: (r) => r.collected_by || '—' },
    { key: 'receipts',        label: 'Receipt No',       value: (r) => r.receipt_numbers || '—' },
    { key: 'mode',            label: 'Mode',             value: (r) => r.payment_modes || '—' },
    { key: 'txn',             label: 'Transaction ID',   value: (r) => r.transaction_ids || '—' },
    { key: 'total_collected', label: 'Total Paid (Rs.)',   value: (r) => r.total_collected, render: (r) => inr(r.total_collected) },
  ], []);

  const filtered = useMemo(() => {
    if (!searchTerm) return rows;
    const s = searchTerm.toLowerCase();
    return rows.filter((r) =>
      Object.values(r).some((v) => v != null && String(v).toLowerCase().includes(s))
    );
  }, [rows, searchTerm]);

  const totalCount = filtered.length;
  // Rows are one per (student, fee type), so count distinct students separately.
  const studentCount = useMemo(() => new Set(filtered.map((r) => r.admission_number || r.student_name)).size, [filtered]);
  const totalPaid = useMemo(() => filtered.reduce((s, r) => s + (r.total_collected || 0), 0), [filtered]);

  return (
    <div className="space-y-4">
      {/* Filters */}
      <Card>
        <CardContent className="p-4 space-y-3">
          <div className="text-sm font-semibold pb-2 border-b border-slate-100">Select Criteria</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-x-4 gap-y-3">
            <div>
              <Label className="text-[10px] font-bold uppercase tracking-wider">Search Duration <span className="text-red-500">*</span></Label>
              <Select value={filters.duration} onValueChange={(v) => setFilters((f) => ({ ...f, duration: v }))}>
                <SelectTrigger className="h-9 text-sm mt-1"><SelectValue /></SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>{DURATIONS.map((d) => <SelectItem key={d.value} value={d.value}>{d.label}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div>
              <Label className="text-[10px] font-bold uppercase tracking-wider">Class</Label>
              <Select value={filters.class_name || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, class_name: v === 'all' ? '' : v, section: '' }))}>
                <SelectTrigger className="h-9 text-sm mt-1"><SelectValue placeholder="Select" /></SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}><SelectItem value="all">All Classes</SelectItem>{classes.map((c) => <SelectItem key={c.name || c} value={c.name || c}>Class {c.name || c}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div>
              <Label className="text-[10px] font-bold uppercase tracking-wider">Section</Label>
              <Select value={filters.section || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, section: v === 'all' ? '' : v }))}>
                <SelectTrigger className="h-9 text-sm mt-1"><SelectValue placeholder="Select" /></SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}><SelectItem value="all">All Sections</SelectItem>{sectionOptionsFor(filters.class_name, sections).map((s) => <SelectItem key={s} value={s}>{s}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div>
              <Label className="text-[10px] font-bold uppercase tracking-wider">Fees Type</Label>
              <Select value={filters.fee_type || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, fee_type: v === 'all' ? '' : v }))}>
                <SelectTrigger className="h-9 text-sm mt-1"><SelectValue placeholder="Select" /></SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                  <SelectItem value="all">All Types</SelectItem>
                  {FEE_TYPES.map((t) => <SelectItem key={t.value} value={t.value}>{t.label}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label className="text-[10px] font-bold uppercase tracking-wider">Payment Method</Label>
              <Select value={filters.payment_method || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, payment_method: v === 'all' ? '' : v }))}>
                <SelectTrigger className="h-9 text-sm mt-1"><SelectValue placeholder="Select" /></SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                  <SelectItem value="all">All Methods</SelectItem>
                  {paymentMethods.map((m) => <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <CollectByFields collectors={collectors} filters={filters} setFilters={setFilters} />
          </div>

          {filters.duration === 'custom' && (
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label className="text-[10px] font-bold uppercase tracking-wider">Start Date</Label>
                <div className="mt-1"><ReportDatePicker value={filters.start_date} onChange={(v) => setFilters((f) => ({ ...f, start_date: v }))} /></div>
              </div>
              <div>
                <Label className="text-[10px] font-bold uppercase tracking-wider">End Date</Label>
                <div className="mt-1"><ReportDatePicker value={filters.end_date} onChange={(v) => setFilters((f) => ({ ...f, end_date: v }))} /></div>
              </div>
            </div>
          )}

          <div className="flex justify-end gap-2 pt-3 border-t border-slate-100">
            <Button type="button" variant="outline" onClick={clearAndFetch} disabled={loading} className="h-9">
              Clear Filters
            </Button>
            <Button type="button" onClick={fetchData} disabled={loading} className="h-9">
              {loading ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Search className="h-4 w-4 mr-2" />}
              Search
            </Button>
          </div>
        </CardContent>
      </Card>

      {/* Search bar — own row, between filter card and report */}
      <div className="relative max-w-md">
        <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
        <Input className="pl-9 h-9 text-sm" placeholder="Search in results…" value={searchTerm} onChange={(e) => setSearchTerm(e.target.value)} />
      </div>

      {/* Report */}
      <Card>
        <CardContent className="p-4">
          <div className="flex items-center gap-3 mb-3">
            <h3 className="text-sm font-semibold">Fees Collection Report</h3>
            {searched && totalCount > 0 && (
              <span className="text-xs text-muted-foreground">
                {studentCount} students · {totalCount} fee lines · <strong className="text-green-700">{inr(totalPaid)}</strong> collected
              </span>
            )}
            <ExportBar apiPath="/fees/reports/collection" params={exportParams} filename="fees-collection-report" rows={filtered} columns={columns} title="Fees Collection Report" />
          </div>

          <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  {columns.map((c) => <TableHead key={c.label} className="text-[10px] uppercase tracking-wider">{c.label}</TableHead>)}
                </TableRow>
              </TableHeader>
              <TableBody>
                {loading ? (
                  <TableRow><TableCell colSpan={columns.length} className="text-center py-8"><Loader2 className="h-5 w-5 animate-spin inline" /></TableCell></TableRow>
                ) : !searched ? (
                  <TableRow><TableCell colSpan={columns.length} className="text-center text-muted-foreground py-8">Select filters and click <span className="font-semibold">Search</span> to load the report.</TableCell></TableRow>
                ) : filtered.length === 0 ? (
                  <TableRow><TableCell colSpan={columns.length} className="text-center py-8">
                    <div className="text-pink-500">No data available in table</div>
                    <div className="text-xs text-muted-foreground mt-2">
                      No data available.
                    </div>
                  </TableCell></TableRow>
                ) : filtered.map((r, i) => (
                  <TableRow key={`${r.payment_id}-${i}`}>
                    {columns.map((c) => <TableCell key={c.label} className="text-sm">{c.render ? c.render(r) : c.value(r)}</TableCell>)}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </CardContent>
      </Card>
    </div>
  );
};

// ─── Due Fees Report ─────────────────────────────────────────────────────────

const COLLECTION_COLUMNS = [
  { label: 'Date',            value: (r) => fmtDate(r.payment_date) },
  { label: 'Receipt No',      value: (r) => r.receipt_number },
  { label: 'Admission No',    value: (r) => r.admission_number },
  { label: 'Student Name',    value: (r) => r.student_name },
  { label: 'Class (Section)', value: (r) => r.class_section },
  { label: 'Fee Heads',       value: (r) => r.fee_heads },
  { label: 'Mode',            value: (r) => r.payment_mode },
  { label: 'Transaction ID',  value: (r) => r.transaction_id || '—' },
  { label: 'Amount (Rs.)',    value: (r) => r.amount, render: (r) => inr(r.amount) },
];
const DAILY_COLUMNS = [
  { label: 'Receipt No',      value: (r) => r.receipt_number },
  { label: 'Date',            value: (r) => fmtDate(r.payment_date) },
  { label: 'Admission No',    value: (r) => r.admission_number },
  { label: 'Student Name',    value: (r) => r.student_name },
  { label: 'Class (Section)', value: (r) => r.class_section },
  { label: 'Fee Heads',       value: (r) => r.fee_heads },
  { label: 'Mode',            value: (r) => r.payment_mode },
  { label: 'Collected By',    value: (r) => r.collected_by || '—' },
  { label: 'Amount (Rs.)',    value: (r) => r.amount, render: (r) => inr(r.amount) },
];
const BALANCE_COLUMNS = [
  { label: 'Admission No',    value: (r) => r.admission_number },
  { label: 'Student Name',    value: (r) => r.student_name },
  { label: 'Mobile',          value: (r) => r.mobile || '—' },
  { label: 'Class (Section)', value: (r) => r.class_section },
  { label: 'Status',          value: (r) => r.student_status },
  { label: 'Fees (Rs.)',      value: (r) => r.gross, render: (r) => inr(r.gross) },
  { label: 'Discount (Rs.)',  value: (r) => r.discount, render: (r) => inr(r.discount) },
  { label: 'Fine (Rs.)',      value: (r) => r.fine, render: (r) => inr(r.fine) },
  { label: 'Paid (Rs.)',      value: (r) => r.paid, render: (r) => inr(r.paid) },
  { label: 'Balance (Rs.)',   value: (r) => r.balance, render: (r) => inr(r.balance) },
];
const BALANCE_REMARK_COLUMNS = [
  ...BALANCE_COLUMNS,
  { label: 'Remark',    value: (r) => r.remark || '—' },
  { label: 'Remark By', value: (r) => r.remark_by || '—' },
  { label: 'Remark On', value: (r) => (r.remark_on ? fmtDate(r.remark_on) : '—') },
];
const STATEMENT_COLUMNS = [
  { label: 'Date',          value: (r) => fmtDate(r.date) },
  { label: 'Particulars',   value: (r) => r.particulars },
  { label: 'Receipt No',    value: (r) => r.reference || '—' },
  { label: 'Debit (Rs.)',   value: (r) => r.debit, render: (r) => (r.debit > 0 ? inr(r.debit) : '—') },
  { label: 'Credit (Rs.)',  value: (r) => r.credit, render: (r) => (r.credit > 0 ? inr(r.credit) : '—') },
  { label: 'Balance (Rs.)', value: (r) => r.balance, render: (r) => inr(r.balance) },
];
const BALANCE_STATEMENT_COLUMNS = [
  { label: 'Fee',           value: (r) => r.fee },
  { label: 'Due Date',      value: (r) => fmtDate(r.due_date) },
  { label: 'Status',        value: (r) => r.status },
  { label: 'Fees (Rs.)',    value: (r) => r.gross, render: (r) => inr(r.gross) },
  { label: 'Discount (Rs.)', value: (r) => r.discount, render: (r) => (r.discount > 0 ? inr(r.discount) : '—') },
  { label: 'Fine (Rs.)',    value: (r) => r.fine, render: (r) => (r.fine > 0 ? inr(r.fine) : '—') },
  { label: 'Paid (Rs.)',    value: (r) => r.paid, render: (r) => (r.paid > 0 ? inr(r.paid) : '—') },
  { label: 'Balance (Rs.)', value: (r) => r.balance, render: (r) => inr(r.balance) },
];
const PAYROLL_COLUMNS = [
  { label: 'Month',        value: (r) => r.month },
  { label: 'Employee',     value: (r) => r.employee_name },
  { label: 'Designation',  value: (r) => r.designation || '—' },
  { label: 'Gross (Rs.)',  value: (r) => r.gross, render: (r) => inr(r.gross) },
  { label: 'LWP (Rs.)',    value: (r) => r.lwp, render: (r) => inr(r.lwp) },
  { label: 'PF (Rs.)',     value: (r) => r.pf, render: (r) => inr(r.pf) },
  { label: 'ESI (Rs.)',    value: (r) => r.esi, render: (r) => inr(r.esi) },
  { label: 'TDS (Rs.)',    value: (r) => r.tds, render: (r) => inr(r.tds) },
  { label: 'Other (Rs.)',  value: (r) => r.other, render: (r) => inr(r.other) },
  { label: 'Net Pay (Rs.)', value: (r) => r.net, render: (r) => inr(r.net) },
  { label: 'Status',       value: (r) => r.status },
  { label: 'Paid On',      value: (r) => fmtDate(r.paid_on) },
];

const entryColumns = (party) => [
  { label: 'Date',        value: (r) => fmtDate(r.date) },
  { label: 'Group',       value: (r) => r.group },
  { label: 'Description', value: (r) => r.description || '—' },
  { label: party,         value: (r) => r.party || '—' },
  { label: 'Mode',        value: (r) => r.payment_mode },
  { label: 'Reference',   value: (r) => r.reference || '—' },
  { label: 'Amount (Rs.)', value: (r) => r.amount, render: (r) => inr(r.amount) },
  { label: 'Status',      value: (r) => r.status },
];
const GROUP_COLUMNS = [
  { label: 'Group',        value: (r) => r.group },
  { label: 'Entries',      value: (r) => r.entries },
  { label: 'Amount (Rs.)', value: (r) => r.amount, render: (r) => inr(r.amount) },
  { label: 'Share',        value: (r) => r.share },
];
const DUE_FEE_COLUMNS = [
  { label: 'Admission No.', value: (r) => r.admission_number },
  { label: 'Student Name',  value: (r) => r.student_name },
  { label: 'Class',         value: (r) => r.class_section },
  { label: 'Fee Type',      value: (r) => r.fee_type },
  { label: 'Total Fee',     value: (r) => r.total_fee, render: (r) => inr(r.total_fee) },
  { label: 'Paid Amount',   value: (r) => r.paid,      render: (r) => inr(r.paid) },
  { label: 'Discount',      value: (r) => r.discount,  render: (r) => inr(r.discount) },
  { label: 'Fine',          value: (r) => r.fine,      render: (r) => inr(r.fine) },
  { label: 'Balance Due',   value: (r) => r.balance,   render: (r) => inr(r.balance) },
];
const PAYMENT_COLUMNS = [
  { label: 'Payment ID',    value: (r) => (r.payment_id === 'UNPAID' ? 'Unpaid' : r.payment_id),
    render: (r) => (r.payment_id === 'UNPAID' ? <span className="text-[10px] font-bold uppercase tracking-wider px-1.5 py-0.5 rounded bg-red-100 text-red-700">Unpaid</span> : <span className="font-mono text-xs">{r.payment_id}</span>) },
  { label: 'Date',          value: (r) => (r.is_subtotal ? '' : fmtDate(r.date)), render: (r) => (r.is_subtotal ? '' : fmtDate(r.date)) },
  { label: 'Admission No.', value: (r) => r.admission_number },
  { label: 'Student Name',  value: (r) => r.student_name },
  { label: 'Class',         value: (r) => r.class_section },
  { label: 'Fee Type',      value: (r) => r.fee_type },
  { label: 'Collect By',    value: (r) => r.collect_by },
  { label: 'Payment Mode',  value: (r) => r.payment_mode },
  { label: 'Paid Amount',   value: (r) => r.paid_amount, render: (r) => inr(r.paid_amount) },
  { label: 'Discount',      value: (r) => r.discount,    render: (r) => inr(r.discount) },
  { label: 'Fine',          value: (r) => r.fine,        render: (r) => inr(r.fine) },
  { label: 'Total',         value: (r) => r.total,       render: (r) => inr(r.total) },
];
const GROUP_BY_DUE = { key: 'group_by', label: 'Group By', def: '', choices: [
  { value: '', label: 'No grouping' }, { value: 'class', label: 'Class' }, { value: 'fee_type', label: 'Fee Type' }, { value: 'student', label: 'Student' }] };
const GROUP_BY_PAYMENT = { key: 'group_by', label: 'Group By', def: '', choices: [
  { value: '', label: 'No grouping' }, { value: 'date', label: 'Date' }, { value: 'class', label: 'Class' }, { value: 'fee_type', label: 'Fee Type' },
  { value: 'collected_by', label: 'Collected By' }, { value: 'payment_mode', label: 'Payment Mode' }, { value: 'student', label: 'Student' }] };
const PAYMENT_STATUS = { key: 'payment_status', label: 'Payment Status', def: 'all', choices: [
  { value: 'all', label: 'All' }, { value: 'paid', label: 'Paid' }, { value: 'unpaid', label: 'Unpaid' }] };
const STATUS_OPTION = { key: 'status', label: 'Entries', def: 'active', choices: [{ value: 'active', label: 'Active' }, { value: 'cancelled', label: 'Cancelled' }, { value: 'all', label: 'All' }] };

const sumOf = (rows, k) => rows.reduce((s, r) => s + (r[k] || 0), 0);

const EXTRA_REPORTS = {
  onlineAdmission: {
    title: 'Online Admission Fees Collection Report', apiPath: '/fees/reports/online-admission-collection', filename: 'online-admission-collection-report',
    columns: COLLECTION_COLUMNS, collectedBy: true,
    dateNote: 'Online / card-machine payments, counting only the admission-time fees (Registration, Admission, Caution Deposit).',
    summary: (rows) => <>{rows.length} {rows.length === 1 ? 'payment' : 'payments'} · <strong className="text-green-700">{inr(sumOf(rows, 'amount'))}</strong> admission fees collected online</>,
  },
  daily: {
    title: 'Daily Collection Report', apiPath: '/fees/reports/daily-collection', filename: 'daily-collection-report',
    columns: DAILY_COLUMNS, paymentMethod: true, collectedBy: true, defaultDuration: 'today',
    summary: (rows) => {
      const modes = {};
      rows.forEach((r) => { const m = (r.payment_mode || '').split(' (')[0]; modes[m] = (modes[m] || 0) + r.amount; });
      return <>{rows.length} {rows.length === 1 ? 'receipt' : 'receipts'} · <strong className="text-green-700">{inr(sumOf(rows, 'amount'))}</strong> collected ({Object.entries(modes).map(([m, a]) => `${m} ${inr(a)}`).join(', ')})</>;
    },
  },
  balance: {
    title: 'Balance Fees Report', apiPath: '/fees/reports/balance', filename: 'balance-fees-report', columns: BALANCE_COLUMNS,
    noDuration: true,
    options: [
      { key: 'balance', label: 'Show', def: 'owing', choices: [{ value: 'owing', label: 'Students with a balance' }, { value: 'all', label: 'All students' }] },
      { key: 'student_status', label: 'Student Status', def: 'active', choices: [{ value: 'active', label: 'Active' }, { value: 'inactive', label: 'Inactive' }, { value: 'all', label: 'All' }] },
    ],
    dateNote: 'One row per student for the selected session: fees charged, discount, fine, paid and what is still owed.',
    summary: (rows) => <>{rows.length} {rows.length === 1 ? 'student' : 'students'} · fees {inr(sumOf(rows, 'gross'))} · paid {inr(sumOf(rows, 'paid'))} · <strong className="text-red-600">{inr(sumOf(rows, 'balance'))}</strong> balance</>,
  },
  balanceRemark: {
    title: 'Balance Fees Report With Remark', apiPath: '/fees/reports/balance-remark', filename: 'balance-fees-report-with-remark',
    columns: BALANCE_REMARK_COLUMNS, noDuration: true, remarkEdit: true,
    options: [
      { key: 'balance', label: 'Show', def: 'owing', choices: [{ value: 'owing', label: 'Students with a balance' }, { value: 'all', label: 'All students' }] },
      { key: 'student_status', label: 'Student Status', def: 'active', choices: [{ value: 'active', label: 'Active' }, { value: 'inactive', label: 'Inactive' }, { value: 'all', label: 'All' }] },
    ],
    dateNote: 'Same as the Balance Fees Report, plus a note on each student\u2019s dues. Use Edit to add or change a remark; the report and its exports show the latest one.',
    summary: (rows) => <>{rows.length} {rows.length === 1 ? 'student' : 'students'} · <strong className="text-red-600">{inr(sumOf(rows, 'balance'))}</strong> balance · {rows.filter((r) => r.remark).length} with a remark</>,
  },
  income: {
    title: 'Income Report', apiPath: '/fees/reports/income', filename: 'income-report', columns: entryColumns('Payer'),
    noClassSection: true, entryKind: 'income', groupKind: 'income', options: [STATUS_OPTION],
    dateNote: 'Fee collections are included automatically (one line per day). Everything else is entered with Add Income.',
    summary: (rows) => <>{rows.length} {rows.length === 1 ? 'line' : 'lines'} · <strong className="text-green-700">{inr(sumOf(rows, 'amount'))}</strong> income</>,
  },
  incomeGroup: {
    title: 'Income Group Report', apiPath: '/fees/reports/income-group', filename: 'income-group-report', columns: GROUP_COLUMNS,
    noClassSection: true, groupKind: 'income', options: [STATUS_OPTION],
    summary: (rows) => <>{rows.length} {rows.length === 1 ? 'group' : 'groups'} · <strong className="text-green-700">{inr(sumOf(rows, 'amount'))}</strong> income</>,
  },
  dueFees: {
    title: 'Due Fees Report', apiPath: '/fees/reports/due-fees', filename: 'due-fees-report', columns: DUE_FEE_COLUMNS,
    feeType: true, collectedBy: true, paginate: true, optionsLast: true, options: [GROUP_BY_DUE],
    dateNote: 'One line per fee that still has a balance. The duration filters by the fee\u2019s due date. Balance Due = Total Fee \u2212 Discount + Fine \u2212 Paid, so a part-paid fee shows only what is left.',
    summary: (rows) => { const r = rows.filter((x) => !x.is_subtotal); return <>{r.length} {r.length === 1 ? 'fee' : 'fees'} due · fees {inr(sumOf(r, 'total_fee'))} · paid {inr(sumOf(r, 'paid'))} · <strong className="text-red-600">{inr(sumOf(r, 'balance'))}</strong> balance due</>; },
  },
  payment: {
    title: 'Payment Report', apiPath: '/fees/reports/payment', filename: 'payment-report', columns: PAYMENT_COLUMNS,
    feeType: true, collectedBy: true, paginate: true, optionsLast: true, options: [GROUP_BY_PAYMENT, PAYMENT_STATUS],
    dateNote: 'Paid lines are filtered by payment date; Unpaid lines (fees still owing) by due date. Discount and Fine are each line\u2019s share of the fee\u2019s, and Total = Paid + Discount \u2212 Fine, the fee the line settles. A reversed payment is no longer counted.',
    summary: (rows) => {
      const r = rows.filter((x) => !x.is_subtotal); const paid = r.filter((x) => x.payment_id !== 'UNPAID'); const unpaid = r.length - paid.length;
      return <>{paid.length} paid {paid.length === 1 ? 'line' : 'lines'} · <strong className="text-green-700">{inr(sumOf(r, 'paid_amount'))}</strong> received{unpaid > 0 ? <> · {unpaid} unpaid {unpaid === 1 ? 'line' : 'lines'} · <strong className="text-red-600">{inr(r.filter((x) => x.payment_id === 'UNPAID').reduce((t, x) => t + (x.balance || 0), 0))}</strong> outstanding</> : null}</>;
    },
  },
  online: {
    title: 'Online Fees Collection Report', apiPath: '/fees/reports/online-collection', filename: 'online-collection-report', columns: COLLECTION_COLUMNS, collectedBy: true,
    dateNote: 'Payments made online or by card machine (the online part of a split payment).',
    summary: (rows) => <>{rows.length} {rows.length === 1 ? 'payment' : 'payments'} · <strong className="text-green-700">{inr(sumOf(rows, 'amount'))}</strong> collected online</>,
  },
  statement: {
    title: 'Fees Statement', apiPath: '/fees/reports/fees-statement', filename: 'fees-statement', columns: STATEMENT_COLUMNS,
    needsStudent: true,
    dateNote: 'Fees charged and fines (debit), discounts and payments (credit), with a running balance for the selected session.',
    summary: (rows) => <>{rows.length} entries · closing balance <strong className="text-red-600">{inr(rows[rows.length - 1]?.balance)}</strong></>,
  },
  balanceStatement: {
    title: 'Balance Fees Statement', apiPath: '/fees/reports/balance-statement', filename: 'balance-fees-statement', columns: BALANCE_STATEMENT_COLUMNS,
    needsStudent: true,
    dateNote: 'Only the fees this student still owes, oldest first.',
    summary: (rows) => <>{rows.length} {rows.length === 1 ? 'fee' : 'fees'} due · <strong className="text-red-600">{inr(sumOf(rows, 'balance'))}</strong> balance</>,
  },
  payroll: {
    title: 'Payroll Report', apiPath: '/fees/reports/payroll', filename: 'payroll-report', columns: PAYROLL_COLUMNS,
    noClassSection: true, defaultDuration: 'this_month',
    options: [
      { key: 'status', label: 'Status', def: '', choices: [{ value: '', label: 'All' }, { value: 'draft', label: 'Draft' }, { value: 'approved', label: 'Approved' }, { value: 'paid', label: 'Paid' }] },
    ],
    dateNote: 'The date range selects salary months. Amounts are the figures frozen when each payroll was generated.',
    summary: (rows) => <>{rows.length} {rows.length === 1 ? 'record' : 'records'} · gross {inr(sumOf(rows, 'gross'))} · deductions {inr(sumOf(rows, 'deductions'))} · <strong className="text-green-700">{inr(sumOf(rows, 'net'))}</strong> net pay</>,
  },
};

const EXTRA_DEFAULTS = { duration: 'all_time', start_date: '', end_date: '', class_name: '', section: '', fee_type: '', payment_method: '', category: '', student_id: '', collected_by: '', collector_role: '' };
const initialFilters = (cfg) => ({
  ...EXTRA_DEFAULTS,
  ...(cfg.defaultDuration ? { duration: cfg.defaultDuration } : {}),
  ...Object.fromEntries((cfg.options || []).map((o) => [o.key, o.def])),
});

const ExtraReport = ({ kind, classes, sections }) => {
  const cfg = EXTRA_REPORTS[kind];
  const paymentMethods = usePaymentMethodOptions();
  const collectors = useCollectors();
  const { viewSession, sessionBounds, sessionToday } = useSession();
  const [filters, setFilters] = useState(() => initialFilters(cfg));
  const [studentList, setStudentList] = useState([]);
  const [studentSearch, setStudentSearch] = useState('');
  const { user } = useAuth();
  const isAdmin = user?.role === 'admin';
  const [groupList, setGroupList] = useState([]);              // income / expense groups (for the Group filter and the entry form)
  const [entryDlg, setEntryDlg] = useState(null);              // add-entry form state
  const [groupDlg, setGroupDlg] = useState(false);
  const [newGroup, setNewGroup] = useState('');
  const [cancelDlg, setCancelDlg] = useState(null);            // { row, reason }
  const [remarkEdit, setRemarkEdit] = useState(null);   // { row, text }
  const [savingRemark, setSavingRemark] = useState(false);
  const [savingEntry, setSavingEntry] = useState(false);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [searchTerm, setSearchTerm] = useState('');
  const [searched, setSearched] = useState(false);

  const buildParams = useCallback((f) => {
    const range = resolveDuration(f.duration, sessionToday, sessionBounds, { start: f.start_date, end: f.end_date });
    return {
      ...(viewSession && { academic_year: f.duration === 'custom' ? 'all' : viewSession }),
      ...(cfg.noDuration ? {} : range ? { duration: 'custom', start_date: range.start, end_date: range.end } : { duration: 'all_time' }),
      ...(f.class_name && { class_name: f.class_name }),
      ...(f.section && { section: f.section }),
      ...(cfg.needsStudent && f.student_id && { student_id: f.student_id }),
      ...Object.fromEntries((cfg.options || []).filter((o) => f[o.key] !== '' && f[o.key] != null).map((o) => [o.key, f[o.key]])),
      ...(cfg.feeType ? feeCategoryParams(f.fee_type) : {}),
      ...(cfg.paymentMethod && f.payment_method && { payment_method: f.payment_method }),
      ...(cfg.collectedBy && collectedByParam(f, collectors) && { collected_by: collectedByParam(f, collectors) }),
      ...((cfg.categoryFilter || cfg.groupKind) && f.category && { category: f.category }),
    };
  }, [viewSession, sessionBounds, sessionToday, cfg, collectors]);

  const [categoryOptions, setCategoryOptions] = useState([]);
  const PAGE_SIZE = 50;
  const [page, setPage] = useState(1);
  useEffect(() => {
    if (!cfg.categoryFilter) return;
    api.get('/fees/discount-categories', { params: { include_inactive: true } })
      .then((res) => setCategoryOptions(Array.isArray(res.data) ? res.data : []))
      .catch(() => setCategoryOptions([]));
  }, [cfg]);

  const loadGroups = useCallback(() => {
    if (!cfg.groupKind) return;
    api.get('/finance/groups', { params: { kind: cfg.groupKind, include_inactive: true } })
      .then((res) => setGroupList(Array.isArray(res.data) ? res.data : [])).catch(() => setGroupList([]));
  }, [cfg]);
  useEffect(() => { loadGroups(); }, [loadGroups]);

  const today = new Date().toISOString().slice(0, 10);
  const openEntry = () => setEntryDlg({ date: today, group_id: '', amount: '', party: '', payment_mode: 'cash', reference: '', remark: '' });
  const saveEntry = async () => {
    const e = entryDlg;
    if (!e.group_id) { toast.error('Choose a group.'); return; }
    if (!(parseFloat(e.amount) > 0)) { toast.error('Enter the amount.'); return; }
    if (cfg.entryKind === 'expense' && !e.party.trim()) { toast.error('Enter who was paid.'); return; }
    setSavingEntry(true);
    try {
      await api.post('/finance/entries', { ...e, kind: cfg.entryKind, amount: parseFloat(e.amount) });
      toast.success(`${cfg.entryKind === 'income' ? 'Income' : 'Expense'} recorded`);
      setEntryDlg(null); invalidatePrefix(`fees-${kind}:`); runFetch(filters);
    } catch (err) { toast.error(err.response?.data?.detail || 'Could not save the entry'); }
    finally { setSavingEntry(false); }
  };
  const addGroup = async () => {
    if (!newGroup.trim()) return;
    try { await api.post('/finance/groups', { kind: cfg.groupKind, name: newGroup.trim() }); setNewGroup(''); loadGroups(); }
    catch (err) { toast.error(err.response?.data?.detail || 'Could not add the group'); }
  };
  const toggleGroup = async (g) => {
    try { await api.put(`/finance/groups/${g.group_id}`, { active: !g.active }); loadGroups(); }
    catch (err) { toast.error(err.response?.data?.detail || 'Could not update the group'); }
  };
  const doCancel = async () => {
    if (!cancelDlg.reason.trim()) { toast.error('Enter the reason for cancelling.'); return; }
    try {
      await api.post(`/finance/entries/${cancelDlg.row.entry_id}/cancel`, { reason: cancelDlg.reason });
      toast.success('Entry cancelled'); setCancelDlg(null); invalidatePrefix(`fees-${kind}:`); runFetch(filters);
    } catch (err) { toast.error(err.response?.data?.detail || 'Could not cancel'); }
  };

  useEffect(() => {
    if (!cfg.needsStudent) return;
    api.get('/students', { params: { limit: 1000 } })
      .then((res) => setStudentList(Array.isArray(res.data) ? res.data : (res.data?.students || [])))
      .catch(() => setStudentList([]));
  }, [cfg]);

  const runFetch = async (f) => {
    if (cfg.needsStudent && !f.student_id) { setRows([]); setSearched(false); return; }
    const params = buildParams(f);
    const cacheKey = `fees-${kind}:` + JSON.stringify(params);
    const cached = getCached(cacheKey);
    if (cached) { setRows(cached); setSearched(true); setLoading(false); } else { setLoading(true); }
    try {
      const res = await api.get(cfg.apiPath, { params });
      const data = Array.isArray(res.data) ? res.data : [];
      setRows(data); setSearched(true); setCached(cacheKey, data);
    } catch (err) {
      if (!cached) toast.error(err.response?.data?.detail || 'Failed to load report');
    } finally {
      setLoading(false);
    }
  };

  const saveRemark = async () => {
    setSavingRemark(true);
    try {
      const res = await api.post('/fees/remarks', { student_id: remarkEdit.row.student_id, remark: remarkEdit.text });
      toast.success(res.data.message);
      setRemarkEdit(null);
      invalidatePrefix(`fees-${kind}:`);
      runFetch(filters);
    } catch (err) { toast.error(err.response?.data?.detail || 'Could not save the remark'); }
    finally { setSavingRemark(false); }
  };

  const clearAndFetch = () => { const d = initialFilters(cfg); setFilters(d); setStudentSearch(''); runFetch(d); };

  useEffect(() => {
    if (filters.duration === 'custom' && (!filters.start_date || !filters.end_date)) return;
    const t = setTimeout(() => runFetch(filters), 150);
    return () => clearTimeout(t);
    /* eslint-disable-next-line */
  }, [filters, viewSession]);

  const exportParams = useMemo(() => buildParams(filters), [filters, buildParams]);

  const filtered = useMemo(() => {
    if (!searchTerm) return rows;
    const q = searchTerm.toLowerCase();
    return rows.filter((r) => Object.values(r).some((v) => v != null && String(v).toLowerCase().includes(q)));
  }, [rows, searchTerm]);

  const colCount = cfg.columns.length + (cfg.entryKind && isAdmin ? 1 : 0);

  // pagination (for the long reports): back to the first page whenever the result or the search changes
  useEffect(() => { setPage(1); }, [rows, searchTerm]);
  const pageCount = cfg.paginate ? Math.max(1, Math.ceil(filtered.length / PAGE_SIZE)) : 1;
  const shown = cfg.paginate ? filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE) : filtered;

  const optionsBlock = (cfg.options || []).map((o) => (
              <div key={o.key}>
                <Label className="text-[10px] font-bold uppercase tracking-wider">{o.label}</Label>
                <Select value={filters[o.key] === '' ? '__all' : filters[o.key]} onValueChange={(v) => setFilters((f) => ({ ...f, [o.key]: v === '__all' ? '' : v }))}>
                  <SelectTrigger className="h-9 text-sm mt-1" data-testid={`option-${o.key}`}><SelectValue /></SelectTrigger>
                  <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                    {o.choices.map((c) => <SelectItem key={c.value || '__all'} value={c.value === '' ? '__all' : c.value}>{c.label}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
  ));


  return (
    <div className="space-y-4">
      <Card>
        <CardContent className="p-4 space-y-3">
          <div className="text-sm font-semibold pb-2 border-b border-slate-100">Select Criteria</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-x-4 gap-y-3">
            {cfg.needsStudent && (
              <div className="sm:col-span-2 xl:col-span-3">
                <Label className="text-[10px] font-bold uppercase tracking-wider">Student <span className="text-red-500">*</span></Label>
                <Input className="h-9 text-sm mt-1" placeholder="Type a name or admission number" value={studentSearch}
                  onChange={(e) => setStudentSearch(e.target.value)} data-testid="statement-student-search" />
                <Select value={filters.student_id} onValueChange={(v) => setFilters((f) => ({ ...f, student_id: v }))}>
                  <SelectTrigger className="h-9 text-sm mt-2" data-testid="statement-student"><SelectValue placeholder="Choose a student" /></SelectTrigger>
                  <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                    {studentList
                      .filter((st) => { const q = studentSearch.trim().toLowerCase(); return !q || `${st.first_name} ${st.last_name} ${st.admission_number || ''}`.toLowerCase().includes(q); })
                      .slice(0, 100)
                      .map((st) => <SelectItem key={st.student_id} value={st.student_id}>{st.first_name} {st.last_name} — {st.class_name}{st.section ? ` (${st.section})` : ''} · {st.admission_number}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
            )}
            {!cfg.optionsLast && optionsBlock}
            {!cfg.noDuration && !cfg.needsStudent && (
            <div>
              <Label className="text-[10px] font-bold uppercase tracking-wider">Search Duration <span className="text-red-500">*</span></Label>
              <Select value={filters.duration} onValueChange={(v) => setFilters((f) => ({ ...f, duration: v }))}>
                <SelectTrigger className="h-9 text-sm mt-1"><SelectValue /></SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>{DURATIONS.map((d) => <SelectItem key={d.value} value={d.value}>{d.label}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            )}
            {!cfg.noClassSection && !cfg.needsStudent && (<>
            <div>
              <Label className="text-[10px] font-bold uppercase tracking-wider">Class</Label>
              <Select value={filters.class_name || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, class_name: v === 'all' ? '' : v, section: '' }))}>
                <SelectTrigger className="h-9 text-sm mt-1"><SelectValue placeholder="Select" /></SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}><SelectItem value="all">All Classes</SelectItem>{classes.map((c) => <SelectItem key={c.name || c} value={c.name || c}>Class {c.name || c}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div>
              <Label className="text-[10px] font-bold uppercase tracking-wider">Section</Label>
              <Select value={filters.section || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, section: v === 'all' ? '' : v }))}>
                <SelectTrigger className="h-9 text-sm mt-1"><SelectValue placeholder="Select" /></SelectTrigger>
                <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}><SelectItem value="all">All Sections</SelectItem>{sectionOptionsFor(filters.class_name, sections).map((s) => <SelectItem key={s} value={s}>{s}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            </>)}
            {cfg.feeType && (
              <div>
                <Label className="text-[10px] font-bold uppercase tracking-wider">Fees Type</Label>
                <Select value={filters.fee_type || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, fee_type: v === 'all' ? '' : v }))}>
                  <SelectTrigger className="h-9 text-sm mt-1"><SelectValue placeholder="Select" /></SelectTrigger>
                  <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                    <SelectItem value="all">All Types</SelectItem>
                    {FEE_TYPES.map((t) => <SelectItem key={t.value} value={t.value}>{t.label}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
            )}
            {cfg.groupKind && (
              <div>
                <Label className="text-[10px] font-bold uppercase tracking-wider">Group</Label>
                <Select value={filters.category || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, category: v === 'all' ? '' : v }))}>
                  <SelectTrigger className="h-9 text-sm mt-1" data-testid="entry-group-filter"><SelectValue placeholder="Select" /></SelectTrigger>
                  <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                    <SelectItem value="all">All Groups</SelectItem>
                    {groupList.map((g) => <SelectItem key={g.group_id} value={g.name}>{g.name}{g.active === false ? ' (disabled)' : ''}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
            )}
            {cfg.categoryFilter && (
              <div>
                <Label className="text-[10px] font-bold uppercase tracking-wider">Discount Category</Label>
                <Select value={filters.category || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, category: v === 'all' ? '' : v }))}>
                  <SelectTrigger className="h-9 text-sm mt-1" data-testid="other-category-filter"><SelectValue placeholder="Select" /></SelectTrigger>
                  <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                    <SelectItem value="all">All Categories</SelectItem>
                    {categoryOptions.map((c) => <SelectItem key={c.category_id} value={c.name}>{c.name}{c.active === false ? ' (disabled)' : ''}</SelectItem>)}
                    <SelectItem value="none">Not categorised</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            )}
            {cfg.collectedBy && <CollectByFields collectors={collectors} filters={filters} setFilters={setFilters} />}
            {cfg.paymentMethod && (
              <div>
                <Label className="text-[10px] font-bold uppercase tracking-wider">Payment Method</Label>
                <Select value={filters.payment_method || 'all'} onValueChange={(v) => setFilters((f) => ({ ...f, payment_method: v === 'all' ? '' : v }))}>
                  <SelectTrigger className="h-9 text-sm mt-1"><SelectValue placeholder="Select" /></SelectTrigger>
                  <SelectContent position="popper" side="bottom" sideOffset={4} avoidCollisions={false}>
                    <SelectItem value="all">All Methods</SelectItem>
                    {paymentMethods.map((m) => <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
            )}
            {cfg.optionsLast && optionsBlock}
          </div>

          {filters.duration === 'custom' && !cfg.noDuration && !cfg.needsStudent && (
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label className="text-[10px] font-bold uppercase tracking-wider">Start Date</Label>
                <div className="mt-1"><ReportDatePicker value={filters.start_date} onChange={(v) => setFilters((f) => ({ ...f, start_date: v }))} /></div>
              </div>
              <div>
                <Label className="text-[10px] font-bold uppercase tracking-wider">End Date</Label>
                <div className="mt-1"><ReportDatePicker value={filters.end_date} onChange={(v) => setFilters((f) => ({ ...f, end_date: v }))} /></div>
              </div>
            </div>
          )}
          {cfg.dateNote && <p className="text-[11px] text-muted-foreground">{cfg.dateNote}</p>}

          <div className="flex justify-end gap-2 pt-3 border-t border-slate-100">
            <Button type="button" variant="outline" onClick={clearAndFetch} disabled={loading} className="h-9">Clear Filters</Button>
            <Button type="button" onClick={() => runFetch(filters)} disabled={loading} className="h-9">
              {loading ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Search className="h-4 w-4 mr-2" />}
              Search
            </Button>
          </div>
        </CardContent>
      </Card>

      <div className="relative max-w-md">
        <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
        <Input className="pl-9 h-9 text-sm" placeholder="Search in results…" value={searchTerm} onChange={(e) => setSearchTerm(e.target.value)} />
      </div>

      <Card>
        <CardContent className="p-4">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 mb-3">
            <div className="min-w-0 basis-full sm:basis-auto sm:flex-1">
              <h3 className="text-sm font-semibold">{cfg.title}</h3>
              {searched && filtered.length > 0 && <div className="text-xs text-muted-foreground mt-0.5">{cfg.summary(filtered)}</div>}
            </div>
            <div className="flex flex-wrap items-center gap-2 w-full sm:w-auto [&>div]:ml-0" data-testid="report-actions">
              {cfg.entryKind && (
                <>
                  <Button type="button" size="sm" className="h-8 bg-slate-900 hover:bg-slate-800 text-white text-xs" onClick={openEntry} data-testid="add-entry-btn">
                    + Add {cfg.entryKind === 'income' ? 'Income' : 'Expense'}
                  </Button>
                  {isAdmin && <Button type="button" size="sm" variant="outline" className="h-8 text-xs" onClick={() => setGroupDlg(true)} data-testid="manage-groups-btn">Manage Groups</Button>}
                </>
              )}
              <ExportBar apiPath={cfg.apiPath} params={exportParams} filename={cfg.filename} rows={filtered} columns={cfg.columns} title={cfg.title} />
            </div>
          </div>
          <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  {cfg.columns.map((c) => <TableHead key={c.label} className="text-[10px] uppercase tracking-wider">{c.label}</TableHead>)}
                  {cfg.entryKind && isAdmin && <TableHead className="text-[10px] uppercase tracking-wider"></TableHead>}
                  {cfg.remarkEdit && <TableHead className="text-[10px] uppercase tracking-wider"></TableHead>}
                </TableRow>
              </TableHeader>
              <TableBody>
                {loading ? (
                  <TableRow><TableCell colSpan={colCount} className="text-center py-8"><Loader2 className="h-5 w-5 animate-spin inline" /></TableCell></TableRow>
                ) : !searched ? (
                  <TableRow><TableCell colSpan={colCount} className="text-center text-muted-foreground py-8">{cfg.needsStudent ? 'Choose a student to see the statement.' : <>Select filters and click <span className="font-semibold">Search</span> to load the report.</>}</TableCell></TableRow>
                ) : filtered.length === 0 ? (
                  <TableRow><TableCell colSpan={colCount} className="text-center py-8">
                    <div className="text-pink-500">No data available in table</div>
                    <div className="text-xs text-muted-foreground mt-2">No data available.</div>
                  </TableCell></TableRow>
                ) : shown.map((r, i) => (
                  <TableRow key={`${r.receipt_number || r.admission_number}-${r.payment_id || ''}-${i}`} data-testid={`${kind}-report-row`} className={r.is_subtotal ? 'bg-slate-50 font-semibold' : undefined}>
                    {cfg.columns.map((c) => <TableCell key={c.label} className="text-sm">{c.render ? c.render(r) : c.value(r)}</TableCell>)}
                    {cfg.entryKind && isAdmin && (
                      <TableCell>
                        {r.source === 'manual' && r.status === 'Active' && (
                          <Button type="button" size="sm" variant="outline" className="h-7 px-2 text-xs text-red-600" onClick={() => setCancelDlg({ row: r, reason: '' })} data-testid={`cancel-entry-${r.entry_id}`}>Cancel</Button>
                        )}
                      </TableCell>
                    )}
                    {cfg.remarkEdit && (
                      <TableCell>
                        <Button type="button" size="sm" variant="outline" className="h-7 px-2 text-xs" data-testid={`remark-edit-${r.admission_number}`}
                          onClick={() => setRemarkEdit({ row: r, text: r.remark || '' })}>{r.remark ? 'Edit' : 'Add'}</Button>
                      </TableCell>
                    )}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          {cfg.paginate && searched && filtered.length > PAGE_SIZE && (
            <div className="flex items-center justify-between gap-3 pt-3 text-xs text-muted-foreground" data-testid="report-pager">
              <span>Showing {(page - 1) * PAGE_SIZE + 1}–{Math.min(page * PAGE_SIZE, filtered.length)} of {filtered.length}</span>
              <span className="flex items-center gap-2">
                <Button type="button" size="sm" variant="outline" className="h-8" disabled={page <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))}>Previous</Button>
                <span>Page {page} of {pageCount}</span>
                <Button type="button" size="sm" variant="outline" className="h-8" disabled={page >= pageCount} onClick={() => setPage((p) => Math.min(pageCount, p + 1))}>Next</Button>
              </span>
            </div>
          )}
        </CardContent>
      </Card>
      <Dialog open={!!remarkEdit} onOpenChange={(open) => { if (!open) setRemarkEdit(null); }}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Remark on dues</DialogTitle>
            <DialogDescription>{remarkEdit ? `${remarkEdit.row.student_name} (${remarkEdit.row.admission_number}) — balance ${inr(remarkEdit.row.balance)}` : ''}</DialogDescription>
          </DialogHeader>
          <textarea
            className="w-full min-h-[96px] rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-[#E88A1A]/20"
            maxLength={500} placeholder="e.g. Parent promised to pay by 5th of next month"
            value={remarkEdit?.text || ''} onChange={(e) => setRemarkEdit((r) => ({ ...r, text: e.target.value }))}
            data-testid="remark-text" />
          <p className="text-[11px] text-slate-400">A remark is only a note; it does not change any amount. Saving it empty clears it.</p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRemarkEdit(null)}>Cancel</Button>
            <Button className="bg-slate-900 hover:bg-slate-800 text-white" disabled={savingRemark} onClick={saveRemark} data-testid="remark-save">Save remark</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Add income / expense */}
      <Dialog open={!!entryDlg} onOpenChange={(o) => { if (!o) setEntryDlg(null); }}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Add {cfg.entryKind === 'income' ? 'Income' : 'Expense'}</DialogTitle>
            <DialogDescription>
              {cfg.entryKind === 'income' ? 'Fee collections are added automatically; use this for anything else received.' : 'Salaries are added automatically once payroll is marked paid; use this for everything else.'}
              {user?.role !== 'admin' && ' An accountant can record entries dated today only.'}
            </DialogDescription>
          </DialogHeader>
          {entryDlg && (
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label className="text-xs font-semibold">Date</Label>
                <Input type="date" className="mt-1 h-9 text-sm" max={today} value={entryDlg.date}
                  onChange={(e) => setEntryDlg({ ...entryDlg, date: e.target.value })} data-testid="entry-date" />
              </div>
              <div>
                <Label className="text-xs font-semibold">Group <span className="text-red-500">*</span></Label>
                <Select value={entryDlg.group_id} onValueChange={(v) => setEntryDlg({ ...entryDlg, group_id: v })}>
                  <SelectTrigger className="mt-1 h-9 text-sm" data-testid="entry-group"><SelectValue placeholder="Choose" /></SelectTrigger>
                  <SelectContent>
                    {groupList.filter((g) => g.active && !g.system).map((g) => <SelectItem key={g.group_id} value={g.group_id}>{g.name}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label className="text-xs font-semibold">Amount (Rs.) <span className="text-red-500">*</span></Label>
                <Input type="number" min={0} className="mt-1 h-9 text-sm" value={entryDlg.amount} onChange={(e) => setEntryDlg({ ...entryDlg, amount: e.target.value })} data-testid="entry-amount" />
              </div>
              <div>
                <Label className="text-xs font-semibold">{cfg.entryKind === 'income' ? 'Received from' : 'Paid to'}{cfg.entryKind === 'expense' && <span className="text-red-500"> *</span>}</Label>
                <Input className="mt-1 h-9 text-sm" value={entryDlg.party} onChange={(e) => setEntryDlg({ ...entryDlg, party: e.target.value })} data-testid="entry-party" />
              </div>
              <div>
                <Label className="text-xs font-semibold">Payment mode</Label>
                <Select value={entryDlg.payment_mode} onValueChange={(v) => setEntryDlg({ ...entryDlg, payment_mode: v })}>
                  <SelectTrigger className="mt-1 h-9 text-sm"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {['cash', 'upi', 'bank_transfer', 'cheque', 'card', 'online', 'other'].map((m) => <SelectItem key={m} value={m}>{m.replace('_', ' ').replace(/^./, (c) => c.toUpperCase())}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label className="text-xs font-semibold">Reference</Label>
                <Input className="mt-1 h-9 text-sm" value={entryDlg.reference} onChange={(e) => setEntryDlg({ ...entryDlg, reference: e.target.value })} />
              </div>
              <div className="col-span-2">
                <Label className="text-xs font-semibold">Remark</Label>
                <Input className="mt-1 h-9 text-sm" value={entryDlg.remark} onChange={(e) => setEntryDlg({ ...entryDlg, remark: e.target.value })} data-testid="entry-remark" />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setEntryDlg(null)}>Cancel</Button>
            <Button className="bg-slate-900 hover:bg-slate-800 text-white" disabled={savingEntry} onClick={saveEntry} data-testid="entry-save">Save</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Manage groups (admin) */}
      <Dialog open={groupDlg} onOpenChange={setGroupDlg}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>{cfg.groupKind === 'income' ? 'Income' : 'Expense'} Groups</DialogTitle>
            <DialogDescription>Disabling a group only hides it from new entries; entries already recorded keep it.</DialogDescription>
          </DialogHeader>
          <div className="flex flex-wrap gap-2">
            {groupList.map((g) => (
              <span key={g.group_id} className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium ${g.active ? 'border-slate-300 bg-white text-slate-800' : 'border-slate-200 bg-slate-50 text-slate-400 line-through'}`}>
                {g.name}{g.system && <span className="text-[10px] text-orange-600 no-underline">(automatic)</span>}
                {!g.system && <button type="button" className="text-[10px] font-semibold text-slate-500 hover:text-slate-900 underline" onClick={() => toggleGroup(g)}>{g.active ? 'Disable' : 'Enable'}</button>}
              </span>
            ))}
          </div>
          <div className="flex gap-2">
            <Input className="h-9 text-sm" placeholder="New group name" maxLength={60} value={newGroup} onChange={(e) => setNewGroup(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') addGroup(); }} data-testid="new-group-name" />
            <Button className="h-9" disabled={!newGroup.trim()} onClick={addGroup} data-testid="add-group-btn">Add</Button>
          </div>
        </DialogContent>
      </Dialog>

      {/* Cancel an entry (admin) */}
      <Dialog open={!!cancelDlg} onOpenChange={(o) => { if (!o) setCancelDlg(null); }}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>Cancel this entry?</DialogTitle>
            <DialogDescription>{cancelDlg ? `${cancelDlg.row.group} · ${inr(cancelDlg.row.amount)} · ${fmtDate(cancelDlg.row.date)}. It stays on record but no longer counts in any report.` : ''}</DialogDescription>
          </DialogHeader>
          <Input placeholder="Reason (required)" value={cancelDlg?.reason || ''} onChange={(e) => setCancelDlg({ ...cancelDlg, reason: e.target.value })} data-testid="entry-cancel-reason" />
          <DialogFooter>
            <Button variant="outline" onClick={() => setCancelDlg(null)}>Keep it</Button>
            <Button className="bg-red-600 hover:bg-red-700 text-white" onClick={doCancel} data-testid="entry-cancel-confirm">Cancel entry</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
};

// A single-line row that slides sideways when its contents do not fit: no browser scrollbar, small arrow buttons instead.
export const ScrollRow = ({ children, className = '', ...rest }) => {
  const ref = useRef(null);
  const [edge, setEdge] = useState({ left: false, right: false });
  const update = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    setEdge({ left: el.scrollLeft > 4, right: el.scrollLeft + el.clientWidth < el.scrollWidth - 4 });
  }, []);
  useEffect(() => {
    update();
    const el = ref.current;
    el?.addEventListener('scroll', update);
    window.addEventListener('resize', update);
    return () => { el?.removeEventListener('scroll', update); window.removeEventListener('resize', update); };
  }, [update, children]);
  const go = (dir) => ref.current?.scrollBy({ left: dir * 260, behavior: 'smooth' });
  const arrow = 'absolute top-1/2 -translate-y-1/2 z-10 h-7 w-7 rounded-full bg-white border border-slate-200 shadow flex items-center justify-center text-slate-600 hover:text-slate-900';
  return (
    <div className="relative">
      {edge.left && <button type="button" aria-label="Scroll left" className={`${arrow} left-0`} onClick={() => go(-1)} data-testid="reports-scroll-left"><ChevronLeft className="h-4 w-4" /></button>}
      <div ref={ref} className={`overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden ${className}`} {...rest}>{children}</div>
      {edge.right && <button type="button" aria-label="Scroll right" className={`${arrow} right-0`} onClick={() => go(1)} data-testid="reports-scroll-right"><ChevronRight className="h-4 w-4" /></button>}
    </div>
  );
};

// ─── Main entry ──────────────────────────────────────────────────────────────

// Every report, laid out in three columns (the school's own arrangement). The Fees page shows all of them; the Reports page shows
// the ones in its own category.
const REPORT_LABELS = {
  balanceStatement: 'Balance Fees Statement', statement: 'Fees Statement', online: 'Online Fees Collection Report',
  dueFees: 'Due Fees Report', balance: 'Balance Fees Report', balanceRemark: 'Balance Fees Report With Remark',
  payroll: 'Payroll Report', onlineAdmission: 'Online Admission Fees Collection Report',
  daily: 'Daily Collection Report', collection: 'Fees Collection Report', payment: 'Payment Report',
  income: 'Income Report', incomeGroup: 'Income Group Report',
};
const REPORT_COLUMNS = [
  ['balanceStatement', 'statement', 'online'],
  ['dueFees', 'balance', 'balanceRemark', 'payroll', 'onlineAdmission'],
  ['daily', 'collection', 'payment', 'income', 'incomeGroup'],
];
const REPORT_GROUPS = [
  { key: 'fee', label: 'Fee Reports', tabs: Object.keys(REPORT_LABELS) },
  { key: 'collection', label: 'Collection Reports', tabs: ['daily', 'collection', 'payment'] },
  { key: 'income', label: 'Income Reports', tabs: ['income', 'incomeGroup'] },
  { key: 'financeOther', label: 'Other Finance Reports', tabs: ['payroll'] },
];

// `groups` limits which reports are shown (the Fees page passes 'fee' = every report; the Reports page shows its own categories).
const FeesReports = ({ groups }) => {
  const visibleGroups = groups ? REPORT_GROUPS.filter((g) => groups.includes(g.key)) : REPORT_GROUPS;
  const visibleKeys = new Set(visibleGroups.flatMap((g) => g.tabs));
  const columns = REPORT_COLUMNS.map((col) => col.filter((k) => visibleKeys.has(k))).filter((col) => col.length);
  const [active, setActive] = useState(visibleKeys.has('collection') ? 'collection' : columns[0][0]);
  const [classes, setClasses] = useState([]);
  const [sections, setSections] = useState([]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const classesRes = await api.get('/classes').catch(() => ({ data: [] }));
        if (cancelled) return;
        const cls = Array.isArray(classesRes.data) ? classesRes.data : [];
        setClasses(cls);
        // Streams (Humanities, Science…) sometimes leak into sections — filter them out
        const streamSet = new Set();
        cls.forEach((c) => (c.streams || []).forEach((st) => streamSet.add(String(st).toLowerCase())));
        ['science', 'humanities', 'commerce', 'arts'].forEach((s) => streamSet.add(s));
        const rawSecs = cls.flatMap((c) => c.sections || []);
        const secs = Array.from(new Set(
          rawSecs
            .map((s) => (typeof s === 'string' ? s : s?.section_name))
            .filter(Boolean)
            .filter((s) => !streamSet.has(String(s).toLowerCase()))
        )).sort();
        setSections(secs.length ? secs : ['A', 'B', 'C', 'D']);
      } catch { /* pickers fall back to empty */ }
    })();
    return () => { cancelled = true; };
  }, []);

  return (
    <div className="space-y-4">
      {/* Report selection: every report, in three columns; the open one is highlighted */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-x-6 gap-y-1 rounded-xl border border-slate-200 bg-white p-3" data-testid="reports-nav" role="tablist" aria-label="Reports">
        {columns.map((col, ci) => (
          <div key={ci} className="space-y-1">
            {col.map((k) => (
              <button key={k} type="button" role="tab" aria-selected={active === k} onClick={() => setActive(k)} data-testid={`report-tab-${k}`}
                className={`w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-left transition-colors ${active === k ? 'bg-blue-100 text-blue-900 font-semibold' : 'text-slate-700 hover:bg-slate-50'}`}>
                <FileText className="h-4 w-4 shrink-0 text-slate-500" />
                <span>{REPORT_LABELS[k]}</span>
              </button>
            ))}
          </div>
        ))}
      </div>

      <div className="min-w-0 space-y-4">
        {active === 'collection' ? <CollectionReport classes={classes} sections={sections} />
          : <ExtraReport key={active} kind={active} classes={classes} sections={sections} />}
      </div>
    </div>
  );
};

export default FeesReports;
