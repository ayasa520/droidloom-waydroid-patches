"""Build the patched Waydroid libraries against the target Android image."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


work, vendor = map(Path, sys.argv[1:])
headers = Path(os.environ["ANDROID_HEADERS"])
image = Path(os.environ["WAYDROID_IMAGE_ROOT"])
inputs = Path(os.environ["HWC_BUILD_INPUTS"])
toolchain = Path(os.environ["ANDROID_NDK_ROOT"]) / "toolchains/llvm/prebuilt/linux-x86_64"
drm = toolchain / "sysroot/usr/include/drm"
minigbm = work / "minigbm"
objects = work / "objects"
objects.mkdir()


def run(*args):
    subprocess.run(args, check=True)


def compiler(abi, cxx=False):
    return toolchain / "bin" / f"{abi}-linux-android33-clang{'++' if cxx else ''}"


def image_library_dirs(lib):
    return [image / "vendor" / lib, image / "apex/com.android.vndk.current" / lib, image / "system" / lib]


def cpp_flags():
    return [
        "-nostdinc++", "-isystem", str(headers / "external/libcxx/include"),
        "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
        "-fno-exceptions", "-fno-rtti", "-fno-sized-deallocation",
    ]


def build_device_init():
    source = work / "droidloom/android/gpu/waydroid-init"
    binary = vendor / "bin/droidloom-init"
    service = vendor / "etc/init/droidloom.rc"
    binary.parent.mkdir(parents=True, exist_ok=True)
    service.parent.mkdir(parents=True, exist_ok=True)
    run(
        compiler("x86_64"), "-O2", "-Werror", "-Wall", "-Wextra",
        "-fstack-protector-strong", "-D_FORTIFY_SOURCE=2", "-Wl,-z,max-page-size=16384",
        "-s", source / "droidloom-init.c", "-o", binary,
    )
    binary.chmod(0o755)
    shutil.copyfile(source / "droidloom.rc", service)
    service.chmod(0o644)


def build_minigbm(abi, lib, gbm_headers):
    sources = minigbm / "gbm_mesa_driver"
    backend = objects / f"{abi}-nvidia.o"
    wrapper = objects / f"{abi}-mesa.o"
    target = vendor / lib / "libgbm_mesa_wrapper.so"
    target.parent.mkdir(parents=True, exist_ok=True)
    run(
        compiler(abi), "-std=c11", "-O2", "-fPIC", "-fvisibility=hidden",
        "-Wall", "-Wextra", "-Werror", "-D_FILE_OFFSET_BITS=64", "-I", drm,
        "-c", sources / "gbm_nvidia.c", "-o", backend,
    )
    run(
        compiler(abi, cxx=True), "-std=gnu++20", "-O2", "-fPIC", "-fvisibility=hidden",
        "-Wno-c99-designator", "-D__ANDROID_VNDK__", *cpp_flags(),
        "-I", headers / "system/core/libcutils/include",
        "-I", headers / "system/logging/liblog/include_vndk",
        "-I", drm, "-I", gbm_headers, "-c", sources / "gbm_mesa_wrapper.cpp", "-o", wrapper,
    )
    libdirs = [f"-L{path}" for path in image_library_dirs(lib)]
    run(
        compiler(abi, cxx=True), "-shared", "-nostdlib++",
        "-Wl,-soname,libgbm_mesa_wrapper.so,-z,defs,-z,now,-z,max-page-size=16384",
        wrapper, backend, *libdirs, "-lgbm_mesa", "-lcutils", "-lc++", "-llog", "-ldl", "-o", target,
    )


def build_hwcomposer():
    src = work / "hwcomposer/hwcomposer"
    includes = [
        src, inputs / "generated", inputs / "protocol", inputs / "wayland/src",
        inputs / "wayland-build/src", inputs / "libxkbcommon/include", minigbm, drm,
    ]
    platform_includes = """
        system/logging/liblog/include_vndk system/core/libcutils/include system/core/libutils/include
        system/core/libsync/include system/core/libsystem/include system/core/libprocessgroup/include
        system/libbase/include system/libfmq/include system/libfmq/base system/libhidl/base/include
        system/libhidl/transport/include system/libhwbinder/include frameworks/native/libs/ui/include
        frameworks/native/libs/nativewindow/include frameworks/native/libs/nativebase/include
        frameworks/native/libs/arect/include frameworks/native/libs/math/include
        frameworks/native/libs/gralloc/types/include frameworks/native/libs/binder/include
        frameworks/native/libs/binder/ndk/include_cpp frameworks/native/libs/binder/ndk/include_ndk
        hardware/libhardware/include
    """
    includes.extend(headers / path for path in platform_includes.split())
    for generated in sorted((headers / "generated-headers").rglob("gen")):
        if "bionic" not in generated.relative_to(headers).parts:
            includes.append(generated)
            if (generated / "include").is_dir():
                includes.append(generated / "include")
    flags = [
        "-O2", "-fPIC", '-DLOG_TAG="hwcomposer"', "-D__ANDROID_VNDK__", "-D_GNU_SOURCE",
        *[f"-I{path}" for path in includes],
    ]
    source_names = [
        "extension", "gralloc_handler", "hwcomposer", "wayland-hwc", "WaydroidClipboard",
        "WaydroidWindow", "egl-tools", "modes/waydroid_mode", "modes/closed", "modes/full-ui",
        "modes/multi-window", "modes/single-window",
    ]
    sources = [src / f"{name}.cpp" for name in source_names]
    sources.extend(sorted((inputs / "protocol").glob("*.c")))

    def compile_object(source):
        output = objects / f"hwc-{source.stem}.o"
        cxx = source.suffix == ".cpp"
        language_flags = ["-std=gnu++17", *cpp_flags()] if cxx else []
        run(compiler("x86_64", cxx), *flags, *language_flags, "-c", source, "-o", output)
        return output

    with ThreadPoolExecutor(max_workers=int(os.getenv("CARGO_BUILD_JOBS", "2"))) as pool:
        built = list(pool.map(compile_object, sources))
    libdirs = image_library_dirs("lib64")
    reference = libdirs[0] / "hw/hwcomposer.waydroid.so"
    dynamic = subprocess.check_output(["readelf", "-dW", reference], text=True)
    needed = re.findall(r"\(NEEDED\).*?\[(.+?)\]", dynamic)
    libraries = [
        next(path / name for path in libdirs if (path / name).is_file())
        for name in needed if name not in ("libc.so", "libm.so", "libdl.so")
    ]
    output = vendor / "lib64/hw/hwcomposer.waydroid.so"
    run(
        compiler("x86_64", cxx=True), "-shared", "-nostdlib++",
        "-Wl,-soname,hwcomposer.waydroid.so,-z,defs,-z,now,-z,relro,-z,max-page-size=16384",
        *built, inputs / "wayland-build/src/libwayland-client.a", inputs / "prefix/lib/libffi.a",
        inputs / "xkb-build/libxkbcommon.a", *libraries, "-latomic", "-o", output,
    )
    run(toolchain / "bin/llvm-strip", "--strip-unneeded", output)


build_device_init()
gbm_headers = objects / "mesa"
gbm_headers.mkdir()
shutil.copyfile(os.getenv("GBM_HEADER", "/usr/include/gbm.h"), gbm_headers / "gbm.h")
for abi, lib in [("i686", "lib"), ("x86_64", "lib64")]:
    build_minigbm(abi, lib, gbm_headers)
build_hwcomposer()
