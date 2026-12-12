#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
: "${ANDROID_NDK_ROOT:?Set ANDROID_NDK_ROOT to an Android NDK with API 33 compilers}"
: "${ANDROID_HEADERS:?Set ANDROID_HEADERS to the matching Android 13 platform and HIDL headers}"
: "${WAYDROID_IMAGE_ROOT:?Set WAYDROID_IMAGE_ROOT to the extracted Waydroid system, vendor and APEX libraries}"
: "${HWC_BUILD_INPUTS:?Set HWC_BUILD_INPUTS to the Wayland and XKB build inputs}"
for input in ANDROID_NDK_ROOT ANDROID_HEADERS WAYDROID_IMAGE_ROOT HWC_BUILD_INPUTS; do
    resolved=$(realpath -e -- "${!input}")
    printf -v "$input" '%s' "$resolved"
done
export ANDROID_NDK_ROOT ANDROID_HEADERS WAYDROID_IMAGE_ROOT HWC_BUILD_INPUTS

vendor_build=eng.aleast.20261022.130727
if ! grep -Fxq "ro.vendor.build.version.incremental=$vendor_build" "$WAYDROID_IMAGE_ROOT/vendor/build.prop"; then
    printf 'Expected Waydroid vendor build %s in %s/vendor/build.prop\n' "$vendor_build" "$WAYDROID_IMAGE_ROOT" >&2
    exit 1
fi

mkdir -p "$root/.work" "$root/dist"
work=$(mktemp -d "$root/.work/build.XXXXXXXX")
trap 'rm -r -- "$work"' EXIT

fetch_and_patch() {
    local name=$1 url=$2 revision=$3
    local tree="$work/$name" patch
    git init --quiet "$tree"
    git -C "$tree" fetch --quiet --depth=1 "$url" "$revision"
    git -C "$tree" checkout --quiet --detach FETCH_HEAD
    printf '%s %s\n' "$name" "$(git -C "$tree" rev-parse HEAD)" >> "$work/upstream-commits.txt"
    for patch in "$root/patches/$name/"*.patch; do
        printf 'Applying %s\n' "${patch##*/}"
        git -C "$tree" apply "$patch"
    done
}

fetch_and_patch droidloom https://github.com/denialwm/droidloom.git "${DROIDLOOM_COMMIT:-708779dbbbc729502261c829978820ca839e6c52}"
fetch_and_patch minigbm https://github.com/waydroid/android_external_minigbm.git "${MINIGBM_COMMIT:-e5a7769a4892cd1b6c61c56a8bedfc9b93584704}"
fetch_and_patch hwcomposer https://github.com/waydroid/android_hardware_waydroid.git "${HWCOMPOSER_COMMIT:-a575cfcc12ab79a122844218f2c6df5bd208cca0}"
fetch_and_patch angle https://github.com/msft-mirror-aosp/platform.external.angle.git "${ANGLE_COMMIT:-353815e0d958c63adc3425df35baf61f097d2da2}"

name=waydroid-nvidia-android13-x86_64
pkg="$work/$name"
vendor="$pkg/guest/vendor"
toolchain="$ANDROID_NDK_ROOT/toolchains/llvm/prebuilt/linux-x86_64/bin"
target="$root/.work/cargo"
(
    cd "$work/droidloom"
    cargo +1.93.0 build --release --locked --target-dir "$target" -p droidloom-gpu-server
    CARGO_TARGET_X86_64_LINUX_ANDROID_LINKER="$toolchain/x86_64-linux-android33-clang" \
    CARGO_TARGET_X86_64_LINUX_ANDROID_RUSTFLAGS='-C link-arg=-Wl,-soname,vulkan.droidloom.so -C link-arg=-Wl,-z,max-page-size=16384' \
        cargo +1.99.0 build --release --locked --target-dir "$target" --target x86_64-linux-android -p droidloom-vulkan
)

install -Dm755 "$target/release/droidloom-gpu-server" "$pkg/host/droidloom-gpu-server"
install -m644 "$root"/systemd/droidloom-waydroid.{socket,service} "$pkg/host/"
install -Dm644 "$target/x86_64-linux-android/release/libdroidloom_vulkan.so" "$vendor/lib64/hw/vulkan.droidloom.so"
python3 "$root/build-android.py" "$work" "$vendor"

python3 "$root/build-angle.py" "$work/angle" "$work/angle-out"
for library in libEGL_angle.so libGLESv1_CM_angle.so libGLESv2_angle.so; do
    install -Dm644 "$work/angle-out/$library" "$vendor/lib64/egl/$library"
done
python3 "$root/verify-overlay.py" "$vendor"

install -m755 "$root/install.sh" "$pkg/install.sh"
install -m644 "$root/README.md" "$pkg/README.md"
install -m644 "$work/droidloom/LICENSE" "$work/droidloom/THIRD_PARTY.md" "$pkg/"
cp -a "$work/droidloom/LICENSES" "$pkg/"
cp -a "$root/LICENSES/." "$pkg/LICENSES/"
cp -a "$work/angle-out/notices" "$pkg/LICENSES/ANGLE"

mkdir -p "$pkg/source/droidloom"
install -m644 "$work/upstream-commits.txt" "$pkg/source/upstream-commits.txt"
tar -C "$work/droidloom" -cf - Cargo.toml Cargo.lock rust-toolchain.toml LICENSE LICENSES THIRD_PARTY.md \
    android/gpu/droidloom-vulkan android/gpu/waydroid-init graphics/droidloom-gpu-protocol graphics/droidloom-minigbm \
    graphics/droidloom-transport runtime/droidloom-gpu-server tools/droidloom-gpu-gen |
    tar -xf - -C "$pkg/source/droidloom"
cp -a "$root/patches" "$root/systemd" "$root/build.sh" "$root/build-android.py" "$root/build-angle.py" "$root/verify-overlay.py" \
    "$root/install.sh" "$root/README.md" "$root/LICENSES" "$pkg/source/"

python3 - "$work/droidloom" "$pkg/LICENSES/rust" <<'PY_NOTICE'
import json
from pathlib import Path
import shutil
import subprocess
import sys

source, destination = map(Path, sys.argv[1:])
metadata = json.loads(subprocess.check_output([
    "cargo", "+1.93.0", "metadata", "--locked", "--format-version=1",
    "--filter-platform=x86_64-unknown-linux-gnu",
], cwd=source, text=True))
notice_names = {"LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT", "AUTHORS"}
for package in metadata["packages"]:
    if package["source"] is None:
        continue
    crate = Path(package["manifest_path"]).parent
    target = destination / f'{package["name"]}-{package["version"]}'
    for notice in crate.iterdir():
        if notice.is_file() and notice.name.split(".", 1)[0].split("-", 1)[0].upper() in notice_names:
            target.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(notice, target / notice.name)
PY_NOTICE

tar -czf "$work/$name.tar.gz" -C "$work" "$name"
mv -T -- "$work/$name.tar.gz" "$root/dist/$name.tar.gz"
printf '%s\n' "$root/dist/$name.tar.gz"
