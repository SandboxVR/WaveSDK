"""Replace the CPU sampler in the exact Wave patch6 ARM64 runtime."""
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


def section_bytes(image, header):
    start, size = header[4:6]
    return image[start:start + size]


def compile_sampler(ndk, work):
    toolchain = elf.ndk_bin(ndk)
    work.mkdir(parents=True, exist_ok=True)
    obj, script, linked = (work / n for n in ("sampler.o", "sampler.ld", "sampler.elf"))
    script.write_text("\n".join(f"{name} = {addr:#x};" for name, addr in IMPORTS.items()) + f"""
SECTIONS {{
  . = {ENTRY:#x};
  .text : {{ KEEP(*(.text.entry)) *(.text .text.*) }}
  .rodata : {{ *(.rodata .rodata.*) }}
  .eh_frame : {{ KEEP(*(.eh_frame)) }}
  /DISCARD/ : {{ *(.comment .note.*) }}
}}
""")
    subprocess.run([elf.executable(toolchain, "clang"), "--target=aarch64-linux-android29", "-std=c11",
                    "-Oz", "-mno-outline-atomics", "-ffreestanding", "-fPIC", "-fstack-protector-strong", "-fno-omit-frame-pointer",
                    "-fasynchronous-unwind-tables", "-gline-tables-only", "-gdwarf-4",
                    "-fdebug-compilation-dir=WaveSDK/patches/client-sdk-cpu-counters",
                    f"-fdebug-prefix-map={toolchain.parent}=android-ndk",
                    "-Wall", "-Wextra", "-Werror", "-c", "sampler.c", "-o", obj], cwd=HERE, check=True)
    subprocess.run([elf.executable(toolchain, "ld.lld"), "--no-undefined", "--build-id=none",
                    "-e", "wave_cpu_usage", "-T", script, obj, "-o", linked], check=True)
    image = linked.read_bytes()
    sections = elf.elf_sections(image)
    alloc = {name for name, hdr in sections.items() if hdr[2] & 2 and hdr[5]}
    if alloc != {".text", ".rodata", ".eh_frame"} or elf.elf_symbols(image)["wave_cpu_usage"] != ENTRY:
        raise ValueError(f"Unexpected sampler layout: {alloc}")
    return image, sections


def install_sampler(out, image, sections):
    # Only these bytes are part of the sampler. The next method and the vendor
    # caller retain their addresses. Clear obsolete instructions and landing pads.
    out[ENTRY:NEXT_FUNCTION] = bytes(NEXT_FUNCTION - ENTRY)
    for name in (".text", ".rodata"):
        hdr = sections[name]
        addr, size = hdr[3], hdr[5]
        if not ENTRY <= addr < addr + size <= NEXT_FUNCTION:
            raise ValueError(f"{name} does not fit in the vendor sampler")
        out[addr:addr + size] = section_bytes(image, hdr)

    # Reuse the vendor's index entry for this PC, but replace its C++ cleanup
    # information with the compiler's C unwind rules and the new method extent.
    frames = section_bytes(image, sections[".eh_frame"])
    cie_size = 4 + struct.unpack_from("<I", frames)[0]
    original_cie_size = 4 + struct.unpack_from("<I", out, BASE_CIE)[0]
    # lld aligns the CIE with trailing DW_CFA_nop (zero) opcodes.
    if frames[4:cie_size].rstrip(b"\0") != out[BASE_CIE + 4:BASE_CIE + original_cie_size].rstrip(b"\0"):
        raise ValueError("Sampler unwind encoding differs from the existing C CIE")
    size, cie_offset, start_delta, extent = struct.unpack_from("<IIiI", frames, cie_size)
    if (cie_offset != cie_size + 4 or sections[".eh_frame"][3] + cie_size + 8 + start_delta != ENTRY or
            extent != sections[".text"][5] or any(frames[cie_size + 4 + size:])):
        raise ValueError("Expected one unwind record covering the sampler")
    old_size = struct.unpack_from("<I", out, BASE_FDE)[0]
    if size > old_size:
        raise ValueError("New unwind record does not fit the vendor FDE")
    record = bytearray(frames[cie_size:cie_size + 4 + size]).ljust(old_size + 4, b"\0")
    struct.pack_into("<IIi", record, 0, old_size, BASE_FDE + 4 - BASE_CIE, ENTRY - BASE_FDE - 8)
    out[BASE_FDE:BASE_FDE + 4 + old_size] = record


def install_manager_cleanup(out):
    # x19 holds the aligned, process-lifetime VRPerformanceManager in both
    # vendor methods. Route only its first history slot through the sampler.
    # Each block replaces the original conditional delete and trailing clear.
    nop = 0xD503201F
    struct.pack_into("<I", out, 0x6C4EAC, nop)  # remove reset's earlier plain load
    for address, operation, words in ((0x6C4F34, 1, 3), (0x6C76F0, 2, 4)):
        add_request = 0x91000260 | (operation << 10)  # add x0, x19, #operation
        call = 0x94000000 | ((ENTRY - (address + 4)) // 4 & 0x03FFFFFF)
        struct.pack_into(f"<{words}I", out, address, add_request, call, *([nop] * (words - 2)))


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
