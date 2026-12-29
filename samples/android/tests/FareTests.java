import dev.tridock.fare.Fare;

public class FareTests {
    public static void main(String[] args) {
        check("discount", 18000, 1500, 16500);
        check("floor", 100, 200, 0);
        check("zero", 0, 0, 0);
        check("invalid", 1, -1, -1);
    }
    static void check(String name, int price, int coupon, int expected) {
        if (Fare.due(price, coupon) != expected) throw new AssertionError(name);
        System.out.println("PASS " + name);
    }
}
