// Host tests use a temporary stream for /proc/stat. The shipping parser,
// ownership, state transitions, and arithmetic all run without substitution.
#include <assert.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FILE *input;
static FILE *fixture_open(const char *path, const char *mode) {
    assert(strcmp(path, "/proc/stat") == 0 && strcmp(mode, "re") == 0);
    FILE *next = input;
    input = NULL;
    return next;
}

#define fopen fixture_open
#include "sampler.c"
#undef fopen

static const char tag;
const void *const wave_nothrow_tag = &tag;
static int fail_allocation;
void *wave_new_nothrow(size_t size, const void *value) {
    assert(value == &tag);
    return fail_allocation ? NULL : malloc(size);
}
void wave_delete(void *allocation) { free(allocation); }

struct Manager {
    uintptr_t first;
    struct CpuHistory *history;
    uintptr_t tail;
};

static int poll_text(struct Manager *manager, const char *text) {
    if (text) {
        input = tmpfile();
        assert(input);
        fputs(text, input);
        rewind(input);
    }
    int result = wave_cpu_usage(manager);
    if (input) {
        fclose(input);  // Allocation failure or a concurrent poll skipped I/O.
        input = NULL;
    }
    return result;
}

static void test_parser_and_recovery(void) {
    struct Manager manager = {0};
    const char *one = "cpu   11 0 0 15 0 0 0 0 0 0\n";
    const char *two = "cpu\t12 0 0 18 0 0 0 0 0 0\nintr 456\n";
    const char *three = "cpu 20 0 0 22 0 0 0\n";
    assert(poll_text(&manager, one) == -1);
    assert(poll_text(&manager, two) == 25);
    assert(poll_text(&manager, two) == -1);
    assert(poll_text(&manager, three) == 67);
    assert(poll_text(&manager, one) == -1);  // Reset takes one new baseline.
    assert(poll_text(&manager, two) == 25);

    const char *invalid[] = {
        NULL,
        "cpu 1 2 3 -4 5 6 7\n",
        "cpu 1 2 3 18446744073709551616 5 6 7\n",
        "cpu 1 2 3 4e2 5 6 7\n",
        "cpu 1 2 3 4 5 6\n",
        "cpu 1 2 3 4 5 6 7",
        "cpu0 1 2 3 4 5 6 7\n",
        "cpu 1 2 3 4 5 6 7\ncpu 1 2 3 4 5 6 7\n",
        "cpu 1 2 3 4 5 6 7\ncpuZ 1 2 3 4 5 6 7\n",
    };
    for (size_t i = 0; i < sizeof(invalid) / sizeof(*invalid); ++i) {
        assert(poll_text(&manager, invalid[i]) == -1);
        assert(poll_text(&manager, one) == -1);
        assert(poll_text(&manager, two) == 25);
    }
    wave_delete(manager.history);
}

static void test_width_and_wrap(void) {
    struct Manager manager = {0};
    assert(poll_text(&manager, "cpu 41 0 0 2147483647 0 0 0\n") == -1);
    assert(poll_text(&manager, "cpu 45 0 0 2147483651 0 0 0\n") == 50);
    assert(poll_text(&manager, "cpu 46 0 0 18446744073709551614 0 0 0\n") == 0);
    assert(poll_text(&manager, "cpu 47 0 0 18446744073709551615 0 0 0\n") == 50);
    assert(poll_text(&manager, "cpu 48 0 0 0 0 0 0\n") == -1);
    assert(poll_text(&manager, "cpu 51 0 0 1 0 0 0\n") == 75);
    // The sum of deltas exceeds UINT64_MAX, and multiplying it by 100
    // would exceed that limit too. Five busy fields and one idle field grow.
    const char *max64 = "18446744073709551615";
    char huge[256];
    snprintf(huge, sizeof(huge), "cpu %s %s %s %s %s %s 0\n",
             max64, max64, max64, max64, max64, max64);
    assert(poll_text(&manager, huge) == 83);
    wave_delete(manager.history);
}

static void test_clusters_and_topology(void) {
    struct Manager manager = {0};
    assert(poll_text(&manager,
        "cpu 0 0 0 0 0 0 0\ncpu0 0 0 0 0 0 0 0\ncpu1 0 0 0 0 0 0 0\n"
        "cpu2 0 0 0 0 0 0 0\ncpu3 0 0 0 0 0 0 0\ncpu4 0 0 0 0 0 0 0\n"
        "cpu5 0 0 0 0 0 0 0\ncpu6 0 0 0 0 0 0 0\ncpu7 0 0 0 0 0 0 0\n") == -1);
    // Row order changes while IDs and cluster membership stay stable.
    assert(poll_text(&manager,
        "cpu 40 0 0 40 0 0 0\ncpu4 10 0 0 0 0 0 0\ncpu1 1 0 0 9 0 0 0\n"
        "cpu2 2 0 0 8 0 0 0\ncpu3 3 0 0 7 0 0 0\ncpu0 0 0 0 10 0 0 0\n"
        "cpu5 9 0 0 1 0 0 0\ncpu6 8 0 0 2 0 0 0\ncpu7 7 0 0 3 0 0 0\n") == 85);
    assert(poll_text(&manager, "cpu 42 0 0 46 0 0 0\ncpu1 3 0 0 15 0 0 0\n") == -1);
    assert(poll_text(&manager, "cpu 44 0 0 52 0 0 0\ncpu1 5 0 0 21 0 0 0\n") == 25);
    wave_delete(manager.history);
}

static void test_manager_lifecycle(void) {
    struct Manager a = {.first = 123, .tail = 456}, b = {0};
    const char *one = "cpu 12 0 0 123 0 0 0\n";
    const char *two = "cpu 13 0 0 126 0 0 0\n";
    fail_allocation = 1;
    assert(poll_text(&a, one) == -1 && !a.history);
    fail_allocation = 0;
    assert(poll_text(&a, one) == -1);
    assert(poll_text(&b, two) == -1);
    assert(a.history != b.history);
    a.history->sampling = 1;
    assert(poll_text(&a, two) == -1);
    a.history->sampling = 0;
    assert(poll_text(&a, two) == 25);
    assert(a.first == 123 && a.tail == 456);
    wave_delete(a.history);
    a.history = NULL;
    assert(poll_text(&a, two) == -1);
    wave_delete(a.history);
    wave_delete(b.history);
}

int main(void) {
    test_parser_and_recovery();
    test_width_and_wrap();
    test_clusters_and_topology();
    test_manager_lifecycle();
    puts("PASS: Wave CPU snapshots, interval arithmetic, topology and ownership");
    return 0;
}
