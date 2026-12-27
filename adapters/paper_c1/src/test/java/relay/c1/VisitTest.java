package relay.c1;

public final class VisitTest {
    public static void main(String[] args) {
        Visit visit = new Visit();
        assert !visit.read(true); // a pad and a plausible position cannot register themselves
        visit.enter();
        assert !visit.read(false); // a failed MARK never becomes a positive on repair
        assert !visit.read(true);
        visit.enter();
        assert !visit.read(true);
        assert visit.read(true);
        assert !visit.read(false);
        assert !visit.read(true);
        visit.enter();
        assert !visit.read(true);
        visit.clear();
        assert !visit.read(true);
        System.out.println("C1 Visit registration/current/retirement checks passed");
    }
}
