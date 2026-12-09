// WaveSDK ARM64 CPU sampler and manager history lifecycle.
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>

#define INLINE static inline __attribute__((always_inline))
#define CPU_FIELDS 7
#define CPU_ROWS 9
#define ALL_ROWS ((1u << CPU_ROWS) - 1u)

struct CpuSnapshot {
    uint64_t ticks[CPU_ROWS][CPU_FIELDS];
    unsigned present;
};

// Aligned manager pointers are the unchanged vendor sampling ABI. The two
// internal cleanup calls tag their manager argument to use the same entry.
enum { RESET_REQUEST = 1, DESTROY_REQUEST = 2, REQUEST_MASK = 3 };
enum { POLLING_BIT = 1, CLOSED_SLOT = 2 };
_Static_assert(_Alignof(struct CpuSnapshot) > REQUEST_MASK, "aligned snapshot required");

// Use the vendor's C++ allocator, matching unsized delete on manager reset.
extern void *wave_new_nothrow(size_t bytes, const void *tag) __attribute__((visibility("hidden")));
extern void wave_delete(void *allocation) __attribute__((visibility("hidden")));
extern const void *const wave_nothrow_tag __attribute__((visibility("hidden")));

INLINE int horizontal_space(char c) {
    return c == ' ' || c == '\t';
}

// cpu is row zero. cpu0..cpu7 are rows 1..8 and can disappear on hotplug.
// Return zero for malformed input. The reader stops when the CPU rows end.
INLINE int parse_cpu_row(const char *line, struct CpuSnapshot *sample) {
    const char *p = line + 3;
    unsigned row = 0;
    if (!horizontal_space(*p)) {
        if (*p < '0' || *p > '9') return 0;
        unsigned cpu = 0;
        do {
            if (cpu < CPU_ROWS) cpu = cpu * 10 + (unsigned)(*p - '0');
            ++p;
        } while (*p >= '0' && *p <= '9');
        if (!horizontal_space(*p)) return 0;
        if (cpu >= CPU_ROWS - 1) return 1;
        row = cpu + 1;
    }
    if (sample->present & (1u << row)) return 0;
    for (unsigned field = 0; field < CPU_FIELDS; ++field) {
        while (horizontal_space(*p)) ++p;
        if (*p < '0' || *p > '9') return 0;
        uint64_t value = 0;
        do {
            unsigned digit = (unsigned)(*p - '0');
            if (value > UINT64_MAX / 10 ||
                (value == UINT64_MAX / 10 && digit > UINT64_MAX % 10)) return 0;
            value = value * 10 + digit;
            ++p;
        } while (*p >= '0' && *p <= '9');
        if (!horizontal_space(*p) && *p != '\n') return 0;
        sample->ticks[row][field] = value;
    }
    // Kernel rows end with a newline. Reject a truncated row, including one
    // split across two fgets calls. Wave ignores steal, guest and guest_nice.
    while (*p && *p != '\n') ++p;
    if (*p != '\n') return 0;
    sample->present |= 1u << row;
    return 1;
}

INLINE int read_cpu_snapshot(struct CpuSnapshot *sample) {
    FILE *file = fopen("/proc/stat", "re");
    if (!file) return 0;
    char line[512];
    int valid = 1;
    while (sample->present != ALL_ROWS && fgets(line, sizeof(line), file)) {
        if (line[0] != 'c' || line[1] != 'p' || line[2] != 'u') break;
        if (!parse_cpu_row(line, sample)) {
            valid = 0;
            break;
        }
    }
    valid = valid && (sample->present & 1u) && !ferror(file);
    fclose(file);
    return valid;
}

INLINE int cpu_usage(const struct CpuSnapshot *previous, const struct CpuSnapshot *current) {
    if (previous->present != current->present || !(current->present & 1u)) return -1;

    double groups[2] = {0, 0};
    double aggregate = 0;
    for (unsigned row = 0; row < CPU_ROWS; ++row) {
        if (!(current->present & (1u << row))) continue;
        double busy = 0, idle = 0;
        for (unsigned field = 0; field < CPU_FIELDS; ++field) {
            uint64_t old = previous->ticks[row][field];
            uint64_t now = current->ticks[row][field];
            if (now < old) return -1;
            // Subtract before converting. A one-tick change near UINT64_MAX
            // stays exact, and sums or the percentage cannot overflow uint64_t.
            double delta = (double)(now - old);
            if (field == 3) idle = delta;
            else busy += delta;
        }
        if (row && current->present != ALL_ROWS) continue;
        if (busy + idle == 0) return -1;
        double percent = busy * 100.0 / (busy + idle);
        if (!row) aggregate = percent;
        else groups[(row - 1) / 4] += percent;
    }
    if (current->present == ALL_ROWS) {
        aggregate = (groups[0] > groups[1] ? groups[0] : groups[1]) / 4.0;
    }
    return (int)(aggregate + 0.5);
}

#if defined(__ANDROID__)
__attribute__((section(".text.entry"), visibility("hidden")))
#endif
int wave_cpu_usage(void *request) {
    uintptr_t address = (uintptr_t)request;
    unsigned operation = address & REQUEST_MASK;
    // The vendor performance manager is a function-local static. Its first
    // history slot outlives both the render call and the JNI lifecycle calls.
    uintptr_t *slot = (uintptr_t *)((address & ~(uintptr_t)REQUEST_MASK) + 8);
    if (operation) {
        uintptr_t replacement = operation == RESET_REQUEST ? 0 : CLOSED_SLOT;
        uintptr_t previous = __atomic_exchange_n(slot, replacement, __ATOMIC_ACQ_REL);
        if (previous && !(previous & REQUEST_MASK)) wave_delete((void *)previous);
        return -1;
    }

    uintptr_t previous = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    if (previous & REQUEST_MASK) return -1;

    // A poll owns the allocation exclusively from claim to publication. Its
    // live stack address distinguishes it from polls admitted after a reset.
    struct CpuSnapshot current;
    uintptr_t token = (uintptr_t)&current | POLLING_BIT;
    if (!__atomic_compare_exchange_n(slot, &previous, token, 0,
                                     __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return -1;

    struct CpuSnapshot *history = (struct CpuSnapshot *)previous;
    if (!history) {
        history = wave_new_nothrow(sizeof(*history), wave_nothrow_tag);
        if (history) history->present = 0;
    }
    int usage = -1;
    if (history) {
        current = (struct CpuSnapshot){0};
        if (read_cpu_snapshot(&current)) {
            usage = cpu_usage(history, &current);
            *history = current;
        } else {
            history->present = 0;
        }
    }
    if (!__atomic_compare_exchange_n(slot, &token, (uintptr_t)history, 0,
                                     __ATOMIC_RELEASE, __ATOMIC_RELAXED)) {
        // A lifecycle call retired this poll. Only its owner can free its
        // allocation, and it cannot overwrite a newer generation's baseline.
        if (history) wave_delete(history);
        return -1;
    }
    return usage;
}
