package dev.tridock.boarding;

public final class Boarding {
    private Boarding() {}
    public static String status(int now, int departure, boolean cancelled) {
        if (now < 0 || departure <= 0) return "INVALID";
        if (cancelled) return "CANCELLED";
        int minutes = departure - now;
        if (minutes > 30) return "SCHEDULED";
        return minutes > 10 ? "BOARDING" : "CLOSED";
    }
}
