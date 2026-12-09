package com.htc.vr.sdk.wvrvrplatform;

import android.os.Bundle;
import com.htc.vr.sdk.VRPlatformInterface;

public class WvrVRPlatform implements VRPlatformInterface {
    public Bundle receivedState;
    public int creates;
    public int verified;
    public boolean display;
    public Runnable whileCreating;
    public void onCreate(Bundle state) {
        if (++creates != 1) throw new AssertionError("duplicate platform initialization");
        if (whileCreating != null) whileCreating.run();
        receivedState = state;
    }
    public void onVrEnvironmentVerifyCompleted(boolean externalDisplay) {
        if (creates != 1) throw new AssertionError("VR mode without an Activity");
        display = externalDisplay;
        verified++;
    }
}
