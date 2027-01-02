import React, { useEffect, useMemo, useRef, useState } from 'react';
import { FileText, Image as ImageIcon, Loader2 } from 'lucide-react';
import api from '../lib/api';
import { useAuth } from '../contexts/AuthContext';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from './ui/dialog';
import { Button } from './ui/button';

const fmtSize = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

// The files on an announcement, as buttons. Clicking one opens the view-only viewer.
export const AttachmentChips = ({ attachments, onOpen }) => {
  if (!attachments || attachments.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-2 mb-3" data-testid="announcement-files">
      {attachments.map((f) => (
        <button key={f.file_id} type="button" onClick={() => onOpen(f)} data-testid={`attachment-${f.file_id}`}
          className="inline-flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 max-w-full">
          {f.mime === 'application/pdf' ? <FileText className="h-4 w-4 text-red-500 shrink-0" /> : <ImageIcon className="h-4 w-4 text-blue-500 shrink-0" />}
          <span className="truncate max-w-[14rem]">{f.name}</span>
          <span className="text-slate-400 shrink-0">{fmtSize(f.size)}</span>
        </button>
      ))}
    </div>
  );
};

// A faint diagonal repeat of "who is looking, and when", drawn over the file. A screen photo or screenshot of the file carries it,
// so a leaked copy can be traced. (A web page cannot stop a screenshot; this makes one traceable.)
const watermarkStyle = (who) => {
  const text = `${who} · ${new Date().toLocaleString('en-IN')}`.replace(/[<>&"']/g, '');
  const svg = `<svg xmlns='http://www.w3.org/2000/svg' width='360' height='200'><text x='20' y='120' transform='rotate(-25 180 100)' font-family='Arial' font-size='16' fill='rgba(30,41,59,0.16)'>${text}</text></svg>`;
  return { backgroundImage: `url("data:image/svg+xml;utf8,${encodeURIComponent(svg)}")`, backgroundRepeat: 'repeat' };
};

// View-only viewer: the file is fetched through the login (never a public address), drawn in the page, and can be zoomed. There is no
// download button, right-click / drag / save / print are switched off, and the picture is not kept by the browser.
const AttachmentViewer = ({ announcementId, file, onClose }) => {
  const { user } = useAuth();
  const [pages, setPages] = useState([]);        // object URLs, one per page (an image is one page)
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [zoom, setZoom] = useState(1);
  const [hidden, setHidden] = useState(false);   // the file is covered while a screen capture is likely, until the person clicks to carry on
  const box = useRef(null);
  const who = user?.name || user?.email || 'Viewer';
  const wm = useMemo(() => watermarkStyle(who), [who, file]);

  useEffect(() => {
    if (!file) return undefined;
    let dead = false;
    const made = [];
    setPages([]); setError(''); setZoom(1); setLoading(true);
    const base = `/announcements/${announcementId}/attachments/${file.file_id}`;
    const blobUrl = async (path) => {
      const res = await api.get(path, { responseType: 'blob' });
      const u = URL.createObjectURL(res.data);
      made.push(u);
      return u;
    };
    (async () => {
      try {
        if (file.mime === 'application/pdf') {
          const { data } = await api.get(`${base}/pages`);
          for (let n = 1; n <= data.pages; n += 1) {
            const u = await blobUrl(`${base}/pages/${n}`);
            if (dead) return;
            setPages((p) => [...p, u]);
            if (n === 1) setLoading(false);
          }
        } else {
          const u = await blobUrl(base);
          if (!dead) setPages([u]);
        }
      } catch (err) {
        if (!dead) setError(err.response?.data?.detail || 'Could not open this file.');
      } finally {
        if (!dead) setLoading(false);
      }
    })();
    return () => { dead = true; made.forEach((u) => URL.revokeObjectURL(u)); };
  }, [announcementId, file]);

  // no save / print / copy shortcuts while the file is open
  useEffect(() => {
    if (!file) return undefined;
    const block = (e) => {
      if ((e.ctrlKey || e.metaKey) && ['s', 'p', 'c', 'u'].includes(String(e.key).toLowerCase())) e.preventDefault();
    };
    window.addEventListener('keydown', block, true);
    return () => window.removeEventListener('keydown', block, true);
  }, [file]);

  // Screen capture can not be switched off by a web page, but the usual ways are made hard: the file is covered the moment the
  // window loses focus (the Windows / Mac snipping tools and screen-recording pop-ups take focus), when the tab is hidden, and on the
  // Print Screen / snipping keys - and the clipboard is overwritten so a Print Screen copy is empty. A person has to click to see the
  // file again. (A photo of the screen taken with another device can not be stopped; the watermark names who was viewing.)
  useEffect(() => {
    if (!file) return undefined;
    setHidden(false);
    const cover = () => setHidden(true);
    const onVisibility = () => { if (document.visibilityState !== 'visible') cover(); };
    const onKey = (e) => {
      const k = String(e.key || '').toLowerCase();
      const snip = k === 'printscreen' || k === 'snapshot' || (k === 's' && e.shiftKey && (e.metaKey || e.getModifierState?.('OS'))) || (e.metaKey && e.shiftKey && ['3', '4', '5'].includes(k));
      if (snip) {
        cover();
        try { navigator.clipboard?.writeText(' '); } catch { /* the cover is still in place */ }
      }
    };
    window.addEventListener('blur', cover);
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('keyup', onKey, true);
    return () => {
      window.removeEventListener('blur', cover);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('keydown', onKey, true);
      window.removeEventListener('keyup', onKey, true);
    };
  }, [file]);

  const onWheel = (e) => {
    if (!(e.ctrlKey || e.metaKey)) return;
    e.preventDefault();
    setZoom((z) => Math.min(4, Math.max(0.5, +(z + (e.deltaY < 0 ? 0.25 : -0.25)).toFixed(2))));
  };

  return (
    <Dialog open={!!file} onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="max-w-4xl w-[95vw] max-h-[92vh] flex flex-col gap-3 p-4 att-viewer" onContextMenu={(e) => e.preventDefault()} data-testid="attachment-viewer">
        <style>{'@media print { .att-viewer { display: none !important; } }'}</style>
        <DialogHeader className="pr-8">
          <DialogTitle className="truncate text-base">{file?.name}</DialogTitle>
        </DialogHeader>
        <div ref={box} onWheel={onWheel} className="relative flex-1 min-h-[50vh] overflow-auto rounded-lg border border-slate-200 bg-slate-100 select-none" style={{ WebkitUserSelect: 'none' }}>
          {hidden && (
            <button type="button" onClick={() => setHidden(false)} data-testid="viewer-covered"
              className="absolute inset-0 z-20 flex flex-col items-center justify-center gap-1 bg-slate-900 text-white text-sm">
              <span className="font-semibold">The file is hidden</span>
              <span className="text-xs text-slate-300">Click here to continue viewing</span>
            </button>
          )}
          {loading && <div className="absolute inset-0 flex items-center justify-center"><Loader2 className="h-6 w-6 animate-spin text-slate-400" /></div>}
          {error && <p className="p-6 text-sm text-red-600">{error}</p>}
          {pages.length > 0 && (
            <div className="relative mx-auto" style={{ width: `${zoom * 100}%` }}>
              {pages.map((u, i) => (
                <img key={u} src={u} alt={`${file?.name} page ${i + 1}`} draggable={false} onDragStart={(e) => e.preventDefault()}
                  className="block w-full h-auto mb-2 pointer-events-none" style={{ WebkitUserDrag: 'none' }} />
              ))}
              <div className="absolute inset-0 pointer-events-none" style={wm} aria-hidden="true" />
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
};

export default AttachmentViewer;
