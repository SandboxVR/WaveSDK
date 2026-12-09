package android.os;

public final class Looper {
    public boolean quit;

    public void quitSafely() {
        quit = true;
    }
}
