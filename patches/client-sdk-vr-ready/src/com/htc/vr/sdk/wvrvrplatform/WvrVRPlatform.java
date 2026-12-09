package com.htc.vr.sdk.wvrvrplatform;

import android.os.Bundle;
import com.htc.vr.sdk.VRPlatformInterface;

public abstract class WvrVRPlatform implements VRPlatformInterface {
    private boolean activityCreateCompleted;
    public native void originalPlatformCreate(Bundle state);

    public void onCreate(Bundle state) {
        originalPlatformCreate(state);
        activityCreateCompleted = true;
    }

    public void ensureActivityCreated(Bundle state) {
        if (!activityCreateCompleted) onCreate(state);
    }
}
