package dev.tridock.boarding;

import org.junit.Test;
import static org.junit.Assert.assertEquals;

public class BoardingTest {
    @Test public void testInvalidClock() {
        assertEquals("INVALID", Boarding.status(-1, 100, false));
    }
    @Test public void testInvalidFlight() {
        assertEquals("INVALID", Boarding.status(0, 0, false));
    }
    @Test public void testCancelled() {
        assertEquals("CANCELLED", Boarding.status(85, 100, true));
    }
    @Test public void testScheduled() {
        assertEquals("SCHEDULED", Boarding.status(69, 100, false));
    }
    @Test public void testOpenBoundary() {
        assertEquals("BOARDING", Boarding.status(70, 100, false));
    }
    @Test public void testBoarding() {
        assertEquals("BOARDING", Boarding.status(80, 100, false));
    }
    @Test public void testLastCall() {
        assertEquals("BOARDING", Boarding.status(89, 100, false));
    }
    @Test public void testCloseBoundary() {
        assertEquals("CLOSED", Boarding.status(90, 100, false));
    }
    @Test public void testDeparted() {
        assertEquals("CLOSED", Boarding.status(101, 100, false));
    }
    @Test public void testCancelAfterClose() {
        assertEquals("CANCELLED", Boarding.status(98, 100, true));
    }
}
