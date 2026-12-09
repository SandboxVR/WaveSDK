package android.os;

import java.util.ArrayList;
import java.util.List;

// Tests explicitly dequeue callbacks to exercise the gap between dequeue and run.
public final class Handler {
    private static final class Message {
        final Runnable task;
        final long delayMs;

        Message(Runnable task, long delayMs) {
            this.task = task;
            this.delayMs = delayMs;
        }
    }

    private final Looper looper = new Looper();
    private final List<Message> messages = new ArrayList<>();
    public boolean rejectNextPost;

    public Looper getLooper() {
        return looper;
    }

    public boolean post(Runnable task) {
        return postDelayed(task, 0);
    }

    public boolean postDelayed(Runnable task, long delayMs) {
        if (rejectNextPost || looper.quit) {
            rejectNextPost = false;
            return false;
        }
        messages.add(new Message(task, delayMs));
        return true;
    }

    public void removeCallbacks(Runnable task) {
        messages.removeIf(message -> message.task == task);
    }

    public int queued() {
        return messages.size();
    }

    public Runnable takeOnly(long expectedDelayMs) {
        if (messages.size() != 1) throw new AssertionError("Expected one wall update, found " + messages.size());
        Message message = messages.remove(0);
        if (message.delayMs != expectedDelayMs) {
            throw new AssertionError("Expected delay " + expectedDelayMs + " ms, found " + message.delayMs);
        }
        return message.task;
    }
}
