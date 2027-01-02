import React from 'react';

// A plain date input for REPORT date ranges: no minimum or maximum, so any range can be chosen (a session's own dates do not
// limit it). The report then shows whatever falls inside the chosen dates.
export default function ReportDatePicker({ value, onChange, className = '', disabled = false, 'data-testid': testid }) {
  return (
    <input
      type="date"
      lang="en-IN"
      disabled={disabled}
      data-testid={testid}
      min="1990-01-01"
      max="2099-12-31"
      value={value || ''}
      onChange={(e) => onChange(e.target.value)}
      className={`flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm disabled:opacity-50 disabled:cursor-not-allowed ${className}`}
    />
  );
}
