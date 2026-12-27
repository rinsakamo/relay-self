package relay.c1;

/** A walk into the selected cell is not a usable-site witness on its own. */
final class Visit {
    private int phase;

    void enter() { phase = 1; }
    void clear() { phase = 0; }

    boolean read(boolean usable) {
        if (!usable) clear();
        if (phase == 1) {
            phase = 2; // MARK
            return false;
        }
        return phase == 2; // a later distinct read (CURRENT)
    }
}
