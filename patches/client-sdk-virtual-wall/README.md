# Wave virtual-wall update lifecycle

The RC62 crash in `VRConfigServiceConnector.onConfigChanged` occurred when a configuration notification called `Handler.removeCallbacks` before the connector had installed its handler. In the patch8 client module, the client-ready and OEM service-connected callbacks also posted the virtual-wall runnable directly.

The connector now keeps one pending request per instance. A configuration change uses HTC's 500 ms delay once the connector is ready. Client readiness or a new service binding requests an immediate refresh. Handler creation and service connection can complete in either order. The worker reads the latest settings when it runs. If the handler rejects a post or HTC leaves its update flag set after an unsuccessful apply, the next notification can retry.

Disconnection invalidates queued work. Destruction cancels the queued callback, clears pending work and retires the connector before HTC unbinds the service and quits its looper. A callback already dequeued by Android checks its identity before applying anything. A vendor update already executing on the handler thread finishes before teardown can invalidate the context it is using.

## Verification

From the repository root, set `JAVA_HOME` to JDK 17 and `ANDROID_HOME` to an SDK with Android 36 and build tools 36.1.0. Then run the verification script.

```sh
python3 patches/client-sdk-virtual-wall/build.py
```

The script runs the host lifecycle regressions, checks the six original vendor method bodies, wires the tested code into the embedded module, and verifies the resulting Maven files byte for byte. Use `--apply` to generate the files from patch8. The embedded module's only changed member is `classes.dex`.
