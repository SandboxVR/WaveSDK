package com.htc.vr.sdk;

import android.os.Handler;
import android.os.IBinder;
import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;

public final class VirtualWallRegression {
    private static final class Service implements IBinder {}

    private static final class Fixture {
        final VRConfigServiceConnector owner = new VRConfigServiceConnector();
        final Handler handler = new Handler();
        final IBinder service = new Service();
        final List<Integer> applied = new ArrayList<>();
        final Field dirty;
        int settings;
        int attempts;
        Runnable duringApply;
        boolean completeApply = true;

        Fixture() throws ReflectiveOperationException {
            Field update = VRConfigServiceConnector.class.getDeclaredField("mUpdateVirtualWall");
            update.setAccessible(true);
            dirty = VRConfigServiceConnector.class.getDeclaredField("virtualWallNeedUpdate");
            dirty.setAccessible(true);
            update.set(owner, (Runnable) this::apply);
        }

        private void apply() {
            try {
                check(dirty.getBoolean(owner), "Vendor update ran without a dirty configuration");
                attempts++;
                int currentSettings = settings; // HTC reads the latest settings on the worker.
                if (duringApply != null) {
                    Runnable action = duringApply;
                    duringApply = null;
                    action.run();
                }
                if (completeApply) {
                    applied.add(currentSettings);
                    dirty.setBoolean(owner, false);
                }
            } catch (IllegalAccessException e) {
                throw new AssertionError(e);
            }
        }

        void change(int value) {
            settings = value;
            owner.requestWallConfigUpdate();
        }

        void handlerReady() {
            owner.wallHandlerReady(handler);
        }

        void serviceReady() {
            owner.wallServiceReady(service);
        }

        void overlayReady() {
            owner.requestWallClientUpdate();
        }

        void expectApplied(Integer... expected) {
            List<Integer> values = Arrays.asList(expected);
            check(applied.equals(values), "Expected wall settings " + values + ", got " + applied);
        }
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private static void readiness(String order) throws Exception {
        Fixture f = new Fixture();
        f.change(1);
        boolean handler = false;
        boolean overlay = false;
        // All three events can arrive before the worker gets its first turn.
        for (int i = 0; i < order.length(); i++) {
            switch (order.charAt(i)) {
                case 'H': f.handlerReady(); handler = true; break;
                case 'O': f.overlayReady(); overlay = true; break;
                case 'S': f.serviceReady(); break;
                default: throw new AssertionError(order);
            }
            f.change(i + 2);
            check(f.handler.queued() == (handler && overlay ? 1 : 0),
                    "Incorrect readiness after " + order.substring(0, i + 1));
        }
        f.handler.takeOnly(0).run();
        f.expectApplied(4);
        f.serviceReady();
        f.handlerReady();
        check(f.handler.queued() == 0, "Unchanged binding or handler repeated the update");
    }

    private static void serviceNeverConnects() throws Exception {
        Fixture f = new Fixture();
        f.change(1);
        f.handlerReady();
        f.change(2);
        check(f.handler.queued() == 0, "Tried to apply before the native overlay was ready");
        f.overlayReady();
        f.handler.takeOnly(0).run();
        f.expectApplied(2);
        f.change(3);
        f.change(4);
        f.handler.takeOnly(500).run();
        f.expectApplied(2, 4);
        f.owner.retireWallUpdates();
        check(f.handler.queued() == 0, "Waiting for an OEM binder kept work alive");
    }

    private static void overlayRecreated() throws Exception {
        Fixture f = new Fixture();
        f.serviceReady();
        f.handlerReady();
        f.change(1);
        check(f.handler.queued() == 0, "The live OEM binding cannot establish overlay readiness");
        f.overlayReady();
        f.handler.takeOnly(0).run();
        f.expectApplied(1);

        f.change(2);
        f.handler.takeOnly(500).run();
        f.expectApplied(1, 2);
        f.overlayReady(); // Recreating the native overlay needs a fresh copy of the settings.
        f.handler.takeOnly(0).run();
        f.expectApplied(1, 2, 2);
        check(f.handler.queued() == 0, "Overlay creation posted more than one update");
    }

    private static void overlayShutdown(boolean dequeueFirst, boolean retire) throws Exception {
        Fixture f = new Fixture();
        f.handlerReady();
        f.overlayReady();
        f.handler.takeOnly(0).run();
        f.change(1);
        Runnable old = dequeueFirst ? f.handler.takeOnly(500) : null;
        f.owner.wallOverlayGone();
        f.owner.wallOverlayGone();
        if (old == null && f.handler.queued() != 0) {
            old = f.handler.takeOnly(500); // A nonblocking pause can leave a message for the looper to drain.
        }
        if (old != null && !dequeueFirst) {
            old.run(); // Dispatch before any other event has a chance to cancel it.
            old = null;
        }
        check(f.attempts == 1, "Callback invoked the vendor during native overlay loss");
        f.change(2);
        f.serviceReady();
        f.owner.wallServiceGone();
        f.owner.wallServiceReady(new Service());
        f.handlerReady();
        f.change(3);
        check(f.handler.queued() == 0, "Settings or service notification revived a lost overlay");

        if (retire) {
            f.owner.retireWallUpdates();
            f.owner.wallOverlayGone();
        }
        f.overlayReady();
        if (old != null) old.run(); // A dequeued callback must never target the replacement.
        check(f.attempts == 1, "Old overlay's dequeued update invoked the vendor");
        if (retire) {
            f.expectApplied(0);
            check(f.handler.queued() == 0, "Terminal retirement replayed pending settings");
        } else {
            f.handler.takeOnly(0).run();
            f.expectApplied(0, 3);
            check(f.handler.queued() == 0 && f.attempts == 2, "Settings replayed more than once");
        }
    }

    private static void pendingImmediateWorkBeforeOverlayReplacement(boolean dequeueFirst) throws Exception {
        Fixture f = new Fixture();
        f.handlerReady();
        f.change(1);
        f.overlayReady();
        Runnable old = dequeueFirst ? f.handler.takeOnly(0) : null;
        f.owner.wallOverlayGone();
        f.change(2);
        f.overlayReady(); // No intervening service or handler callback to clean up the old request.
        if (old != null) old.run();
        check(f.attempts == 0, "Dequeued immediate callback ran against a replacement overlay");
        f.handler.takeOnly(0).run();
        f.expectApplied(2);
    }

    private static void liveUpdates() throws Exception {
        Fixture f = new Fixture();
        f.settings = 1;
        f.handlerReady();
        f.overlayReady();
        f.serviceReady();
        f.handler.takeOnly(0).run();
        f.expectApplied(1);

        f.change(2);
        f.change(3);
        f.handler.takeOnly(500).run();
        f.expectApplied(1, 3);

        f.change(4);
        Runnable stale = f.handler.takeOnly(500);
        f.settings = 5;
        f.owner.requestWallClientUpdate();
        stale.run(); // An already-dequeued message can no longer be cancelled by Handler.
        f.expectApplied(1, 3);
        f.handler.takeOnly(0).run();
        f.expectApplied(1, 3, 5);
        check(f.handler.queued() == 0, "Spurious follow-up update");
    }

    private static void disconnectAndReconnect() throws Exception {
        Fixture f = new Fixture();
        f.handlerReady();
        f.overlayReady();
        f.serviceReady();
        f.handler.takeOnly(0).run();
        f.change(6);
        Runnable stale = f.handler.takeOnly(500);
        f.owner.wallServiceGone();
        stale.run();
        f.expectApplied(0);
        f.handler.takeOnly(0).run(); // Original settings still apply through the bundle path.
        f.expectApplied(0, 6);
        f.change(7);
        f.handler.takeOnly(500).run();
        f.expectApplied(0, 6, 7);
        f.owner.wallServiceReady(new Service());
        f.handler.takeOnly(0).run();
        f.expectApplied(0, 6, 7, 7);
        f.owner.wallServiceGone();
        check(f.handler.queued() == 0, "Idle service disconnect scheduled unrelated work");
    }

    private static void replaceHandlerDuringUpdate(boolean dequeueFirst) throws Exception {
        Fixture f = new Fixture();
        f.handlerReady();
        f.overlayReady();
        f.handler.takeOnly(0).run();
        f.change(1);
        Runnable stale = dequeueFirst ? f.handler.takeOnly(500) : null;
        Handler replacement = new Handler();
        f.owner.wallHandlerReady(replacement);
        check(f.handler.getLooper().quit && f.handler.queued() == 0, "Old handler retained work or its looper");
        f.change(2);
        if (stale != null) stale.run();
        f.expectApplied(0);
        replacement.takeOnly(0).run();
        f.expectApplied(0, 2);
        check(replacement.queued() == 0, "Handler replacement replayed a stale update");
    }

    private static void teardownBeforeReadiness(boolean overlayFirst) throws Exception {
        Fixture f = new Fixture();
        f.change(2);
        f.serviceReady();
        if (overlayFirst) f.overlayReady(); else f.handlerReady();
        f.owner.retireWallUpdates();
        if (overlayFirst) {
            f.handlerReady();
            check(f.handler.getLooper().quit, "A handler installed after teardown kept its worker alive");
        } else {
            f.overlayReady();
        }
        f.change(3);
        f.owner.requestWallClientUpdate();
        f.owner.retireWallUpdates();
        check(f.handler.queued() == 0, "Late callback revived a retired connector");
        f.expectApplied();
    }

    private static void teardownAfterPosting(boolean dequeueFirst) throws Exception {
        Fixture old = new Fixture();
        old.handlerReady();
        old.overlayReady();
        old.serviceReady();
        Runnable stale = dequeueFirst ? old.handler.takeOnly(0) : null;
        old.owner.retireWallUpdates();
        check(old.handler.queued() == 0, "Retiring the connector left a pending message");

        Fixture replacement = new Fixture();
        replacement.settings = 9;
        replacement.handlerReady();
        replacement.overlayReady();
        replacement.serviceReady();
        if (stale != null) stale.run();
        old.change(8);
        old.overlayReady();
        old.serviceReady();
        check(old.handler.queued() == 0, "Retired connector posted into its old handler");
        old.expectApplied();
        replacement.handler.takeOnly(0).run();
        replacement.expectApplied(9);
    }

    private static void reentrantSettingsChange() throws Exception {
        Fixture f = new Fixture();
        f.settings = 1;
        f.handlerReady();
        f.overlayReady();
        f.serviceReady();
        f.duringApply = () -> f.change(2);
        f.handler.takeOnly(0).run();
        f.handler.takeOnly(500).run();
        f.expectApplied(1, 2);
        check(f.handler.queued() == 0, "Reentrant change applied more than once");
    }

    private static void await(CountDownLatch latch) {
        try {
            check(latch.await(5, TimeUnit.SECONDS), "Timed out waiting for the callback fixture");
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new AssertionError(e);
        }
    }

    private static void nativePauseDuringApply() throws Exception {
        Fixture f = new Fixture();
        f.handlerReady();
        f.overlayReady();
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch canFinish = new CountDownLatch(1);
        f.duringApply = () -> {
            entered.countDown();
            await(canFinish);
        };
        FutureTask<Void> applyTask = new FutureTask<>(f.handler.takeOnly(0), null);
        Thread applying = new Thread(applyTask);
        applying.setDaemon(true);
        applying.start();
        try {
            await(entered);
            FutureTask<Void> pause = new FutureTask<>(f.owner::wallOverlayGone, null);
            Thread nativeThread = new Thread(pause);
            nativeThread.setDaemon(true);
            nativeThread.start();
            pause.get(2, TimeUnit.SECONDS); // Must finish while the vendor apply still owns the monitor.
        } finally {
            canFinish.countDown();
        }
        applyTask.get(5, TimeUnit.SECONDS);
        f.change(2);
        check(f.handler.queued() == 0, "Finishing the vendor apply revived the paused overlay");
        f.overlayReady();
        f.handler.takeOnly(0).run();
        f.expectApplied(0, 2);
    }

    private static void teardownDuringApply() throws Exception {
        Fixture f = new Fixture();
        f.settings = 1;
        f.handlerReady();
        f.overlayReady();
        f.serviceReady();
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch canFinish = new CountDownLatch(1);
        CountDownLatch retiring = new CountDownLatch(1);
        f.duringApply = () -> {
            // Queue another update while the first one is running.
            f.change(2);
            entered.countDown();
            await(canFinish);
        };
        FutureTask<Void> applyTask = new FutureTask<>(f.handler.takeOnly(0), null);
        FutureTask<Void> retireTask = new FutureTask<>(() -> {
            retiring.countDown();
            f.owner.retireWallUpdates();
        }, null);
        Thread applying = new Thread(applyTask);
        Thread teardown = new Thread(retireTask);
        applying.setDaemon(true);
        teardown.setDaemon(true);
        applying.start();
        try {
            await(entered);
            teardown.start();
            await(retiring);
            // Let retirement either block on the running apply or return.
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
            while (teardown.getState() == Thread.State.RUNNABLE && System.nanoTime() < deadline) {
                Thread.yield();
            }
            Thread.State state = teardown.getState();
            check(state == Thread.State.BLOCKED || state == Thread.State.WAITING || state == Thread.State.TIMED_WAITING,
                    "Teardown must protect the vendor context until the active apply finishes");
        } finally {
            canFinish.countDown();
        }
        applyTask.get(5, TimeUnit.SECONDS);
        retireTask.get(5, TimeUnit.SECONDS);
        f.expectApplied(1);
        check(f.handler.queued() == 0, "Teardown retained the follow-up update");
    }

    private static void incompleteApplyWaitsForNotification(boolean initiallyConnected) throws Exception {
        Fixture f = new Fixture();
        f.settings = 1;
        f.completeApply = false;
        f.handlerReady();
        f.overlayReady();
        if (initiallyConnected) f.serviceReady();
        f.handler.takeOnly(0).run();
        check(f.attempts == 1, "Expected one incomplete apply");
        f.expectApplied();
        check(f.handler.queued() == 0, "Incomplete vendor update started a retry loop");

        f.settings = 2;
        f.completeApply = true;
        f.serviceReady(); // Either the first binding or a later notification can now supply the settings.
        f.handler.takeOnly(0).run();
        f.expectApplied(2);
        f.serviceReady();
        check(f.handler.queued() == 0, "Successful retry left the connector pending");
    }

    private static void rejectedPostCanBeRetried() throws Exception {
        Fixture f = new Fixture();
        f.handlerReady();
        f.serviceReady();
        f.handler.rejectNextPost = true;
        f.overlayReady();
        check(!f.handler.rejectNextPost && f.handler.queued() == 0, "Expected a rejected post on first readiness");
        f.settings = 8;
        f.owner.requestWallClientUpdate();
        f.handler.takeOnly(0).run();
        f.expectApplied(8);
    }

    public static void main(String[] args) throws Exception {
        for (String order : Arrays.asList("HOS", "HSO", "OHS", "OSH", "SHO", "SOH")) readiness(order);
        serviceNeverConnects();
        overlayRecreated();
        overlayShutdown(false, false);
        overlayShutdown(true, false);
        overlayShutdown(true, true);
        pendingImmediateWorkBeforeOverlayReplacement(false);
        pendingImmediateWorkBeforeOverlayReplacement(true);
        nativePauseDuringApply();
        liveUpdates();
        disconnectAndReconnect();
        replaceHandlerDuringUpdate(false);
        replaceHandlerDuringUpdate(true);
        teardownBeforeReadiness(false);
        teardownBeforeReadiness(true);
        teardownAfterPosting(false);
        teardownAfterPosting(true);
        reentrantSettingsChange();
        teardownDuringApply();
        incompleteApplyWaitsForNotification(false);
        incompleteApplyWaitsForNotification(true);
        rejectedPostCanBeRetried();
        System.out.println("PASS: virtual-wall overlay readiness, absent OEM service, latest settings, reconnect and teardown");
    }
}
