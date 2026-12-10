"""Build both CPU readers into their original entries in the Wave ARM64 runtime."""
import hashlib
import importlib.util
from pathlib import Path
import struct
import subprocess

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("wave_elf", HERE.parent / "compositor-vrs/patch_runtime.py")
elf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(elf)

BASE_SHA256 = "a94a0fc111d3d94c9c4f4b1be13c36076d987399304862af30f02515b2951ef2"
ENTRY = 0x6C6070
NEXT_FUNCTION = 0x6C6A40
METRIC_ENTRY = 0x5FA100
METRIC_END = 0x5FAB1C
# Existing, dynamically relocated libc and C++ ABI imports in this exact image.
IMPORTS = {
    "memcpy": 0x9CDA30, "memset": 0x9CE200, "fopen": 0x9CF2B0, "fclose": 0x9CF2C0,
    "fgets": 0x9CF940, "ferror": 0x9E9B20, "wave_new_nothrow": 0x9E6300,
    "wave_nothrow_tag": 0xA24998, "wave_delete": 0x9CD5A0, "__stack_chk_fail": 0x9CD5B0,
}
PHDR = struct.Struct("<IIQQQQQQ")
SHDR = struct.Struct("<IIQQQQIIQQ")
BASE_CIE = 0x3D0F40
BASE_FDE = 0x47D0BC
METRIC_FDE = 0x46AB58


def section_bytes(image, header):
    start, size = header[4:6]
    return image[start:start + size]


def compile_sampler(ndk, work):
    toolchain = elf.ndk_bin(ndk)
    work.mkdir(parents=True, exist_ok=True)
    script, linked = work / "sampler.ld", work / "sampler.elf"
    script.write_text("\n".join(f"{name} = {addr:#x};" for name, addr in IMPORTS.items()) + f"""
SECTIONS {{
  . = {METRIC_ENTRY:#x};
  .text.vrmetric : {{ KEEP(*(.text.vrmetric)) }}
  . = {ENTRY:#x};
  .text : {{ KEEP(*(.text.entry)) *(.text .text.*) }}
  .rodata : {{ *(.rodata .rodata.*) }}
  .eh_frame : {{ KEEP(*(.eh_frame)) }}
  /DISCARD/ : {{ *(.comment .note.*) }}
}}
""")
    objects = []
    for source in ("sampler.c", "vrmetric.c"):
        obj = work / Path(source).with_suffix(".o")
        subprocess.run([elf.executable(toolchain, "clang"), "--target=aarch64-linux-android29", "-std=c11",
                        "-Oz", "-mno-outline-atomics", "-ffreestanding", "-fPIC", "-fstack-protector-strong", "-fno-omit-frame-pointer",
                        "-fasynchronous-unwind-tables", "-gline-tables-only", "-gdwarf-4",
                        "-fdebug-compilation-dir=WaveSDK/patches/client-sdk-cpu-counters",
                        f"-fdebug-prefix-map={toolchain.parent}=android-ndk",
                        "-Wall", "-Wextra", "-Werror", "-c", source, "-o", obj], cwd=HERE, check=True)
        objects.append(obj)
    subprocess.run([elf.executable(toolchain, "ld.lld"), "--no-undefined", "--build-id=none",
                    "-e", "wave_cpu_usage", "-T", script, *objects, "-o", linked], check=True)
    image = linked.read_bytes()
    sections = elf.elf_sections(image)
    alloc = {name for name, hdr in sections.items() if hdr[2] & 2 and hdr[5]}
    symbols = elf.elf_symbols(image)
    if (alloc != {".text.vrmetric", ".text", ".rodata", ".eh_frame"} or
            symbols["wave_cpu_usage"] != ENTRY or symbols["wave_metric_cpu_usage"] != METRIC_ENTRY):
        raise ValueError(f"Unexpected sampler layout: {alloc}")
    return image, sections


def install_sampler(out, image, sections):
    # Both callers keep their original entry address. Remove obsolete C++ landing
    # pads together with each old body. The compiler shares read-only literals.
    out[METRIC_ENTRY:METRIC_END] = bytes(METRIC_END - METRIC_ENTRY)
    out[ENTRY:NEXT_FUNCTION] = bytes(NEXT_FUNCTION - ENTRY)
    for name, start, end in ((".text.vrmetric", METRIC_ENTRY, METRIC_END),
                             (".text", ENTRY, NEXT_FUNCTION), (".rodata", ENTRY, NEXT_FUNCTION)):
        hdr = sections[name]
        addr, size = hdr[3], hdr[5]
        if not start <= addr < addr + size <= end:
            raise ValueError(f"{name} does not fit in the vendor sampler")
        out[addr:addr + size] = section_bytes(image, hdr)

    # Keep the vendor's indexed FDE locations. Each replacement gets its own C
    # unwind rules and extent, with no reference to obsolete C++ cleanups.
    frames = section_bytes(image, sections[".eh_frame"])
    cie_size = 4 + struct.unpack_from("<I", frames)[0]
    original_cie_size = 4 + struct.unpack_from("<I", out, BASE_CIE)[0]
    # lld aligns the CIE with trailing DW_CFA_nop (zero) opcodes.
    if frames[4:cie_size].rstrip(b"\0") != out[BASE_CIE + 4:BASE_CIE + original_cie_size].rstrip(b"\0"):
        raise ValueError("Sampler unwind encoding differs from the existing C CIE")
    records = {ENTRY: (BASE_FDE, sections[".text"][5]),
               METRIC_ENTRY: (METRIC_FDE, sections[".text.vrmetric"][5])}
    pos = cie_size
    while any(frames[pos:]):
        size, cie_offset, start_delta, extent = struct.unpack_from("<IIiI", frames, pos)
        entry = sections[".eh_frame"][3] + pos + 8 + start_delta
        if cie_offset != pos + 4 or entry not in records:
            raise ValueError("Unexpected sampler unwind record")
        dest, expected_extent = records.pop(entry)
        old_size, _, old_delta = struct.unpack_from("<IIi", out, dest)
        if dest + 8 + old_delta != entry or extent != expected_extent or size > old_size:
            raise ValueError(f"Unwind record does not match the method at {entry:#x}")
        record = bytearray(frames[pos:pos + 4 + size]).ljust(old_size + 4, b"\0")
        struct.pack_into("<IIi", record, 0, old_size, dest + 4 - BASE_CIE, entry - dest - 8)
        out[dest:dest + 4 + old_size] = record
        pos += 4 + size
    if records:
        raise ValueError("Missing sampler unwind record")


def install_manager_cleanup(out):
    # The native singleton at 0xA3E680 is aligned for a 16-byte atomic. Route
    # cleanup of its second and third history slots (+16 and +24) through the
    # same entry as the sampler. The vendor handles each neighboring slot.
    nop = 0xD503201F
    for address, operation in ((0x6C4F40, 1), (0x6C7700, 2)):
        add_request = 0x91000260 | (operation << 10)  # add x0, x19, #operation
        call = 0x94000000 | ((ENTRY - (address + 4)) // 4 & 0x03FFFFFF)
        struct.pack_into("<8I", out, address, add_request, call, *([nop] * 6))


def install_build_id(out):
    # patch6 used the old PT_NOTE slot for its VRS mapping. Move the original
    # Android/GNU notes together into that mapping's tail. The freed space at
    # 0x238 fits a tenth program header, leaving all code/data VAs in place.
    phoff, shoff = struct.unpack_from("<QQ", out, 32)
    phsize, phnum = struct.unpack_from("<HH", out, 54)
    if phnum != 9 or phsize != PHDR.size or phoff + phnum * phsize != 0x238:
        raise ValueError("Unexpected patch6 program headers")
    rx_at = phoff + 8 * phsize
    rx = list(PHDR.unpack_from(out, rx_at))
    if rx[:4] != [1, 5, 0xA3B000, 0xA51000] or rx[2] + rx[5] != len(out):
        raise ValueError("Unexpected VRS segment")
    note_at = len(out)
    note_va = rx[3] + rx[5]
    notes = bytes(out[0x238:0x2F4])
    out.extend(notes)
    out[0x238:0x2F4] = bytes(len(notes))
    PHDR.pack_into(out, 0x238, 4, 4, note_at, note_va, note_va, len(notes), len(notes), 4)
    rx[5] += len(notes)
    rx[6] += len(notes)
    PHDR.pack_into(out, rx_at, *rx)
    struct.pack_into("<H", out, 56, phnum + 1)
    struct.pack_into("<QQ", out, phoff + 32, (phnum + 1) * phsize, (phnum + 1) * phsize)
    for index, offset in ((1, 0), (2, 0x98)):
        struct.pack_into("<QQ", out, shoff + index * SHDR.size + 16, note_va + offset, note_at + offset)
    # Stamp the final file with its ID field zeroed. The patched executable gets
    # its own symbol identity, independent of the original vendor's build ID.
    descriptor = note_at + 0x98 + 16
    out[descriptor:descriptor + 20] = bytes(20)
    return descriptor


def append_sampler_debug(out, image, sections):
    # Preserve the loaded image. In particular the existing VRS code has no ELF
    # section entry. Rewriting this DSO with a generic strip/objcopy can lose it.
    shoff = struct.unpack_from("<Q", out, 40)[0]
    count, name_index = struct.unpack_from("<HH", out, 60)
    rows = [list(SHDR.unpack_from(out, shoff + i * SHDR.size)) for i in range(count)]
    names = bytearray(section_bytes(out, rows[name_index]))
    for name, hdr in sections.items():
        if not name.startswith(".debug_"):
            continue
        data = section_bytes(image, hdr)
        alignment = max(hdr[8], 1)
        out.extend(bytes(-len(out) % alignment))
        rows.append((len(names), 1, 0, 0, len(out), len(data), 0, 0, alignment, 0))
        names.extend(name.encode("ascii") + b"\0")
        out.extend(data)
    rows[name_index][4:6] = (len(out), len(names))
    out.extend(names)
    out.extend(bytes(-len(out) % 8))
    struct.pack_into("<Q", out, 40, len(out))
    struct.pack_into("<H", out, 60, len(rows))
    for row in rows:
        out.extend(SHDR.pack(*row))


def patch_runtime(original: bytes, ndk: Path, work: Path) -> bytes:
    if hashlib.sha256(original).hexdigest() != BASE_SHA256:
        raise ValueError("Expected the patch6 ARM64 Wave runtime")
    image, sections = compile_sampler(ndk, work)
    out = bytearray(original)
    install_sampler(out, image, sections)
    install_manager_cleanup(out)
    descriptor = install_build_id(out)
    append_sampler_debug(out, image, sections)
    out[descriptor:descriptor + 20] = hashlib.sha1(out).digest()
    return bytes(out)
