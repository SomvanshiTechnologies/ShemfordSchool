// Open a freshly generated receipt PDF in a new browser tab so it can be printed straight away
// (the browser's PDF viewer has a Print button). Returns false when a pop-up blocker stopped it.
export function openReceiptTab(url) {
  try {
    return !!window.open(url, '_blank');
  } catch {
    return false;
  }
}

export const RECEIPT_TAB_BLOCKED_MSG =
  'Your browser blocked the receipt tab. Click "Open in new tab" below to print it.';
