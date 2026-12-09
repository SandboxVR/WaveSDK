package com.htc.vr.sdk;

import android.os.Handler;
import android.os.IBinder;

// Selective donor for HTC's connector. The first five fields belong to HTC.
public class VRConfigServiceConnector {
    Handler mHandler;
    private IBinder mService;
    private boolean mServiceConnected;
    private Runnable mUpdateVirtualWall;
    private boolean virtualWallNeedUpdate;

    private boolean wallPending;
    private boolean wallRetired;
    private WallUpdate queuedWallUpdate;

    final synchronized void requestWallConfigUpdate() {
        if (wallRetired) return;
        wallPending = true;
        scheduleWallUpdate(true);
    }

    final synchronized void requestWallClientUpdate() {
        if (wallRetired) return;
        wallPending = true;
        scheduleWallUpdate(false);
    }

    final synchronized void wallHandlerReady(Handler handler) {
        if (wallRetired) {
            handler.getLooper().quitSafely();
            return;
        }
        if (mHandler != null && mHandler != handler) {
            cancelQueuedWallUpdate();
            mHandler.getLooper().quitSafely();
        }
        mHandler = handler;
        scheduleWallUpdate(false);
    }

    final synchronized void wallServiceReady(IBinder service) {
        if (wallRetired || service == null) return;
        if (!mServiceConnected || mService != service) {
            cancelQueuedWallUpdate();
            mService = service;
            mServiceConnected = true;
            wallPending = true;  // A new binding may supply different settings.
        }
        scheduleWallUpdate(false);
    }

    final synchronized void wallServiceGone() {
        if (wallRetired) return;
        cancelQueuedWallUpdate();
        mServiceConnected = false;
        mService = null;
    }

    final synchronized void retireWallUpdates() {
        wallRetired = true;
        wallPending = false;
        virtualWallNeedUpdate = false;
        cancelQueuedWallUpdate();
        // HTC's onDestroy still needs its binder and handler to unbind and quit.
    }

    private void cancelQueuedWallUpdate() {
        if (queuedWallUpdate == null) return;
        mHandler.removeCallbacks(queuedWallUpdate);
        queuedWallUpdate = null;
    }

    private void scheduleWallUpdate(boolean debounce) {
        if (!wallPending || mHandler == null || !mServiceConnected || mService == null) return;
        if (queuedWallUpdate != null) {
            if (!queuedWallUpdate.debounced) return;  // Already due at the next opportunity.
            cancelQueuedWallUpdate();
        }
        WallUpdate task = new WallUpdate(this, debounce);
        queuedWallUpdate = task;
        if (!mHandler.postDelayed(task, debounce ? 500L : 0L)) queuedWallUpdate = null;
    }

    final synchronized void runWallUpdate(WallUpdate task) {
        // removeCallbacks cannot cancel a message that the looper already dequeued.
        if (queuedWallUpdate != task) return;
        queuedWallUpdate = null;
        wallPending = false;
        virtualWallNeedUpdate = true;
        // HTC reads the current service settings here on its HandlerThread. Keep
        // disconnect and teardown from invalidating the service/context mid-apply.
        mUpdateVirtualWall.run();
        // The vendor leaves its flag set if the update could not be applied.
        // Retry only on the next notification. A reentrant request stays pending.
        if (!wallRetired && virtualWallNeedUpdate) wallPending = true;
    }

    static final class WallUpdate implements Runnable {
        final VRConfigServiceConnector owner;
        final boolean debounced;

        WallUpdate(VRConfigServiceConnector owner, boolean debounced) {
            this.owner = owner;
            this.debounced = debounced;
        }

        @Override
        public void run() {
            owner.runWallUpdate(this);
        }
    }
}
