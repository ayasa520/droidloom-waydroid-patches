"""Check the Waydroid vendor libraries, device initializer and init service."""

from pathlib import Path
import re
import stat
import subprocess
import sys


root = Path(sys.argv[1])
initializer = "bin/droidloom-init"
service = "etc/init/droidloom.rc"
expected = {
    initializer,
    service,
    "lib/libgbm_mesa_wrapper.so",
    "lib64/libgbm_mesa_wrapper.so",
    "lib64/libminigbm_gralloc_gbm_mesa.so",
    "lib64/hw/hwcomposer.waydroid.so",
    "lib64/hw/vulkan.droidloom.so",
    "lib64/egl/libEGL_angle.so",
    "lib64/egl/libGLESv1_CM_angle.so",
    "lib64/egl/libGLESv2_angle.so",
}
actual = {file.relative_to(root).as_posix() for file in root.rglob("*") if file.is_file() or file.is_symlink()}
if actual != expected:
    raise SystemExit(f"Unexpected overlay files: {sorted(actual ^ expected)}")
for relative in sorted(expected):
    file = root / relative
    if file.is_symlink():
        raise SystemExit(f"Unexpected symlink: {relative}")
    if relative in (initializer, service):
        mode = 0o755 if relative == initializer else 0o644
        if stat.S_IMODE(file.stat().st_mode) != mode:
            raise SystemExit(f"Expected mode {mode:o} for {relative}")
    if relative == service:
        if f"service droidloom-init /vendor/{initializer}" not in file.read_text().splitlines():
            raise SystemExit(f"Missing droidloom-init service in {relative}")
        print(relative)
        continue
    with file.open("rb") as contents:
        header = contents.read(20)
    elf_class, machine = (1, 3) if relative.startswith("lib/") else (2, 62)
    if header[:6] != b"\x7fELF" + bytes([elf_class, 1]) or int.from_bytes(header[18:20], "little") != machine:
        raise SystemExit(f"ELF architecture mismatch: {relative}")
    if relative == initializer:
        program = subprocess.check_output(["readelf", "-lW", file], text=True)
        if "/system/bin/linker64" not in program:
            raise SystemExit(f"Expected an Android 64-bit executable: {relative}")
        print(relative)
        continue
    metadata = subprocess.check_output(["readelf", "-dW", file], text=True)
    if re.findall(r"\(SONAME\).*?\[(.+?)\]", metadata) != [file.name]:
        raise SystemExit(f"Unexpected SONAME: {relative}")
    print(relative)
