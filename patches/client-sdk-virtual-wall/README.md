# Wave virtual-wall update lifecycle

The RC62 crash in `VRConfigServiceConnector.onConfigChanged` occurred when a configuration notification called `Handler.removeCallbacks` before the connector had installed its handler. In the patch8 client module, the client-ready and OEM service-connected callbacks also posted the virtual-wall runnable directly.

On a Focus 3 running RC69 with patch9, the same wall worker logged `OverlayManager is not ready` followed by `Set virtualWall property done.` The native method returns void when the manager is unavailable. On this launch, the later client-ready notification retried the settings. In a separate test Activity using the same module on the headset, a failed OEM bind left the latest complete configuration pending even after native client readiness.

The connector keeps the latest update pending until it has a handler and receives `triggerClientReady` from the native renderer. HTC emits this callback after it installs the overlay manager and sets its ready flag. The renderer's matching `triggerClientPause` clears connector readiness during shutdown. The callback can return immediately while a wall update is running. A queued worker checks readiness again before calling HTC. When a renderer is created again, its ready callback replaces any outstanding task and reapplies the current settings. Readiness flushes pending work immediately, and subsequent configuration changes use HTC's 500 ms debounce.

The worker reads the current bundle and decorator on its handler thread. HTC can use the OEM binder as a fallback when those sources are incomplete. A new binding requests a refresh. A disconnect invalidates the queued callback and reschedules pending work against the available configuration. A rejected post or an incomplete update can retry on the next notification.

Destruction cancels queued work, clears the pending request and retires the connector before HTC unbinds the service and quits the looper. An already-dequeued callback checks its identity before applying settings. If a worker is executing, connector retirement waits for it to finish.

## Verification

From the repository root, set `JAVA_HOME` to JDK 17 and `ANDROID_HOME` to an SDK with Android 36 and build tools 36.1.0. Then run the verification script.

```sh
python3 patches/client-sdk-virtual-wall/build.py
```

The script runs the host lifecycle regressions, checks the seven original vendor method bodies, wires the tested code into the embedded module, and verifies the resulting Maven files byte for byte. The build reconstructs from a pinned patch8 input. Use `--apply` to update a patch8 or patch9 Maven artifact. The embedded module's only changed member is `classes.dex`.

On a Focus 3, a test Activity withheld only its own OEM bind and submitted two copies of the device's current settings with numerically equivalent tile scales. After native client readiness, the candidate worker read the second scale and the renderer allocated the OEM tile texture. During renderer loss, an update stayed pending. The same connector processed the current bundle on recreation. A separate run with the OEM service connected also waited for renderer readiness. These checks observed the handler and renderer while preserving the headset's boundary configuration.
