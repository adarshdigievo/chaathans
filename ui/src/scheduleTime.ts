/** Keep uncommon expressions exact. The host computes every occurrence. */
export function cadence(cron?: string | null) {
  const match = cron?.trim().match(/^(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+(\*|1-5|[0-7])$/);
  if (!match || +match[1] > 59 || +match[2] > 23) return cron;
  const days = match[3] === "*" ? "Daily" : match[3] === "1-5" ? "Weekdays" :
    ["Sundays","Mondays","Tuesdays","Wednesdays","Thursdays","Fridays","Saturdays","Sundays"][+match[3]];
  return days + " at " + match[2].padStart(2,"0") + ":" + match[1].padStart(2,"0");
}

export function scheduleTime(stamp: string, zone?: string | null) {
  const date = new Date(stamp);
  try {
    return date.toLocaleString(undefined, {timeZone:zone || undefined, month:"short", day:"numeric",
      hour:"numeric", minute:"2-digit", timeZoneName:zone ? "short" : undefined});
  } catch {
    return date.toLocaleString() + " (local time)";
  }
}
