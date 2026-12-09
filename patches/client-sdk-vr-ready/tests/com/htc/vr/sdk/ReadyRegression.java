package com.htc.vr.sdk;

import android.os.Bundle;
import com.htc.vr.sdk.wvrvrplatform.WvrVRPlatform;

public class ReadyRegression {
    static void check(boolean value) {
        if (!value) throw new AssertionError();
    }
    static void ordering(String order) {
        VRActivityDelegate delegate = new VRActivityDelegate();
        VRActivityDelegate$2 listener = new VRActivityDelegate$2(delegate);
        WvrVRPlatform first = new WvrVRPlatform();
        listener.next = first;
        Bundle state = new Bundle();
        for (int i = 0; i < order.length(); i++) {
            switch (order.charAt(i)) {
                case 'C': delegate.onCreate(state); break;
                case 'B': listener.onConnected(); break;
                case 'R': listener.ready(false); listener.ready(true); break;
                default: throw new AssertionError();
            }
            check(first.verified == (i == 2 ? 1 : 0));
        }
        check(first.creates == 1 && first.receivedState == state && !first.display);
        check(delegate.notifications == 1);

        WvrVRPlatform replacement = new WvrVRPlatform();
        listener.next = replacement;
        listener.inConnection = () -> listener.ready(true);
        replacement.whileCreating = () -> {
            listener.ready(false);
            check(replacement.verified == 0);
        };
        listener.onConnected();
        listener.ready(false);
        check(replacement.creates == 1 && replacement.receivedState == state);
        check(replacement.verified == 1 && replacement.display && delegate.notifications == 1);
    }
    public static void main(String[] args) {
        for (String order : new String[]{"CBR", "CRB", "BCR", "BRC", "RCB", "RBC"}) ordering(order);
        // Model the crash before any ready callback reached the first platform.
        VRActivityDelegate d = new VRActivityDelegate();
        VRActivityDelegate$2 l = new VRActivityDelegate$2(d);
        d.onCreate(null);
        l.next = new WvrVRPlatform();
        l.onConnected();
        WvrVRPlatform second = l.next = new WvrVRPlatform();
        l.onConnected();
        l.ready(true);
        check(second.creates == 1 && second.verified == 1 && d.notifications == 1);

        for (boolean destroy : new boolean[]{true, false}) {
            d = new VRActivityDelegate();
            l = new VRActivityDelegate$2(d);
            l.next = new WvrVRPlatform();
            l.ready(true);
            d.onCreate(null);
            if (destroy) d.onDestroy(); else d.activity().finishing = true;
            l.onConnected();
            l.ready(false);
            check(l.next.creates == 0 && l.next.verified == 0 && d.notifications == 0);
        }
        System.out.println("Passed all creation, connection, readiness, replacement and retirement cases");
    }
}
