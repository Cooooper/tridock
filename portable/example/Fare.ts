export function due(price: number, coupon: number): number {
  if (price < 0 || coupon < 0) return -1;
  return Math.max(0, price - coupon);
}
