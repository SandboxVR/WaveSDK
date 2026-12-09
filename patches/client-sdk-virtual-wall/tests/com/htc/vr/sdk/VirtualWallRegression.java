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
                applied.add(settings); // HTC reads current settings when its runnable executes.
                if (duringApply != null) {
                    Runnable action = duringApply;
                    duringApply = null;
                    action.run();
                }
                if (completeApply) dirty.setBoolean(owner, false); // HTC clears this on success.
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

        void expectApplied(Integer... expected) {
            List<Integer> values = Arrays.asList(expected);
            check(applied.equals(values), "Expected wall settings " + values + ", got " + applied);
        }
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private static void readiness(boolean serviceFirst) throws Exception {
        Fixture f = new Fixture();
        f.change(1);
        f.owner.requestWallClientUpdate();
        if (serviceFirst) f.serviceReady(); else f.handlerReady();
        f.change(2);
        f.change(3);
        check(f.handler.queued() == 0, "Work was posted before both prerequisites were ready");
        if (serviceFirst) f.handlerReady(); else f.serviceReady();
        f.handler.takeOnly(0).run();
        f.expectApplied(3);
        f.serviceReady();
        f.handlerReady();
        check(f.handler.queued() == 0, "Duplicate readiness repeated the update");
    }

    private static void liveUpdates() throws Exception {
        Fixture f = new Fixture();
        f.settings = 1;
        f.handlerReady();
        f.serviceReady();
        f.handler.takeOnly(0).run();
        f.expectApplied(1); // Initial service connection requests current settings by itself.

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
        f.serviceReady();
        Runnable stale = f.handler.takeOnly(0);
        f.owner.wallServiceGone();
        f.change(7);
        check(f.handler.queued() == 0, "Disconnected connector posted an update");
        f.owner.wallServiceReady(new Service());
        stale.run();
        f.expectApplied();
        f.handler.takeOnly(0).run();
        f.expectApplied(7);
    }

    private static void teardownBeforeReadiness(boolean serviceFirst) throws Exception {
        Fixture f = new Fixture();
        f.change(2);
        if (serviceFirst) f.serviceReady(); else f.handlerReady();
        f.owner.retireWallUpdates();
        if (serviceFirst) {
            f.handlerReady();
            check(f.handler.getLooper().quit, "A handler installed after teardown kept its worker alive");
        } else {
            f.serviceReady();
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
        old.serviceReady();
        Runnable stale = dequeueFirst ? old.handler.takeOnly(0) : null;
        old.owner.retireWallUpdates();
        check(old.handler.queued() == 0, "Retiring the connector left a pending message");

        Fixture replacement = new Fixture();
        replacement.settings = 9;
        replacement.handlerReady();
        replacement.serviceReady();
        if (stale != null) stale.run();
        old.change(8);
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

    private static void teardownDuringApply() throws Exception {
        Fixture f = new Fixture();
        f.settings = 1;
        f.handlerReady();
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

    private static void incompleteApplyWaitsForNotification() throws Exception {
        Fixture f = new Fixture();
        f.settings = 1;
        f.completeApply = false;
        f.handlerReady();
        f.serviceReady();
        f.handler.takeOnly(0).run();
        f.expectApplied(1);
        check(f.handler.queued() == 0, "Incomplete vendor update started a retry loop");

        f.settings = 2;
        f.completeApply = true;
        f.serviceReady(); // The same binding can now finish the pending update.
        f.handler.takeOnly(0).run();
        f.expectApplied(1, 2);
        f.serviceReady();
        check(f.handler.queued() == 0, "Successful retry left the connector pending");
    }

    private static void rejectedPostCanBeRetried() throws Exception {
        Fixture f = new Fixture();
        f.handlerReady();
        f.handler.rejectNextPost = true;
        f.serviceReady();
        check(f.handler.queued() == 0, "A rejected post was queued");
        f.settings = 8;
        f.owner.requestWallClientUpdate();
        f.handler.takeOnly(0).run();
        f.expectApplied(8);
    }

    public static void main(String[] args) throws Exception {
        readiness(false);
        readiness(true);
        liveUpdates();
        disconnectAndReconnect();
        teardownBeforeReadiness(false);
        teardownBeforeReadiness(true);
        teardownAfterPosting(false);
        teardownAfterPosting(true);
        reentrantSettingsChange();
        teardownDuringApply();
        incompleteApplyWaitsForNotification();
        rejectedPostCanBeRetried();
        System.out.println("PASS: virtual-wall readiness, latest settings, reconnect, teardown and stale callbacks");
    }
}
