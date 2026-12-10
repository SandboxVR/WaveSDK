// Shared /proc/stat input and interval calculation for Wave's two CPU readers.
#ifndef WAVE_CPU_SNAPSHOT_H
#define WAVE_CPU_SNAPSHOT_H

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

// The collector and manager each release their snapshots with the vendor's operator delete.
extern void *wave_new_nothrow(size_t bytes, const void *tag) __attribute__((visibility("hidden")));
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

enum { NEEDS_BASELINE = -1, NEEDS_MORE_TICKS = -2 };

INLINE int cpu_usage(const struct CpuSnapshot *previous, const struct CpuSnapshot *current) {
    if (previous->present != current->present || !(current->present & 1u)) return NEEDS_BASELINE;

    double groups[2] = {0, 0};
    double aggregate = 0;
    int missing_ticks = 0;
    for (unsigned row = 0; row < CPU_ROWS; ++row) {
        if (!(current->present & (1u << row))) continue;
        double busy = 0, idle = 0;
        for (unsigned field = 0; field < CPU_FIELDS; ++field) {
            uint64_t old = previous->ticks[row][field];
            uint64_t now = current->ticks[row][field];
            if (now < old) return NEEDS_BASELINE;
            // Subtract before converting. A one-tick change near UINT64_MAX
            // stays exact, and sums or the percentage cannot overflow uint64_t.
            double delta = (double)(now - old);
            if (field == 3) idle = delta;
            else busy += delta;
        }
        if (row && current->present != ALL_ROWS) continue;
        if (busy + idle == 0) {
            missing_ticks = 1;
            continue;  // Still check every later counter for a decrease.
        }
        double percent = busy * 100.0 / (busy + idle);
        if (!row) aggregate = percent;
        else groups[(row - 1) / 4] += percent;
    }
    if (missing_ticks) return NEEDS_MORE_TICKS;
    if (current->present == ALL_ROWS) {
        aggregate = (groups[0] > groups[1] ? groups[0] : groups[1]) / 4.0;
    }
    return (int)(aggregate + 0.5);
}

#endif
