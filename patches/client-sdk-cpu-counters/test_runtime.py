"""Run the packaged ARM64 CPU sampler using Unicorn 2.1.4 and in-memory procfs samples."""
import argparse
import io
from pathlib import Path
import struct
import unittest
import zipfile

from unicorn import Uc, UC_ARCH_ARM64, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MODE_ARM
from unicorn import arm64_const as reg


ENTRY = 0x6C6070
NEXT_FUNCTION = 0x6C6A40
MANAGER_RESET = 0x6C4E78
MANAGER_DESTROY = 0x6C7690
NOTHROW_GOT = 0xA24998
STACK = 0x10000000
OWNER = 0x20000000
TLS = 0x21000000
HEAP = 0x30000000
STOP = 0x40000000
FILE = 0x50000000
PAGE = 0x1000
U64_MAX = (1 << 64) - 1
X = [getattr(reg, f'UC_ARM64_REG_X{i}') for i in range(31)]
D = [getattr(reg, f'UC_ARM64_REG_D{i}') for i in range(32)]
AAR = (Path(__file__).resolve().parents[2] /
       'repo/com/htc/vr/wvr_client/6.2.0/wvr_client-6.2.0.aar')


def packaged_runtime(aar):
    with zipfile.ZipFile(aar) as archive:
        module = archive.read('assets/wavevr/client-module.apk')
    with zipfile.ZipFile(io.BytesIO(module)) as archive:
        return archive.read('lib/arm64-v8a/libwvr_runtime.so')


def cpu_row(name, user, idle, system=0):
    return f'{name}  {user} 0 {system} {idle} 0 0 0 0 0 0\n'


class WaveRuntime:
    """Map the shipped ELF and run its sampler with the regular AArch64 calling convention."""

    def __init__(self, image):
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.uc.mem_map(TLS, PAGE)
        self.uc.mem_write(TLS + 40, struct.pack("<Q", 0x19BEFB2FBC453A00))
        self.uc.reg_write(reg.UC_ARM64_REG_TPIDR_EL0, TLS)
        header = struct.unpack_from('<16sHHIQQQIHHHHHH', image)
        segments = [struct.unpack_from('<IIQQQQQQ', image, header[5] + i * header[9])
                    for i in range(header[10])]
        loads = [s for s in segments if s[0] == 1]
        limit = max(s[3] + s[6] for s in loads)
        self.uc.mem_map(0, (limit + PAGE - 1) & -PAGE)
        for _, _, offset, address, _, size, _, _ in loads:
            self.uc.mem_write(address, image[offset:offset + size])
        self.uc.mem_map(STACK, PAGE * 16)
        self.uc.mem_map(OWNER, PAGE)
        self.uc.mem_map(HEAP, PAGE * 16)
        self.uc.mem_map(STOP, PAGE)
        self.uc.mem_write(NOTHROW_GOT, struct.pack('<Q', HEAP))
        self.heap_next = HEAP + 16
        self.file_open = False
        self.read_error = False
        self.alloc_fail = False
        self.allocated = []
        self.freed = []
        self.interleave = None
        self.interleaved_result = None
        self.paused = False
        self.data = None
        self.cursor = 0
        for address, method in {
                0x9cf2b0: self.fopen, 0x9cf940: self.fgets, 0x9cf2c0: self.fclose,
                0x9e9b20: self.ferror, 0x9e6300: self.alloc, 0x9cda30: self.memcpy,
                0x9ce200: self.memset, 0x9cd5a0: self.delete,
                0x9cd5c0: lambda *_: 0}.items():  # __android_log_print in manager lifecycle
            self.uc.hook_add(UC_HOOK_CODE, self._external, method, begin=address, end=address)

    def _external(self, uc, address, size, method):
        assert uc.reg_read(reg.UC_ARM64_REG_SP) % 16 == 0
        if self.interleave and address == self.interleave[0]:
            self.paused = True
            uc.emu_stop()
            return
        args = [uc.reg_read(x) for x in X[:3]]
        result = method(*args)
        # External calls may clobber caller-saved registers, even in test doubles.
        for x in X[1:18]:
            uc.reg_write(x, 0xbad0bad0)
        uc.reg_write(X[0], result)
        uc.reg_write(reg.UC_ARM64_REG_PC, uc.reg_read(X[30]))

    def fopen(self, path, mode, _):
        assert bytes(self.uc.mem_read(path, 11)) == b'/proc/stat\0'
        assert bytes(self.uc.mem_read(mode, 3)).split(b'\0')[0] in (b'r', b're')
        assert not self.file_open
        self.file_open = self.data is not None
        self.cursor = 0
        return FILE if self.file_open else 0

    def fgets(self, dst, count, handle):
        assert self.file_open and handle == FILE and 1 < count <= 65536
        if self.cursor == len(self.data):
            return 0
        stop = min(self.cursor + count - 1, len(self.data))
        newline = self.data.find(b'\n', self.cursor, stop)
        if newline != -1:
            stop = newline + 1
        self.uc.mem_write(dst, self.data[self.cursor:stop] + b'\0')
        self.cursor = stop
        return dst

    def fclose(self, handle, _a, _b):
        assert self.file_open and handle == FILE
        self.file_open = False
        return 0

    def ferror(self, handle, _a, _b):
        assert self.file_open and handle == FILE
        return int(self.read_error)

    def alloc(self, size, tag, _):
        assert tag == HEAP and 0 < size <= 16384
        if self.alloc_fail:
            return 0
        p = self.heap_next
        self.heap_next += (size + 15) & -16
        self.allocated.append(p)
        self.uc.mem_write(p, b'\xa5' * size)
        return p

    def delete(self, ptr, _a, _b):
        assert ptr in self.allocated and ptr not in self.freed
        self.freed.append(ptr)
        return 0

    def memcpy(self, dst, src, count):
        if count:
            self.uc.mem_write(dst, bytes(self.uc.mem_read(src, count)))
        return dst

    def memset(self, dst, value, count):
        if count:
            self.uc.mem_write(dst, bytes([value & 255]) * count)
        return dst

    def call(self, entry, owner, second_thread):
        # The original callers pass only the Wave object. Seed callee-saved
        # registers, Android's reserved x18 and the stack pointer.
        keep = {x: 0xa1230000 + i for i, x in enumerate(X[18:30])}
        keep.update({d: 0xabcd0000 + i for i, d in enumerate(D[8:16])})
        keep[reg.UC_ARM64_REG_SP] = STACK + PAGE * (8 if second_thread else 16)
        for register, value in keep.items():
            self.uc.reg_write(register, value)
        self.uc.reg_write(X[0], owner)
        self.uc.reg_write(X[30], STOP)
        self.uc.emu_start(entry, STOP, count=500_000)
        if self.paused:
            # Share the mapped manager, retaining the interrupted thread's registers.
            address, action = self.interleave
            self.paused = False
            self.interleave = None
            saved = self.uc.context_save()
            self.interleaved_result = action()
            self.uc.context_restore(saved)
            self.uc.emu_start(address, STOP, count=500_000)
        assert self.uc.reg_read(reg.UC_ARM64_REG_PC) == STOP, 'Wave method failed to return to caller'
        for register, value in keep.items():
            assert self.uc.reg_read(register) == value, f'ABI clobber at register {register}'
        return struct.unpack('<i', struct.pack('<I', self.uc.reg_read(X[0]) & 0xffffffff))[0]

    def sample(self, text, owner=OWNER, second_thread=False):
        # A nested poll opens a separate fixture stream while the first poll is suspended.
        outer_stream = self.data, self.cursor, self.file_open
        self.data = None if text is None else text.encode('ascii')
        self.cursor, self.file_open = 0, False
        try:
            result = self.call(ENTRY, owner, second_thread)
            assert not self.file_open, 'Sampler leaked the file handle'
            return result
        finally:
            self.data, self.cursor, self.file_open = outer_stream

    def lifecycle(self, entry, owner=OWNER):
        # Run the full vendor init/reset or destroy method on the lifecycle stack.
        # No worker is installed in the fixture. Even an unused plain load of the
        # state in the vendor cleanup block would race a sampler's atomic update.
        accesses = []
        def record_access(uc, access, address, size, value, data):
            accesses.append(uc.reg_read(reg.UC_ARM64_REG_PC))
        hook = self.uc.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, record_access,
                                begin=owner + 16, end=owner + 31)
        try:
            self.call(entry, owner, second_thread=True)
        finally:
            self.uc.hook_del(hook)
        assert accesses and all(ENTRY <= pc < NEXT_FUNCTION for pc in accesses), accesses


class CounterTests(unittest.TestCase):
    def setUp(self):
        self.machine = WaveRuntime(RUNTIME)
        self.sample = self.machine.sample

    def test_signed32_and_64_boundaries(self):
        for owner, idle in [(OWNER, 2**31 - 3), (OWNER + 512, 2**63 - 3)]:
            self.assertEqual(self.sample(cpu_row('cpu', idle, idle), owner), -1)
            self.assertEqual(self.sample(cpu_row('cpu', idle + 5, idle + 15), owner), 25)

    def test_wrap_requires_new_baseline(self):
        self.assertEqual(self.sample(cpu_row('cpu', U64_MAX - 10, U64_MAX - 2)), -1)
        self.assertEqual(self.sample(cpu_row('cpu', U64_MAX - 8, U64_MAX)), 50)
        self.assertEqual(self.sample(cpu_row('cpu', 3, 5)), 50)
        self.assertEqual(self.sample(cpu_row('cpu', 10, 8)), 70)
        self.assertEqual(self.sample(cpu_row('cpu', 10, 8)), 70)

    def test_sum_and_product_exceed_uint64(self):
        self.assertEqual(self.sample(cpu_row('cpu', 0, 0)), -1)
        self.assertEqual(self.sample(cpu_row('cpu', U64_MAX, U64_MAX)), 50)

    def test_damaged_samples_clear_history(self):
        for invalid in (None, cpu_row('cpu', 4, U64_MAX + 1), cpu_row('cpu', 4, '-1'),
                        cpu_row('cpu', '8x', 5)):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.sample(cpu_row('cpu', 0, 0)), -1)
                self.assertEqual(self.sample(cpu_row('cpu', 4, 4)), 50)
                self.assertEqual(self.sample(invalid), -1)
                self.assertEqual(self.sample(cpu_row('cpu', 8, 8)), -1)

    def test_aggregate_and_two_four_core_groups(self):
        first = cpu_row('cpu', 0, 0) + ''.join(cpu_row(f'cpu{i}', 0, 0) for i in range(8))
        second = cpu_row('cpu', 500, 300) + ''.join(
            cpu_row(f'cpu{i}', 50, 50) if i < 4 else cpu_row(f'cpu{i}', 75, 25)
            for i in range(8))
        self.assertEqual(self.sample(first + 'intr 0\n'), -1)
        self.assertEqual(self.sample(second + 'intr 0\n'), 75)

    def test_zero_tick_core_carries_last_reading_until_all_cores_advance(self):
        def rows(user, idle):
            return cpu_row('cpu', user * 8, sum(idle)) + ''.join(
                cpu_row(f'cpu{i}', user, ticks) for i, ticks in enumerate(idle))

        self.assertEqual(self.sample(rows(0, [0] * 8)), -1)
        self.assertEqual(self.sample(rows(3, [1] * 8)), 75)
        # The aggregate shows 0% busy, but cpu7 has no elapsed ticks yet.
        self.assertEqual(self.sample(rows(3, [2] * 7 + [1])), 75)
        # Only cpu7 advances on this poll. Use the full elapsed interval.
        self.assertEqual(self.sample(rows(3, [2] * 8)), 0)
        self.machine.lifecycle(MANAGER_RESET)
        self.assertEqual(self.sample(rows(0, [0] * 8)), 0)
        self.machine.lifecycle(MANAGER_DESTROY)
        self.machine.lifecycle(MANAGER_RESET)
        self.assertEqual(self.sample(rows(0, [0] * 8)), -1)

    def test_cpu_hotplug_rebaselines_and_read_error_discards_partial_sample(self):
        aggregate = cpu_row('cpu', 10, 8)
        self.assertEqual(self.sample(aggregate), -1)
        self.assertEqual(self.sample(aggregate + cpu_row('cpu0', 10, 8)), -1)
        next_rows = cpu_row('cpu', 16, 12) + cpu_row('cpu0', 16, 12)
        self.assertEqual(self.sample(next_rows), 60)
        self.machine.read_error = True
        self.assertEqual(self.sample(next_rows), -1)
        self.machine.read_error = False
        self.assertEqual(self.sample(next_rows), -1)

    def test_two_cold_callers_and_contention_during_sampling(self):
        self.machine.interleave = (0x9e6300, lambda: self.sample(cpu_row('cpu', 0, 0), second_thread=True))
        self.assertEqual(self.sample(cpu_row('cpu', 3, 2)), -1)
        self.assertEqual(self.machine.interleaved_result, -1)
        self.assertEqual(len(self.machine.allocated), 1)
        self.machine.interleave = (0x9cf2b0, lambda: self.sample(cpu_row('cpu', 80, 80), second_thread=True))
        self.assertEqual(self.sample(cpu_row('cpu', 4, 5)), 25)
        self.assertEqual(self.machine.interleaved_result, -1)
        self.assertEqual(self.sample(cpu_row('cpu', 6, 7)), 50)

    def test_manager_lifecycle_retires_history_and_preserves_other_slot_cleanup(self):
        for operation in (MANAGER_RESET, MANAGER_DESTROY):
            with self.subTest(operation=hex(operation)):
                self.machine.lifecycle(MANAGER_DESTROY)
                self.machine.lifecycle(MANAGER_RESET)
                self.assertEqual(self.sample(cpu_row('cpu', 0, 0)), -1)
                self.assertEqual(self.sample(cpu_row('cpu', 3, 1)), 75)
                for offset in (8, 32):  # Vendor allocations on each side of the atomic pair.
                    other = self.machine.alloc(64, HEAP, 0)
                    self.machine.uc.mem_write(OWNER + offset, struct.pack('<Q', other))
                self.machine.lifecycle(operation)
                self.assertCountEqual(self.machine.freed, self.machine.allocated)
                for offset in (8, 32):
                    self.assertEqual(bytes(self.machine.uc.mem_read(OWNER + offset, 8)), bytes(8))

    def test_teardown_during_poll_discards_stale_result(self):
        # Validate the lifecycle wiring before overlapping the simulated threads.
        self.machine.lifecycle(MANAGER_DESTROY)
        self.machine.lifecycle(MANAGER_RESET)
        for operation in (MANAGER_RESET, MANAGER_DESTROY):
            with self.subTest(operation=hex(operation)):
                self.assertEqual(self.sample(cpu_row('cpu', 0, 0)), -1)
                self.assertEqual(self.sample(cpu_row('cpu', 9, 3)), 75)
                held = self.machine.allocated[-1]

                carried = 75 if operation == MANAGER_RESET else -1

                def retire_and_restart():
                    self.machine.lifecycle(operation)
                    self.assertNotIn(held, self.machine.freed)
                    if operation == MANAGER_DESTROY:
                        count = len(self.machine.allocated)
                        self.assertEqual(self.sample(cpu_row('cpu', 20, 20), second_thread=True), -1)
                        self.assertEqual(len(self.machine.allocated), count)
                        self.machine.lifecycle(MANAGER_RESET)
                    self.assertEqual(self.sample(cpu_row('cpu', 100, 100), second_thread=True), carried)

                # The old poll already has a baseline and new counters, but has
                # not returned from its procfs read when the next session starts.
                self.machine.interleave = (0x9cf2c0, retire_and_restart)
                self.assertEqual(self.sample(cpu_row('cpu', 19, 3)), carried)
                self.assertIn(held, self.machine.freed)
                self.assertEqual(self.sample(cpu_row('cpu', 101, 103)), 25)
                self.machine.lifecycle(MANAGER_DESTROY)
                self.assertCountEqual(self.machine.freed, self.machine.allocated)
                self.machine.lifecycle(MANAGER_RESET)

    def test_allocation_failure_and_independent_owners(self):
        self.machine.alloc_fail = True
        self.assertEqual(self.sample(cpu_row('cpu', 8, 8)), -1)
        self.machine.alloc_fail = False
        self.assertEqual(self.sample(cpu_row('cpu', 8, 8)), -1)
        self.assertEqual(self.sample(cpu_row('cpu', 100, 10), OWNER + 512), -1)
        self.assertEqual(self.sample(cpu_row('cpu', 8, 9)), 0)
        self.assertEqual(self.sample(cpu_row('cpu', 103, 10), OWNER + 512), 100)
        for owner, expected in ((OWNER, 0), (OWNER + 512, 100)):
            self.machine.lifecycle(MANAGER_RESET, owner)
            self.machine.lifecycle(MANAGER_RESET, owner)
            self.assertEqual(self.sample(cpu_row('cpu', 1, 1), owner), expected)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--aar', type=Path, default=AAR)
    source.add_argument('--runtime', type=Path, help='Test an extracted runtime before packaging.')
    options = parser.parse_args()
    RUNTIME = options.runtime.read_bytes() if options.runtime else packaged_runtime(options.aar)
    unittest.main(argv=['test_runtime'], verbosity=2)
