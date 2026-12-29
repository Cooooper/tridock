package dev.tridock.fare;

/** Amounts are cents. Invalid input is rejected before applying the coupon. */
public final class Fare {
    private Fare() {}
    public static int due(int price, int coupon) {
        if (price < 0 || coupon < 0) return -1;
        return Math.max(0, price - coupon);
    }
}
