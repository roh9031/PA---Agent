export function ageOn(birthDate: string, on: string): number | null {
  const b = new Date(birthDate + "T00:00:00Z");
  const d = new Date(on.length <= 10 ? on + "T00:00:00Z" : on);
  if (Number.isNaN(b.getTime()) || Number.isNaN(d.getTime())) return null;
  let age = d.getUTCFullYear() - b.getUTCFullYear();
  const before =
    d.getUTCMonth() < b.getUTCMonth() ||
    (d.getUTCMonth() === b.getUTCMonth() && d.getUTCDate() < b.getUTCDate());
  if (before) age -= 1;
  return age;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** 2026-02-23 -> 23 Feb 2026 (dates are shown the same way everywhere). */
export function day(iso: string | null | undefined): string {
  if (!iso) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  if (!m) return iso;
  return `${Number(m[3])} ${MONTHS[Number(m[2]) - 1]} ${m[1]}`;
}

/** An ISO timestamp as "23 Feb 2026, 15:04" in the viewer's time zone. */
export function moment(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}, ${hh}:${mm}`;
}

export function member(patient: { birth_date?: string | null; gender?: string | null }, on?: string): string {
  const age = patient.birth_date ? ageOn(patient.birth_date, on ?? new Date().toISOString()) : null;
  const sex = patient.gender ? patient.gender.charAt(0).toUpperCase() : "";
  return [age !== null ? `${age} y` : "", sex].filter(Boolean).join(" ");
}
