// A new admission that is in progress is kept in this browser, per signed-in user, so closing the window or refreshing
// the page does not lose what was typed. It is cleared only when the admission is completed or explicitly discarded.
const keyFor = (userId) => (userId ? `admission-in-progress:${userId}` : null);

export const loadAdmissionProgress = (userId) => {
  try {
    const k = keyFor(userId);
    const raw = k ? localStorage.getItem(k) : null;
    const v = raw ? JSON.parse(raw) : null;
    return v && v.v === 1 ? v : null;
  } catch {
    return null;
  }
};

export const saveAdmissionProgress = (userId, state) => {
  try {
    const k = keyFor(userId);
    if (k) localStorage.setItem(k, JSON.stringify({ v: 1, savedAt: Date.now(), ...state }));
  } catch { /* storage blocked: the admission still works, it just is not remembered across a refresh */ }
};

export const clearAdmissionProgress = (userId) => {
  try {
    const k = keyFor(userId);
    if (k) localStorage.removeItem(k);
  } catch { /* nothing to clear */ }
};

// Sign-out: nothing of an admission in progress may stay in the browser for the next person, whoever started it.
export const clearAllAdmissionProgress = () => {
  try {
    for (let i = localStorage.length - 1; i >= 0; i--) {
      const k = localStorage.key(i);
      if (k && k.startsWith('admission-in-progress:')) localStorage.removeItem(k);
    }
  } catch { /* nothing to clear */ }
};
