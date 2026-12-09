# Wave CPU utilization sampler

The adaptive-quality worker and performance reporter read cumulative CPU counters from `/proc/stat`. Patch6 converted each decimal field with `std::stoi`, which throws once a counter exceeds `INT_MAX`. Patch7 reads the first seven CPU accounting fields as unsigned 64-bit values and checks the range during parsing.

The sampler subtracts consecutive readings of each field before summing the elapsed ticks. The percentage calculation uses floating point after subtraction, so the sum and the multiplication by 100 can exceed the integer range. A decreasing counter, a change in CPU topology or a sample with no elapsed ticks establishes a new baseline and returns Wave's existing unavailable result (`-1`). A failed or malformed read invalidates the baseline. No sample is emitted until there are two comparable readings. This also covers a wrap at `UINT64_MAX`.

With all eight cores present, the result is the higher of the two four-core group averages. With fewer cores, it uses the aggregate row. Each Wave manager owns its snapshot. Overlapping polls skip a sample, and the original manager cleanup releases the snapshot.

## Build and verification

From the SDK repository root, run `python3 patches/client-sdk-cpu-counters/build.py --ndk <path-to-ndk-25.1.8937393>`. The script rebuilds from the patch6 commit and checks the Maven artifacts byte for byte. Add `--apply` to generate those artifacts in a clean patch6 checkout.

The updated runtime has a new GNU Build ID visible through `PT_NOTE`. The compiler provides source-line and unwind information for `wave_cpu_usage`. Both copies of the compositor's Java runtime fingerprint are updated from the packaged ELF.

Run the host tests with a C11 compiler. The ARM64 tests use Python with `unicorn==2.1.4` and execute the code from the Maven AAR against simulated procfs samples.

```sh
clang -std=c11 -O2 -Wall -Wextra -Werror -fsanitize=address,undefined patches/client-sdk-cpu-counters/test_sampler.c -o /tmp/wave-cpu-sampler-test
/tmp/wave-cpu-sampler-test
python3 patches/client-sdk-cpu-counters/test_runtime.py
```
