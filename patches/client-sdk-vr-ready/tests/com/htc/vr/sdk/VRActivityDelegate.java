package com.htc.vr.sdk;

import android.app.Activity;
import android.os.Bundle;
import com.htc.vr.sdk.wvrvrplatform.WvrVRPlatform;

public class VRActivityDelegate {
    private final Activity mOwner = new Activity();
    VRPlatformInterface mVRPlatform;
    private boolean mVrEnvironmentVerifyCompleted;
    // Stand-ins for HTC's deferred onCreate command and notification fan-out.
    boolean queuedCreate;
    Bundle queuedState;
    int notifications;
    public void onCreate(Bundle state) {
        if (mVRPlatform == null) {
            queuedCreate = true;
            queuedState = state;
        } else {
            ((WvrVRPlatform) mVRPlatform).onCreate(state);
        }
    }
    public void onDestroy() { mOwner.destroyed = true; }
    public void onVrEnvironmentVerifyCompleted(boolean externalDisplay) {
        notifications++;
        mVRPlatform.onVrEnvironmentVerifyCompleted(externalDisplay);
    }
    Activity activity() { return mOwner; }
}
