# Droidloom GPU forwarding for Waydroid

This project builds an installable Waydroid driver package from upstream Droidloom, Waydroid minigbm and Waydroid hwcomposer. Each upstream source tree has its own ordered series under `patches/`.

## Install

The archive targets Waydroid Android 13 x86_64 with the x86 ABI enabled, vendor build `eng.aleast.20261022.130727`, and a Wayland desktop driven by an NVIDIA GPU. The installer supplies the 32-bit and 64-bit GBM wrappers, 64-bit ANGLE, `hwcomposer.waydroid.so` and the Droidloom Vulkan HAL. It checks the vendor build before installing.

```sh
tar -xzf waydroid-nvidia-android13-x86_64.tar.gz
cd waydroid-nvidia-android13-x86_64
bash install.sh
```

Choose **Install** from a terminal in the Wayland session. Keep the terminal open while using Waydroid. **Start** starts another session. **Uninstall** restores the saved configuration and overlay entries.

## Build

From the project root, run `./build.sh`. It fetches the selected upstream commits, applies the patch series, builds the driver and writes `dist/waydroid-nvidia-android13-x86_64.tar.gz`. It records the resolved commits in `source/upstream-commits.txt` inside the archive.

| Variable | Upstream | Default commit |
| --- | --- | --- |
| `DROIDLOOM_COMMIT` | `denialwm/droidloom` | `708779dbbbc729502261c829978820ca839e6c52` |
| `MINIGBM_COMMIT` | `waydroid/android_external_minigbm` | `e5a7769a4892cd1b6c61c56a8bedfc9b93584704` |
| `HWCOMPOSER_COMMIT` | `waydroid/android_hardware_waydroid` | `a575cfcc12ab79a122844218f2c6df5bd208cca0` |

Use full commit IDs when overriding defaults. An override must still accept the patch series and be compatible with the target vendor image.

Set these build inputs before running the command:

| Variable | Build input |
| --- | --- |
| `ANDROID_NDK_ROOT` | Android NDK with x86 and x86_64 API 33 compilers. |
| `ANDROID_HEADERS` | Matching Android 13 platform source and generated HIDL headers. The directory contains `system/`, `frameworks/`, `hardware/`, `external/libcxx/include` and `generated-headers/`. |
| `WAYDROID_IMAGE_ROOT` | Extracted libraries from the target image. Include `vendor/build.prop`, `vendor/{lib,lib64}`, `system/{lib,lib64}` and `apex/com.android.vndk.current/{lib,lib64}`. |
| `HWC_BUILD_INPUTS` | The x86_64 Android Wayland build inputs described below. |
| `ANGLE_LIB_DIR` | Directory containing the three original `*_angle.so` files extracted from `system/lib64` in the Android SDK 37.0 x86_64 Default system image (ANGLE revision `8d8796935e4faeaf19e67ac0a5949e71a5252e7f`). |
| `GBM_HEADER` | Mesa GBM header, defaulting to `/usr/include/gbm.h`. |

`HWC_BUILD_INPUTS` contains Wayland sources under `wayland/src`, generated core headers and `libwayland-client.a` under `wayland-build/src`, Wayland protocol C files and headers under `protocol/`, the Waydroid HIDL headers under `generated/`, libxkbcommon headers under `libxkbcommon/include`, and Android x86_64 static libraries at `xkb-build/libxkbcommon.a` and `prefix/lib/libffi.a`. Use the protocols referenced by the pinned hwcomposer tree.

The build also needs Git, GNU tar, Python 3, readelf, glslangValidator, Rust 1.93.0, and Rust 1.99.0 with the `x86_64-linux-android` target.
