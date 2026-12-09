# Wave client VR-ready lifecycle fix

The ready notification can arrive before Activity creation finishes, or after a service reconnect installs a new `WvrVRPlatform`. The replacement can miss `onCreate` because the first platform already consumed the deferred lifecycle queue. Enabling Android VR mode in either case can dereference an uninitialized Activity in `VRVrModeService`.

The delegate retains the first ready result until the Activity and current platform finish creation. A replacement receives the Activity's creation state before its ready event. Duplicate notifications are ignored for that platform, Activity observers run once, and a finishing or destroyed Activity discards late notifications.

## Verification

From the repository root, set `JAVA_HOME` to a JDK and `ANDROID_HOME` to an SDK with platform 36 and build tools 36.1.0. Run `python3 patches/client-sdk-vr-ready/build.py` to rebuild from patch5 and compare the resulting Maven artifacts byte for byte. Add `--apply` to update them.

The build tests all six orderings of Activity creation, service connection and VR readiness, as well as duplicate notifications, reentrant callbacks, replacement platforms and Activity retirement. It also verifies that the two DEX grafts change only the three lifecycle classes and that the client module's only changed entry is `classes.dex`.
