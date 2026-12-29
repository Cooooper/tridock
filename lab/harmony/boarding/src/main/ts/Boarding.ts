export function boardingStatus(now: number, departure: number, cancelled: boolean): string {
  if (now < 0 || departure <= 0) return 'INVALID';
  if (cancelled) return 'CANCELLED';
  const minutes = departure - now;
  if (minutes > 30) return 'SCHEDULED';
  return minutes > 10 ? 'BOARDING' : 'CLOSED';
}
