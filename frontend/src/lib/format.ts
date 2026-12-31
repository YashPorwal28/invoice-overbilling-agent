// Amounts stay strings: grouping and padding are done on the digits, never through a float.

const DECIMAL = /^(-?)(\d+)(?:\.(\d+))?$/;

function split(value: string) {
  const match = DECIMAL.exec(value.trim());
  if (!match) return null;
  const [, sign, whole, fraction = ""] = match;
  return { sign: sign && /[1-9]/.test(whole + fraction) ? "−" : "", whole, fraction };
}

const group = (digits: string) => digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");

/** At least two decimals; unit prices with more keep their significant digits. */
export function money(value: string): string {
  const parts = split(value);
  if (!parts) return value;
  const fraction = parts.fraction.replace(/0+$/, "").padEnd(2, "0");
  return `${parts.sign}${group(parts.whole)}.${fraction}`;
}

/** Quantities and calculation results keep the scale the API sent. */
export function decimal(value: string): string {
  const parts = split(value);
  if (!parts) return value;
  const fraction = parts.fraction && `.${parts.fraction}`;
  return `${parts.sign}${group(parts.whole)}${fraction}`;
}

export const isPositive = (value: string) => /^\d/.test(value) && /[1-9]/.test(value);

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function date(iso: string): string {
  const [year, month, day] = iso.slice(0, 10).split("-");
  return `${Number(day)} ${MONTHS[Number(month) - 1]} ${year}`;
}

export function dateTime(iso: string): string {
  const utc = new Date(iso).toISOString();
  return `${date(utc)}, ${utc.slice(11, 16)} UTC`;
}

export const milliseconds = (ms: number) =>
  ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`;
