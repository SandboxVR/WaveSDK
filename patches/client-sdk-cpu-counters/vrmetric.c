// CPU reader for HTC's independent VRMetric collector.
#include "cpu_snapshot.h"

struct MetricHistory {
    struct CpuSnapshot snapshot;
    int percent;
};

// The collector's single worker owns slot zero. Its existing shutdown joins
// the worker, deletes this allocation and clears the slot before a restart.
#if defined(__ANDROID__)
__attribute__((section(".text.vrmetric"), visibility("hidden")))
#endif
int wave_metric_cpu_usage(struct MetricHistory **slot) {
    struct CpuSnapshot current = {0};
    if (!read_cpu_snapshot(&current)) return -1;

    struct MetricHistory *history = *slot;
    if (!history) {
        history = wave_new_nothrow(sizeof(*history), wave_nothrow_tag);
        if (!history) return -1;
        history->snapshot = current;
        history->percent = 0;  // VRMetric's first valid poll establishes the baseline.
        *slot = history;
        return 0;
    }

    int measured = cpu_usage(&history->snapshot, &current);
    if (measured >= 0) history->percent = measured;
    if (measured != NEEDS_MORE_TICKS) history->snapshot = current;
    return history->percent;
}
