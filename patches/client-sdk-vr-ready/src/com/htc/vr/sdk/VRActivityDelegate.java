package com.htc.vr.sdk;

import android.app.Activity;
import android.os.Bundle;
import com.htc.vr.sdk.wvrvrplatform.WvrVRPlatform;

// Selective donor. The graft keeps HTC's fields and original lifecycle implementations.
public class VRActivityDelegate {
    private Activity mOwner;
    VRPlatformInterface mVRPlatform;
    private boolean mVrEnvironmentVerifyCompleted;

    private boolean activityCreated;
    private boolean activityRetired;
    private boolean platformConnected;
    private boolean readyPending;
    private boolean pendingExternalDisplay;
    private Bundle creationState;
    private VRPlatformInterface notifiedPlatform;

    public native void originalActivityCreate(Bundle state);
    public native void originalActivityDestroy();
    public native void onVrEnvironmentVerifyCompleted(boolean externalDisplay);

    public void onCreate(Bundle state) {
        originalActivityCreate(state);
        if (activityRetired) return;
        creationState = state;
        if (platformConnected && acceptsWaveReady()) {
            ((WvrVRPlatform) mVRPlatform).ensureActivityCreated(state);
        }
        activityCreated = true;
        dispatchWaveReady();
    }

    public void onDestroy() {
        activityRetired = true;
        readyPending = false;
        creationState = null;
        notifiedPlatform = null;
        originalActivityDestroy();
    }

    boolean acceptsWaveReady() {
        return !activityRetired && mOwner != null && !mOwner.isFinishing() && !mOwner.isDestroyed();
    }

    void beginPlatformConnection() {
        platformConnected = false;
    }

    void finishPlatformConnection() {
        if (!acceptsWaveReady()) return;
        // A replacement gets an empty deferred command queue after the first replay.
        if (activityCreated) {
            ((WvrVRPlatform) mVRPlatform).ensureActivityCreated(creationState);
        }
        platformConnected = true;
        dispatchWaveReady();
    }

    void requestWaveReady(boolean externalDisplay) {
        if (!acceptsWaveReady() || (platformConnected && notifiedPlatform == mVRPlatform)) return;
        if (!readyPending) {
            readyPending = true;
            pendingExternalDisplay = externalDisplay;
        }
        dispatchWaveReady();
    }

    private void dispatchWaveReady() {
        if (!readyPending || !activityCreated || !platformConnected || !acceptsWaveReady()) return;
        readyPending = false;
        if (notifiedPlatform == mVRPlatform) return;
        notifiedPlatform = mVRPlatform;
        if (mVrEnvironmentVerifyCompleted) {
            // A replacement needs its own ready event. Activity listeners have already run.
            mVRPlatform.onVrEnvironmentVerifyCompleted(pendingExternalDisplay);
        } else {
            mVrEnvironmentVerifyCompleted = true;
            onVrEnvironmentVerifyCompleted(pendingExternalDisplay);
        }
    }
}
