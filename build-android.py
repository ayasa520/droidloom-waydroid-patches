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


def build_gralloc(gbm_headers):
    # Android 13 x86_64 runs the allocator in a 64-bit service. The mapper
    # and native handle ABI are unchanged, including for 32-bit applications.
    for name in ("xf86drm.h", "xf86drmMode.h"):
        shutil.copyfile(Path(os.getenv("LIBDRM_INCLUDE", "/usr/include")) / name, gbm_headers / name)
    includes = """
        system/logging/liblog/include_vndk system/core/libcutils/include system/core/libsync/include
        system/core/libsystem/include hardware/libhardware/include frameworks/native/libs/nativewindow/include
        frameworks/native/libs/nativebase/include frameworks/native/libs/arect/include
        frameworks/native/libs/nativewindow/include/vndk
    """
    flags = [
        "-O2", "-fPIC", "-fno-strict-aliasing", "-fno-common", "-DNDEBUG", "-D_GNU_SOURCE",
        "-D_FILE_OFFSET_BITS=64", "-DANDROID_API_LEVEL=33", "-DDRV_EXTERNAL", "-DANDROID",
        "-D__ANDROID_VNDK__", "-Wno-deprecated-declarations",
        *[f"-I{headers / path}" for path in includes.split()],
        f"-I{minigbm}", f"-I{gbm_headers}", "-I" + os.getenv("LIBDRM_UAPI", "/usr/include/libdrm"),
    ]
    # Android.bp (minigbm_core_files, minigbm_gralloc_common_files)
    # and gbm_mesa_driver/Android.bp (libminigbm_gralloc_gbm_mesa).
    files = """
        drv.c drv_helpers.c drv_array_helpers.c dumb_driver.c amdgpu.c i915.c mediatek.c
        msm.c rockchip.c vc4.c virtgpu.c virtgpu_cross_domain.c virtgpu_virgl.c
        cros_gralloc/cros_gralloc_buffer.cc cros_gralloc/cros_gralloc_driver.cc
        cros_gralloc/cros_gralloc_helpers.cc gbm_mesa_driver/gbm_mesa_driver.cpp
        gbm_mesa_driver/gbm_mesa_internals.cpp
    """

    def compile_object(name):
        source = minigbm / name
        output = objects / f"gralloc-{source.stem}.o"
        cxx = source.suffix != ".c"
        language_flags = ["-std=gnu++17", *cpp_flags()] if cxx else []
        run(compiler("x86_64", cxx), *flags, *language_flags, "-c", source, "-o", output)
        return output

    with ThreadPoolExecutor(max_workers=int(os.getenv("CARGO_BUILD_JOBS", "2"))) as pool:
        built = list(pool.map(compile_object, files.split()))
    target = vendor / "lib64/libminigbm_gralloc_gbm_mesa.so"
    libdirs = image_library_dirs("lib64")
    run(
        compiler("x86_64", True), "-shared", "-nostdlib++",
        f"-Wl,-z,defs,-z,relro,-z,now,-z,max-page-size=16384,--build-id=sha1,-soname,{target.name}",
        "-o", target, *built, *[f"-L{path}" for path in libdirs],
        "-lcutils", "-ldrm", "-lnativewindow", "-lsync", "-llog", "-lc++", "-lm", "-ldl",
    )
    run(toolchain / "bin/llvm-strip", "--strip-unneeded", target)

    def exports(library):
        symbols = subprocess.check_output(["readelf", "-W", "--dyn-syms", library], text=True)
        return {s[7] for line in symbols.splitlines()
                if len(s := line.split()) >= 8 and s[4] == "GLOBAL" and s[6] != "UND"}

    missing = exports(libdirs[0] / target.name) - exports(target)
    if missing:
        raise SystemExit(f"{target.name} is missing vendor exports: {sorted(missing)}")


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
build_gralloc(gbm_headers)
build_hwcomposer()
