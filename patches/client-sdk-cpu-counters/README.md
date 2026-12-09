# Wave CPU utilization sampler

The adaptive-quality worker and performance reporter read cumulative CPU counters from `/proc/stat`. Patch6 converted each decimal field with `std::stoi`, which throws once a counter exceeds `INT_MAX`. Patch7 reads the first seven CPU accounting fields as unsigned 64-bit values and checks the range during parsing.

The sampler subtracts consecutive readings of each field before summing the elapsed ticks. The percentage calculation uses floating point after subtraction, so the sum and the multiplication by 100 can exceed the integer range. A decreasing counter (including wrap at `UINT64_MAX`) or a change in CPU topology starts a new baseline. During that transition the sampler reports the manager's last measured percentage, including 0%. On a short interval with zero elapsed ticks in a required row, it returns the same percentage and keeps the earlier baseline so the ticks can accumulate. A failed or malformed procfs read clears both the baseline and the cached percentage. With no valid measurement yet, Wave reports `-1`.

With all eight cores present, the result is the higher of the two four-core group averages. With fewer cores, it uses the aggregate row. Each manager tracks its own baseline and percentage.

## Manager lifetime

The performance reporter runs in the compositor's frame submission path (`Submit` → `updateDebugMonitor`). It shares the process-lifetime performance manager with the adaptive-quality worker. HTC's native manager destruction joins that worker. The reporter runs on the submitting thread. In patch7, the JNI init/reset and destroy paths could free the baseline while a reporter still held it. SSVR requests render looper shutdown asynchronously during Activity destruction.

The sampler publishes the history owner and the cached percentage together in an aligned pair of the manager's CPU history slots. A competing poll can return the published percentage while the owner reads procfs. Reset retires the old baseline and carries the percentage forward until a fresh interval is available. Destruction clears the percentage and closes the sampler until the next reset. A retired poll releases its own allocation and returns the currently published value. Its private measurement cannot overwrite a newer result.

## Build and verification

From the SDK repository root, run `python3 patches/client-sdk-cpu-counters/build.py --ndk <path-to-ndk-25.1.8937393>`. The script rebuilds from the patch6 commit and checks the Maven artifacts byte for byte. Add `--apply` to regenerate Maven artifacts from a supported previous revision.

The updated runtime has a new GNU Build ID visible through `PT_NOTE`. The compiler provides source-line and unwind information for `wave_cpu_usage`. Both copies of the compositor's Java runtime fingerprint are updated from the packaged ELF.

The Android build uses lock-free 16-byte atomics. On x86-64 hosts, add `-mcx16` to the Clang test commands. The pthread tests hold a poll inside its procfs read, run teardown, and check that a new session can sample safely while the old poll finishes. The ARM64 tests use Python with `unicorn==2.1.4` and exercise the packaged sampler and both vendor cleanup methods against simulated procfs samples.

```sh
clang -std=c11 -O2 -Wall -Wextra -Werror -pthread -fsanitize=address,undefined patches/client-sdk-cpu-counters/test_sampler.c -o /tmp/wave-cpu-sampler-test
/tmp/wave-cpu-sampler-test
clang -std=c11 -O1 -g -Wall -Wextra -Werror -pthread -fsanitize=thread patches/client-sdk-cpu-counters/test_sampler.c -o /tmp/wave-cpu-sampler-tsan
/tmp/wave-cpu-sampler-tsan
python3 patches/client-sdk-cpu-counters/test_runtime.py
```
