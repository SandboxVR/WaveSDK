// Host tests use a temporary stream for /proc/stat. The shipping parser,
// ownership, state transitions, and arithmetic all run without substitution.
#include <assert.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

struct Manager;

struct PendingPoll {
    pthread_t thread;
    struct Manager *manager;
    const char *text;
    int entered, released, result;
};

static pthread_mutex_t read_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t read_changed = PTHREAD_COND_INITIALIZER;
static _Thread_local struct PendingPoll *pending;
static _Thread_local FILE *input;
static _Thread_local unsigned open_calls;

static FILE *fixture_open(const char *path, const char *mode) {
    assert(strcmp(path, "/proc/stat") == 0 && strcmp(mode, "re") == 0);
    ++open_calls;
    if (pending) {
        assert(pthread_mutex_lock(&read_mutex) == 0);
        pending->entered = 1;
        assert(pthread_cond_broadcast(&read_changed) == 0);
        while (!pending->released) {
            assert(pthread_cond_wait(&read_changed, &read_mutex) == 0);
        }
        assert(pthread_mutex_unlock(&read_mutex) == 0);
    }
    FILE *next = input;
    input = NULL;
    return next;
}

#define fopen fixture_open
#include "sampler.c"
#undef fopen

struct Manager {
    uintptr_t first, neighbor;
    AtomicCpuState state;
    uintptr_t tail;
};
_Static_assert(offsetof(struct Manager, state) == 16, "match the Wave history slots");

// Invoke the same tagged calls made by the two native manager cleanup paths.
static void wave_cpu_reset(void *manager) {
    wave_cpu_usage((void *)((uintptr_t)manager | RESET_REQUEST));
}

static void wave_cpu_destroy(void *manager) {
    wave_cpu_usage((void *)((uintptr_t)manager | DESTROY_REQUEST));
}

static const char tag;
const void *const wave_nothrow_tag = &tag;
static int fail_allocation;
static atomic_uint allocations, releases;
void *wave_new_nothrow(size_t size, const void *value) {
    assert(value == &tag);
    if (fail_allocation) return NULL;
    void *allocation = malloc(size);
    assert(allocation);
    ++allocations;
    return allocation;
}
void wave_delete(void *allocation) {
    if (allocation) ++releases;
    free(allocation);
}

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
    assert(poll_text(&manager, two) == 25);
    assert(poll_text(&manager, three) == 67);
    assert(poll_text(&manager, one) == 67);  // Carry the last reading while resetting the counters.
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
    wave_cpu_destroy(&manager);
}

static void test_width_and_wrap(void) {
    struct Manager manager = {0};
    assert(poll_text(&manager, "cpu 41 0 0 2147483647 0 0 0\n") == -1);
    assert(poll_text(&manager, "cpu 45 0 0 2147483651 0 0 0\n") == 50);
    assert(poll_text(&manager, "cpu 46 0 0 18446744073709551614 0 0 0\n") == 0);
    assert(poll_text(&manager, "cpu 47 0 0 18446744073709551615 0 0 0\n") == 50);
    assert(poll_text(&manager, "cpu 48 0 0 0 0 0 0\n") == 50);
    assert(poll_text(&manager, "cpu 51 0 0 1 0 0 0\n") == 75);
    // The sum of deltas exceeds UINT64_MAX, and multiplying it by 100
    // would exceed that limit too. Five busy fields and one idle field grow.
    const char *max64 = "18446744073709551615";
    char huge[256];
    snprintf(huge, sizeof(huge), "cpu %s %s %s %s %s %s 0\n",
             max64, max64, max64, max64, max64, max64);
    assert(poll_text(&manager, huge) == 83);
    wave_cpu_destroy(&manager);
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
    assert(poll_text(&manager, "cpu 42 0 0 46 0 0 0\ncpu1 3 0 0 15 0 0 0\n") == 85);
    assert(poll_text(&manager, "cpu 44 0 0 52 0 0 0\ncpu1 5 0 0 21 0 0 0\n") == 25);
    wave_cpu_destroy(&manager);
}

static void test_manager_lifecycle(void) {
    struct Manager a = {.first = 123, .tail = 456}, b = {0};
    const char *one = "cpu 12 0 0 123 0 0 0\n";
    const char *two = "cpu 13 0 0 126 0 0 0\n";
    fail_allocation = 1;
    assert(poll_text(&a, one) == -1);
    fail_allocation = 0;
    assert(poll_text(&a, one) == -1);
    assert(poll_text(&b, two) == -1);
    assert(poll_text(&a, two) == 25);
    wave_cpu_reset(&a);
    assert(poll_text(&a, two) == 25);
    assert(poll_text(&b, "cpu 15 0 0 128 0 0 0\n") == 50);
    wave_cpu_destroy(&a);
    wave_cpu_destroy(&b);
    assert(a.first == 123 && a.tail == 456);
    assert(allocations == releases);
}

static void *run_poll(void *arg) {
    pending = arg;
    pending->result = poll_text(pending->manager, pending->text);
    return NULL;
}

static void park_at_read(struct PendingPoll *poll) {
    assert(pthread_mutex_lock(&read_mutex) == 0);
    assert(pthread_create(&poll->thread, NULL, run_poll, poll) == 0);
    while (!poll->entered) {
        assert(pthread_cond_wait(&read_changed, &read_mutex) == 0);
    }
    assert(pthread_mutex_unlock(&read_mutex) == 0);
}

static int finish_read(struct PendingPoll *poll) {
    assert(pthread_mutex_lock(&read_mutex) == 0);
    poll->released = 1;
    assert(pthread_cond_broadcast(&read_changed) == 0);
    assert(pthread_mutex_unlock(&read_mutex) == 0);
    assert(pthread_join(poll->thread, NULL) == 0);
    return poll->result;
}

static void assert_poll_without_io(struct Manager *manager, int expected) {
    unsigned before = open_calls;
    assert(poll_text(manager, "cpu 20 0 0 20 0 0 0\n") == expected);
    assert(open_calls == before);
}

static void test_destroy_during_read(void) {
    struct Manager manager = {0};
    assert(poll_text(&manager, "cpu 10 0 0 10 0 0 0\n") == -1);
    assert(poll_text(&manager, "cpu 11 0 0 13 0 0 0\n") == 25);
    struct PendingPoll old = {.manager = &manager, .text = "cpu 20 0 0 14 0 0 0\n"};
    park_at_read(&old);
    unsigned before = releases;
    assert_poll_without_io(&manager, 25);
    wave_cpu_destroy(&manager);
    assert(releases == before);
    assert_poll_without_io(&manager, -1);
    assert(finish_read(&old) == -1);
    assert(releases == before + 1);
    assert_poll_without_io(&manager, -1);
    wave_cpu_destroy(&manager);
    assert(allocations == releases);
}

static void test_new_poll_before_old_finishes(int destroy_first) {
    struct Manager manager = {0};
    assert(poll_text(&manager, "cpu 10 0 0 10 0 0 0\n") == -1);
    assert(poll_text(&manager, "cpu 11 0 0 13 0 0 0\n") == 25);
    struct PendingPoll old = {.manager = &manager, .text = "cpu 20 0 0 14 0 0 0\n"};
    struct PendingPoll fresh = {.manager = &manager, .text = "cpu 80 0 0 10 0 0 0\n"};
    park_at_read(&old);
    unsigned before = releases;
    if (destroy_first) {
        wave_cpu_destroy(&manager);
        assert_poll_without_io(&manager, -1);
    }
    wave_cpu_reset(&manager);
    assert(releases == before);
    park_at_read(&fresh);

    int carried = destroy_first ? -1 : 25;
    // An obsolete completion must neither publish the old baseline nor release
    // the new poll's claim on the same manager address.
    assert(finish_read(&old) == carried);
    assert(releases == before + 1);
    assert_poll_without_io(&manager, carried);
    assert(finish_read(&fresh) == carried);
    assert(poll_text(&manager, "cpu 83 0 0 11 0 0 0\n") == 75);
    wave_cpu_destroy(&manager);
    assert(allocations == releases);
}

int main(void) {
    test_parser_and_recovery();
    test_width_and_wrap();
    test_clusters_and_topology();
    test_manager_lifecycle();
    alarm(30);  // Bound a teardown regression that waits for a parked read.
    test_destroy_during_read();
    test_new_poll_before_old_finishes(0);
    test_new_poll_before_old_finishes(1);
    alarm(0);
    puts("PASS: Wave CPU snapshots, interval arithmetic, topology and concurrent teardown");
    return 0;
}
