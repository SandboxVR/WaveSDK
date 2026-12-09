# Wave CPU utilization sampler

The adaptive-quality worker and performance reporter read cumulative CPU counters from `/proc/stat`. Patch6 converted each decimal field with `std::stoi`, which throws once a counter exceeds `INT_MAX`. Patch7 reads the first seven CPU accounting fields as unsigned 64-bit values and checks the range during parsing.

The sampler subtracts consecutive readings of each field before summing the elapsed ticks. The percentage calculation uses floating point after subtraction, so the sum and the multiplication by 100 can exceed the integer range. A decreasing counter, a change in CPU topology or a sample with no elapsed ticks establishes a new baseline and returns Wave's existing unavailable result (`-1`). A failed or malformed read invalidates the baseline. No sample is emitted until there are two comparable readings. This also covers a wrap at `UINT64_MAX`.

With all eight cores present, the result is the higher of the two four-core group averages. With fewer cores, it uses the aggregate row. Each Wave manager has its own baseline.

## Manager lifetime

The performance reporter runs in the compositor's frame submission path (`Submit` → `updateDebugMonitor`). It shares the process-lifetime performance manager with the adaptive-quality worker. HTC's native manager destruction joins that worker. The reporter runs on the submitting thread. In patch7, the JNI init/reset and destroy paths could free the baseline while a reporter still held it. SSVR requests render looper shutdown asynchronously during Activity destruction.

The sampler, reset and destruction now use the same atomic history slot. A poll claims the baseline before accessing it. A competing poll skips the interval. Reset invalidates the claim and starts a new baseline. Destruction closes the slot until the next reset. If either operation retires an active poll, that poll frees its own allocation and returns `-1`. Its unique claim prevents a late completion from overwriting another poll at the same manager address.

## Build and verification

From the SDK repository root, run `python3 patches/client-sdk-cpu-counters/build.py --ndk <path-to-ndk-25.1.8937393>`. The script rebuilds from the patch6 commit and checks the Maven artifacts byte for byte. Add `--apply` to replace the checked-in patch6 or patch7 Maven artifacts.

The updated runtime has a new GNU Build ID visible through `PT_NOTE`. The compiler provides source-line and unwind information for `wave_cpu_usage`. Both copies of the compositor's Java runtime fingerprint are updated from the packaged ELF.

The pthread tests hold a poll inside its procfs read, run teardown, and check that a new session can sample safely while the old poll finishes. The ARM64 tests use Python with `unicorn==2.1.4` and exercise the packaged sampler and both vendor cleanup methods against simulated procfs samples.

```sh
clang -std=c11 -O2 -Wall -Wextra -Werror -pthread -fsanitize=address,undefined patches/client-sdk-cpu-counters/test_sampler.c -o /tmp/wave-cpu-sampler-test
/tmp/wave-cpu-sampler-test
clang -std=c11 -O1 -g -Wall -Wextra -Werror -pthread -fsanitize=thread patches/client-sdk-cpu-counters/test_sampler.c -o /tmp/wave-cpu-sampler-tsan
/tmp/wave-cpu-sampler-tsan
python3 patches/client-sdk-cpu-counters/test_runtime.py
```
