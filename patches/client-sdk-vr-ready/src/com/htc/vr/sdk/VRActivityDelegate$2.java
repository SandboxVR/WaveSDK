package com.htc.vr.sdk;

// Donor for HTC's existing decorator listener.
class VRActivityDelegate$2 {
    final VRActivityDelegate this$0;
    VRActivityDelegate$2(VRActivityDelegate owner) { this$0 = owner; }
    public native void originalPlatformConnection();

    public void onConnected() {
        if (!this$0.acceptsWaveReady()) return;
        this$0.beginPlatformConnection();
        originalPlatformConnection();
        this$0.finishPlatformConnection();
    }

    private void callOnVrEnvironmentVerifyCompleted(boolean externalDisplay) {
        this$0.requestWaveReady(externalDisplay);
    }
}
