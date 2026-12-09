package com.htc.vr.sdk;

import com.htc.vr.sdk.wvrvrplatform.WvrVRPlatform;

class VRActivityDelegate$2 {
    final VRActivityDelegate this$0;
    WvrVRPlatform next;
    Runnable inConnection;
    VRActivityDelegate$2(VRActivityDelegate owner) { this$0 = owner; }
    public void onConnected() {
        this$0.mVRPlatform = next;
        if (inConnection != null) inConnection.run();
        if (this$0.queuedCreate) {
            next.onCreate(this$0.queuedState);
            this$0.queuedCreate = false;
        }
    }
    private void callOnVrEnvironmentVerifyCompleted(boolean display) {
        throw new AssertionError("ungated callback");
    }
    void ready(boolean display) { callOnVrEnvironmentVerifyCompleted(display); }
}
