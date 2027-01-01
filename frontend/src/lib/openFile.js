import api from './api';

// Uploaded files are private: they are no longer reachable by their raw /uploads/ address. They are fetched through the
// authenticated API (which also checks that this user may see that file) and opened from a temporary local blob URL.
// Other links are opened as they are, but only http(s) - never javascript: or data: addresses.
export const openStoredFile = async (fileUrl) => {
  const url = String(fileUrl || '').trim();
  if (!url) return false;
  const i = url.indexOf('/uploads/');
  if (i >= 0) {
    const name = url.slice(i + '/uploads/'.length).split(/[?#]/)[0];
    const res = await api.get(`/file-view/${encodeURIComponent(name)}`, { responseType: 'blob' });
    const blobUrl = URL.createObjectURL(res.data);
    const win = window.open(blobUrl, '_blank', 'noopener');
    setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
    return !!win;
  }
  if (/^https?:\/\//i.test(url)) {
    return !!window.open(url, '_blank', 'noopener,noreferrer');
  }
  return false;
};
