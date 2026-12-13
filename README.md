# Droidloom GPU forwarding for Waydroid

This project builds an installable Waydroid driver package from upstream Droidloom, Waydroid minigbm, Waydroid hwcomposer and AOSP ANGLE. Each upstream source tree has its own ordered series under `patches/`.

## Install

The archive targets Waydroid Android 13 x86_64 with the x86 ABI enabled, vendor build `eng.aleast.20261022.130727`, and a Wayland desktop with an NVIDIA GPU. Testing has focused on desktops driven directly by NVIDIA. On mixed-GPU systems, Android can reuse an existing Intel or AMD render node for synchronization while the host runs Vulkan on NVIDIA. Cross-GPU presentation is experimental. The installer supplies the 32-bit and 64-bit GBM wrappers, the 64-bit `libminigbm_gralloc_gbm_mesa.so` allocator library, 64-bit ANGLE, `hwcomposer.waydroid.so` and the Droidloom Vulkan HAL.

```sh
tar -xzf waydroid-nvidia-android13-x86_64.tar.gz
cd waydroid-nvidia-android13-x86_64
bash install.sh
```

Choose **Install and enable** from a terminal in your Wayland session. After GPU selection, the installer asks whether to run compatibility checks.

- Press **Enter** to check the Android version, ABIs, vendor build, 32-bit ANGLE libraries and DMA heap access. The installer uses the running Waydroid session or starts one in the background without opening the Android window.
- Enter **n** to skip the checks without starting Waydroid. You still need to confirm installation.
- If checks fail or Android cannot start, review the errors. Press **Enter** to cancel or enter **y** at **Force installation anyway?** to proceed. An incompatible driver can prevent Android from starting.

Save any work in Android before confirming. The installer backs up your files and stops any running session before writing the driver. Cancelling closes only a session the installer started. After successful checks, the installer saves the multi-window setting and switches to single-window mode. Skipping checks or forcing installation leaves that setting unchanged.

Wait for **Driver installed** in the terminal before launching Waydroid from your desktop. The installer requires a systemd user session and installs the GPU server and both user units under `/var/lib/waydroid/overlay/host/`. No Helper process is required.

The user socket listens at `%D/waydroid/data/waydroid_tmp/gpu.sock`. The first connection starts the GPU server. On a new Waydroid session the server reads the Wayland socket mounted in `config_session` to query the receiving compositor's DMA-BUF formats. If the socket cannot be queried, the server offers linear buffers.

**Status** shows the configured GPU and user units. An active socket with an inactive service is normal before Android connects. **Repair service** registers the existing units again. **Uninstall** removes them and restores the saved configuration and overlay entries. Manage each installation with the tool that installed it. Remove an existing Helper extension before using the standalone installer.

### Android device setup

The standalone installer enables Waydroid overlays and sets three Android properties.

```properties
ro.hardware.gralloc=minigbm_gbm_mesa
ro.hardware.egl=angle
ro.hardware.vulkan=droidloom
```

Waydroid manages its own device mounts and `gralloc.gbm.device`. Android needs
`/dev/dma_heap/system` in the container. If upgrading from a standalone
installation, uninstall it with its original installer first to restore the
previous device mappings.

At boot, `/vendor/etc/init/droidloom.rc` starts `/vendor/bin/droidloom-init`
once. It leaves existing DRM render nodes untouched. When no node is mapped,
it creates a device file only if sysfs exposes a single render node and its
device number, NVIDIA vendor ID and driver match. With multiple GPUs and no
existing mapping, the initializer refuses to choose a device.

**Device access.** The new render node is private to the container and has
mode `0666`. Android processes can access the host DRM driver directly.
The node has its own permissions and does not inherit the host node’s ACLs.
Enable this extension only if you accept this access.

### Native single-window rendering on mixed GPUs

When the compositor accepts linear ABGR8888 but advertises no NVIDIA modifier
for that format, the automatic single-window path lets SurfaceFlinger compose
the private layers on NVIDIA. The allocator keeps the display target and
cursor linear. The host copies the final image to the shared display buffer
and keeps the local image for the next partial redraw. Only a matching
release and acquire of a read-only display target can skip the return copy.
Imports by other producers keep their usual synchronization and copy path.

The hardware composer sets the transient Android property
`waydroid.private_gpu_layers`. Leave it unset in your configuration. Explicit
`persist.waydroid.use_subsurface` settings, multi-window mode and compositors
advertising NVIDIA modifiers keep their existing path. Install the matching
GPU server and Vulkan HAL together because the wire protocol has changed.
The extra allocator library is specific to the vendor build above.

### Waydroid Helper embedded window

Waydroid Helper builds that keep an empty skill indicator on screen can upload a full-size transparent Cairo layer every frame. The optional patch below hides the layer until a skill indicator is visible. The driver installer leaves Waydroid Helper unchanged.

To build Waydroid Helper with this fix, run the command from the extracted driver directory, then rebuild and install Waydroid Helper from its source tree. The patch targets the `perf/key-mapping` branch at `fad67c6adb04`.

```sh
git -C /path/to/waydroid-helper apply "$PWD/source/patches/waydroid-helper/0001-Hide-the-empty-circle-overlay.patch"
```

## Build

From the project root, run `./build.sh`. It fetches the selected upstream commits, applies the patch series, builds the driver and writes `dist/waydroid-nvidia-android13-x86_64.tar.gz`. It records the resolved commits in `source/upstream-commits.txt` inside the archive.

| Variable | Upstream | Default commit |
| --- | --- | --- |
| `DROIDLOOM_COMMIT` | `denialwm/droidloom` | `708779dbbbc729502261c829978820ca839e6c52` |
| `MINIGBM_COMMIT` | `waydroid/android_external_minigbm` | `e5a7769a4892cd1b6c61c56a8bedfc9b93584704` |
| `HWCOMPOSER_COMMIT` | `waydroid/android_hardware_waydroid` | `a575cfcc12ab79a122844218f2c6df5bd208cca0` |
| `ANGLE_COMMIT` | AOSP `platform/external/angle` | `353815e0d958c63adc3425df35baf61f097d2da2` |

Use full commit IDs when overriding defaults. An override must still accept the patch series and be compatible with the target vendor image.

The ANGLE pin matches the AOSP `android-13.0.0_r75` revision shipped by the target Waydroid vendor build. The build fetches it from the AOSP mirror, applies the upstream backports for Vulkan foreign-image ownership and Android hardware-buffer symbol lookup, and compiles the three x86_64 libraries from its `Android.bp` module definitions. [Foreign-image ownership](https://github.com/google/angle/commit/0f75fc3d91b5b79ec35b2bd406f16dcd4ed014c0) · [Hardware-buffer symbol lookup](https://github.com/google/angle/commit/38c0100863bd13f51d4ea8898696de191c2d5f3d)

Set these build inputs before running the command:

| Variable | Build input |
| --- | --- |
| `ANDROID_NDK_ROOT` | Android NDK with x86 and x86_64 API 33 compilers, an x86_64 API 28 compiler and `sources/android/cpufeatures`. |
| `ANDROID_HEADERS` | Matching Android 13 platform source and generated HIDL headers. The directory contains `system/`, `frameworks/`, `hardware/`, `external/libcxx/include` and `generated-headers/`. |
| `WAYDROID_IMAGE_ROOT` | Extracted libraries from the target image. Include `vendor/build.prop`, `vendor/{lib,lib64}`, `system/{lib,lib64}` and `apex/com.android.vndk.current/{lib,lib64}`. |
| `HWC_BUILD_INPUTS` | The x86_64 Android Wayland build inputs described below. |
| `GBM_HEADER` | Mesa GBM header, defaulting to `/usr/include/gbm.h`. |
| `LIBDRM_INCLUDE` | Directory containing `xf86drm.h` and `xf86drmMode.h`, defaulting to `/usr/include`. |
| `LIBDRM_UAPI` | Directory containing libdrm UAPI headers, defaulting to `/usr/include/libdrm`. |

`HWC_BUILD_INPUTS` contains Wayland sources under `wayland/src`, generated core headers and `libwayland-client.a` under `wayland-build/src`, Wayland protocol C files and headers under `protocol/`, the Waydroid HIDL headers under `generated/`, libxkbcommon headers under `libxkbcommon/include`, and Android x86_64 static libraries at `xkb-build/libxkbcommon.a` and `prefix/lib/libffi.a`. Use the protocols referenced by the pinned hwcomposer tree.

The build also needs Git, GNU tar, Python 3, Ninja, readelf, glslangValidator, Rust 1.93.0, and Rust 1.99.0 with the `x86_64-linux-android` target.
