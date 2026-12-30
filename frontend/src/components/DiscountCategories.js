import React, { useState, useEffect, useCallback } from 'react';
import api from '../lib/api';
import { toast } from 'sonner';
import { Pencil, Eye, EyeOff, Trash2, Check, X } from 'lucide-react';
import { Button } from './ui/button';
import { Input } from './ui/input';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from './ui/dialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './ui/select';

// Plain dropdown of the discount categories that are switched on.
export const DiscountCategoryPicker = ({ value, onChange, categories, testId }) => (
  <Select value={value} onValueChange={onChange}>
    <SelectTrigger className="mt-1 h-9" data-testid={testId}>
      <SelectValue placeholder={categories === null ? 'Loading categories…' : 'Choose a category'} />
    </SelectTrigger>
    <SelectContent>
      {(categories || []).map(c => <SelectItem key={c.category_id} value={c.category_id}>{c.name}</SelectItem>)}
    </SelectContent>
  </Select>
);

// Admin window (opened from the Fee Config toolbar) to add, rename, hide or remove the dropdown values.
// Fees already discounted keep the name they were given; a category already in use can be hidden but not removed.
export const DiscountCategoriesDialog = ({ open, onOpenChange }) => {
  const [rows, setRows] = useState([]);
  const [newName, setNewName] = useState('');
  const [rename, setRename] = useState(null);       // { id, name }
  const [confirmDel, setConfirmDel] = useState(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() =>
    api.get('/fees/discount-categories', { params: { include_inactive: true } })
      .then(r => setRows(Array.isArray(r.data) ? r.data : []))
      .catch(() => setRows([])), []);

  useEffect(() => {
    if (open) { setNewName(''); setRename(null); setConfirmDel(null); load(); }
  }, [open, load]);

  const run = async (fn, okMsg) => {
    setBusy(true);
    try { await fn(); if (okMsg) toast.success(okMsg); await load(); return true; }
    catch (e) { toast.error(e.response?.data?.detail || 'Could not save'); return false; }
    finally { setBusy(false); }
  };

  const add = async () => {
    const n = newName.trim();
    if (n && await run(() => api.post('/fees/discount-categories', { name: n }), `"${n}" added`)) setNewName('');
  };
  const saveRename = async (id) => {
    if (await run(() => api.put(`/fees/discount-categories/${id}`, { name: rename.name }), 'Renamed')) setRename(null);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md" data-testid="discount-categories-dialog">
        <DialogHeader>
          <DialogTitle>Discount Categories</DialogTitle>
          <DialogDescription>The choices shown when giving a student a discount.</DialogDescription>
        </DialogHeader>
        <div className="space-y-1.5 max-h-72 overflow-y-auto">
          {rows.map(c => (
            <div key={c.category_id} className="flex items-center gap-1.5">
              {rename?.id === c.category_id ? (
                <>
                  <Input className="h-8 text-sm" value={rename.name} maxLength={60} autoFocus
                    onChange={e => setRename({ ...rename, name: e.target.value })}
                    onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); saveRename(c.category_id); } }} />
                  <Button size="icon" className="h-8 w-8" disabled={busy} title="Save" aria-label="Save name" onClick={() => saveRename(c.category_id)}><Check className="h-4 w-4" /></Button>
                  <Button size="icon" variant="ghost" className="h-8 w-8" title="Cancel" aria-label="Cancel rename" onClick={() => setRename(null)}><X className="h-4 w-4" /></Button>
                </>
              ) : (
                <>
                  <span className={`flex-1 text-sm truncate ${c.active ? 'text-slate-800' : 'text-slate-400 line-through'}`}>{c.name}</span>
                  <Button size="icon" variant="ghost" className="h-8 w-8" title="Rename" aria-label={`Rename ${c.name}`} onClick={() => setRename({ id: c.category_id, name: c.name })}>
                    <Pencil className="h-4 w-4" />
                  </Button>
                  <Button size="icon" variant="ghost" className="h-8 w-8" disabled={busy}
                    title={c.active ? 'Hide from the list' : 'Show in the list'} aria-label={c.active ? `Hide ${c.name}` : `Show ${c.name}`}
                    onClick={() => run(() => api.put(`/fees/discount-categories/${c.category_id}`, { active: !c.active }), c.active ? 'Hidden' : 'Shown')}>
                    {c.active ? <Eye className="h-4 w-4" /> : <EyeOff className="h-4 w-4 text-slate-400" />}
                  </Button>
                  {confirmDel === c.category_id ? (
                    <>
                      <Button size="icon" variant="destructive" className="h-8 w-8" disabled={busy} title="Yes, remove" aria-label={`Confirm remove ${c.name}`}
                        onClick={async () => { await run(() => api.delete(`/fees/discount-categories/${c.category_id}`), 'Removed'); setConfirmDel(null); }}><Check className="h-4 w-4" /></Button>
                      <Button size="icon" variant="ghost" className="h-8 w-8" title="Keep it" aria-label="Cancel remove" onClick={() => setConfirmDel(null)}><X className="h-4 w-4" /></Button>
                    </>
                  ) : (
                    <Button size="icon" variant="ghost" className="h-8 w-8 text-red-600 hover:text-red-700" title="Remove" aria-label={`Remove ${c.name}`} onClick={() => setConfirmDel(c.category_id)}>
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  )}
                </>
              )}
            </div>
          ))}
        </div>
        <div className="flex gap-2 pt-1">
          <Input className="h-9 text-sm" placeholder="New category name" value={newName} maxLength={60}
            onChange={e => setNewName(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); add(); } }}
            data-testid="new-discount-category-name" />
          <Button size="sm" className="h-9" disabled={busy || !newName.trim()} onClick={add} data-testid="new-discount-category-add">Add</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
};
