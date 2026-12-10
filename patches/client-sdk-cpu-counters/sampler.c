// Adaptive-quality and compositor CPU sampler with manager-owned history.
#include "cpu_snapshot.h"
#include <stdatomic.h>

// Aligned manager pointers are the unchanged vendor sampling ABI. The two
// internal cleanup calls tag their manager argument to use the same entry.
enum { RESET_REQUEST = 1, DESTROY_REQUEST = 2, REQUEST_MASK = 3 };
enum { POLLING_BIT = 1, CLOSED_SLOT = 2 };
_Static_assert(_Alignof(struct CpuSnapshot) > REQUEST_MASK, "aligned snapshot required");

// Two adjacent CPU history slots in this ARM64 manager form one atomic value.
// Zero-initialization means no allocation and no previously measured result.
struct CpuState {
    uintptr_t history_or_token;
    uintptr_t percent_plus_one;
};
typedef _Atomic(struct CpuState) AtomicCpuState;
_Static_assert(sizeof(AtomicCpuState) == 16 && _Alignof(AtomicCpuState) == 16,
               "the Wave manager has a 16-byte aligned pair of history slots");
_Static_assert(__atomic_always_lock_free(16, 0), "inline atomic publication required");

INLINE int reported_usage(struct CpuState state) {
    return (int)state.percent_plus_one - 1;
}

extern void wave_delete(void *allocation) __attribute__((visibility("hidden")));

#if defined(__ANDROID__)
__attribute__((section(".text.entry"), visibility("hidden")))
#endif
int wave_cpu_usage(void *request) {
    uintptr_t address = (uintptr_t)request;
    unsigned operation = address & REQUEST_MASK;
    // The process-lifetime singleton is 16-byte aligned. Its second and
    // third history slots are retired together by both manager cleanup paths.
    AtomicCpuState *slot = (AtomicCpuState *)((address & ~(uintptr_t)REQUEST_MASK) + 16);
    struct CpuState previous = atomic_load_explicit(slot, memory_order_acquire);
    if (operation) {
        struct CpuState next;
        do {
            next = (struct CpuState){.percent_plus_one = previous.percent_plus_one};
            if (operation == DESTROY_REQUEST) next = (struct CpuState){.history_or_token = CLOSED_SLOT};
        } while (!atomic_compare_exchange_strong(slot, &previous, next));
        if (previous.history_or_token && !(previous.history_or_token & REQUEST_MASK))
            wave_delete((void *)previous.history_or_token);
        return reported_usage(next);
    }

    if (previous.history_or_token & REQUEST_MASK) return reported_usage(previous);

    // Only this poll can access its allocation. Keep the last published value
    // visible to overlapping polls and to reset throughout the procfs read.
    struct CpuSnapshot current;
    struct CpuState claim = {
        .history_or_token = (uintptr_t)&current | POLLING_BIT,
        .percent_plus_one = previous.percent_plus_one,
    };
    if (!atomic_compare_exchange_strong(slot, &previous, claim)) return reported_usage(previous);

    struct CpuSnapshot *history = (struct CpuSnapshot *)previous.history_or_token;
    if (!history) {
        history = wave_new_nothrow(sizeof(*history), wave_nothrow_tag);
        if (history) history->present = 0;
    }

    struct CpuState next = {.history_or_token = (uintptr_t)history};
    current = (struct CpuSnapshot){0};
    if (history && read_cpu_snapshot(&current)) {
        int measured = cpu_usage(history, &current);
        next.percent_plus_one = measured >= 0 ? (unsigned)measured + 1 : claim.percent_plus_one;
        if (measured != NEEDS_MORE_TICKS) *history = current;
    } else if (history) {
        history->present = 0;
    }
    if (!atomic_compare_exchange_strong(slot, &claim, next)) {
        // A lifecycle call retired this poll. Discard its private measurement
        // and return only the value currently published by the manager.
        if (history) wave_delete(history);
        return reported_usage(claim);
    }
    return reported_usage(next);
}
