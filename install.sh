#!/usr/bin/env bash
set -euo pipefail

pkg=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
w=/var/lib/waydroid
overlay="$w/overlay/vendor"
nodes="$w/lxc/waydroid/config_nodes"
data="${XDG_DATA_HOME:-$HOME/.local/share}/waydroid/data"
sockdir="$data/waydroid_tmp"
socket="$sockdir/gpu.sock"
state="${XDG_STATE_HOME:-$HOME/.local/state}/droidloom-waydroid"
backup="$state/backup"
tested_vendor=eng.aleast.20261022.130727

manager_pid=
ui_pid=
gpu_pid=
draft=
socket_created=false

die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

confirm() {
    local answer
    read -r -p "$1 [y/N] " answer && [[ $answer == [yY] || $answer == [yY][eE][sS] ]]
}

session_running() {
    LC_ALL=C waydroid status | grep -Eq '^Session:[[:space:]]+RUNNING$'
}

manager_running() {
    dbus-send --system --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus \
        org.freedesktop.DBus.NameHasOwner string:id.waydro.Container | grep -q 'boolean true'
}

android_prop() {
    sudo -n waydroid shell -- getprop "$1" </dev/null | tr -d '\r'
}

ensure_manager() {
    local i
    manager_running && return 0
    sudo -n waydroid container start </dev/null 9>&- &
    manager_pid=$!
    for ((i=0; i<50; i++)); do
        manager_running && return 0
        kill -0 "$manager_pid" 2>/dev/null || break
        sleep 0.2
    done
    die 'The Waydroid container manager did not start.'
}

open_android() {
    waydroid show-full-ui </dev/null 9>&- &
    ui_pid=$!
}

wait_for_android() {
    local i
    for ((i=0; i<90; i++)); do
        if session_running && [[ $(android_prop sys.boot_completed 2>/dev/null) == 1 ]]; then
            return 0
        fi
        if [[ -n $ui_pid ]] && ! kill -0 "$ui_pid" 2>/dev/null; then
            return 1
        fi
        sleep 1
    done
    return 1
}

stop_android() {
    local i
    waydroid session stop || true
    for ((i=0; i<50; i++)); do
        if ! session_running; then
            if [[ -n $ui_pid ]]; then
                kill "$ui_pid" 2>/dev/null || true
                ui_pid=
            fi
            return 0
        fi
        sleep 0.2
    done
    return 1
}

cleanup() {
    if [[ -n $ui_pid ]]; then
        waydroid session stop || true
        kill "$ui_pid" 2>/dev/null || true
    fi
    if [[ -n $gpu_pid ]]; then
        kill "$gpu_pid" 2>/dev/null || true
        wait "$gpu_pid" 2>/dev/null || true
    fi
    if $socket_created; then rm -f -- "$socket"; fi
    if [[ -n $manager_pid ]]; then kill "$manager_pid" 2>/dev/null || true; fi
    if [[ -n $draft && -d $draft ]]; then rm -r -- "$draft"; fi
}

resolve_gpu() {
    local link="/dev/dri/by-path/pci-$1-render"
    render=$(readlink -e -- "$link") && [[ -c $render ]] &&
        [[ $(cat "/sys/class/drm/${render##*/}/device/vendor") == 0x10de ]]
}

choose_gpu() {
    local bus name domain
    local -a buses=() names=()
    while IFS=, read -r bus name; do
        domain=${bus%%:*}
        bus=${domain: -4}:${bus#*:}
        bus=${bus,,}
        if resolve_gpu "$bus"; then
            buses+=("$bus")
            names+=("${name# } ($bus)")
        fi
    done < <(nvidia-smi --query-gpu=pci.bus_id,name --format=csv,noheader)
    (( ${#buses[@]} )) || die 'No NVIDIA GPU with a DRM render node was found.'
    if (( ${#buses[@]} == 1 )); then
        pci=${buses[0]}
        printf 'GPU: %s\n' "${names[0]}"
    else
        PS3='Select the NVIDIA GPU driving this Wayland desktop: '
        select name in "${names[@]}" Cancel; do
            [[ -n $name ]] || continue
            [[ $name != Cancel ]] || exit 0
            pci=${buses[REPLY-1]}
            break
        done
        [[ -n ${pci:-} ]] || exit 0
    fi
    resolve_gpu "$pci" || die "No render node for $pci."
}

write_config() {
    local work=$1
    local -a properties=(
        ro.hardware.gralloc=minigbm_gbm_mesa
        ro.hardware.egl=angle
        ro.hardware.vulkan=droidloom
        "gralloc.gbm.device=$render"
    )

    printf '%s\n' "${properties[@]}" > "$work/properties"
    awk -v props="$work/properties" '
        function finish_section() {
            if (section == "waydroid") print "mount_overlays = True"
            if (section == "properties") {
                while ((getline line < props) > 0) {
                    sub(/=/, " = ", line)
                    print line
                }
                close(props)
            }
        }
        BEGIN {
            while ((getline line < props) > 0) {
                split(line, fields, "=")
                managed[fields[1]] = 1
            }
            close(props)
        }
        /^[[:space:]]*\[/ {
            finish_section()
            section = $0
            sub(/^[[:space:]]*\[/, "", section)
            sub(/\].*$/, "", section)
            if (section == "properties") seen_properties = 1
        }
        {
            key = $0
            sub(/=.*/, "", key)
            gsub(/^[[:space:]]+|[[:space:]]+$/, "", key)
            if (section == "waydroid" && key == "mount_overlays") next
            if (section == "properties" && key in managed) next
            print
        }
        END {
            finish_section()
            if (!seen_properties) {
                print "\n[properties]"
                section = "properties"
                finish_section()
            }
        }
    ' "$work/waydroid.cfg" > "$work/new.cfg"
    awk -F= 'NR==FNR { managed[$1]=1; next } !($1 in managed)' \
        "$work/properties" "$work/waydroid_base.prop" > "$work/new.prop"
    cat "$work/properties" >> "$work/new.prop"
    awk -v render="$render" '
        $1 == "lxc.mount.entry" && $2 == "=" {
            if ($3 == render && $4 == substr(render, 2)) have_render = 1
            if ($3 == "/dev/dma_heap/system" && $4 == "dev/dma_heap/system") have_dma = 1
        }
        { print }
        END {
            if (!have_render)
                print "lxc.mount.entry = " render " " substr(render, 2) " none bind,create=file 0 0"
            if (!have_dma)
                print "lxc.mount.entry = /dev/dma_heap/system dev/dma_heap/system none bind,create=file 0 0"
        }
    ' "$work/config_nodes" > "$work/new.nodes"
}

apply_install() {
    local name
    while IFS= read -r name; do
        sudo install -Dm0644 -- "$pkg/guest/vendor/$name" "$overlay/$name" || return 1
    done < "$backup/vendor.list"
    sudo cp "$backup/new.cfg" "$w/waydroid.cfg" &&
    sudo cp "$backup/new.prop" "$w/waydroid_base.prop" &&
    sudo cp "$backup/new.nodes" "$nodes"
}

save_systemui_shader_caches() {
    local cache_dir="$data/user_de/0/com.android.systemui/code_cache"
    local destination="$1" name
    for name in com.android.skia.shaders_cache com.android.opengl.shaders_cache; do
        if sudo test -f "$cache_dir/$name"; then
            sudo mkdir -p -- "$destination" &&
                sudo mv -T -- "$cache_dir/$name" "$destination/$name" || return 1
        fi
    done
}

restore_files() {
    local name
    while IFS= read -r name; do
        sudo rm -f -- "$overlay/$name" || return 1
    done < "$backup/vendor.list"
    sudo tar -C "$overlay" -xpf "$backup/vendor.before.tar" &&
    sudo cp "$backup/waydroid.cfg" "$backup/waydroid_base.prop" "$w/" &&
    sudo cp "$backup/config_nodes" "$nodes" || return 1
    if [[ -f $backup/sockdir.mode ]]; then
        chmod "$(cat "$backup/sockdir.mode")" "$sockdir" || return 1
    fi
}

install_driver() {
    [[ ! -e $backup ]] || die 'A backup already exists. Choose Start or Uninstall.'
    [[ -c /dev/dma_heap/system ]] || die '/dev/dma_heap/system is missing.'
    choose_gpu
    ensure_manager
    if ! session_running; then
        printf 'Starting your current Waydroid installation to check the Android image.\n'
        open_android
    fi
    wait_for_android || die 'Start a working Waydroid session before installing.'
    local vendor abi
    vendor=$(android_prop ro.vendor.build.version.incremental)
    abi=$(android_prop ro.product.cpu.abilist)
    [[ $(android_prop ro.build.version.sdk) == 33 && ",$abi," == *,x86_64,* && ",$abi," == *,x86,* ]] ||
        die 'This package requires Android 13 with x86_64 and x86 ABIs.'
    [[ $vendor == "$tested_vendor" ]] || die "Vendor build $vendor does not match the packaged display libraries ($tested_vendor). See README.md."
    local lib listing
    for lib in libEGL_angle.so libGLESv1_CM_angle.so libGLESv2_angle.so; do
        listing=$(sudo -n waydroid shell -- ls "/vendor/lib/egl/$lib" </dev/null)
        [[ ${listing%$'\r'} == "/vendor/lib/egl/$lib" ]] || die "Missing 32-bit ANGLE library: $lib."
    done
    confirm 'Save your work in Android. Stop Waydroid and install the driver now?' || exit 0

    draft=$(mktemp -d "$state/backup.XXXXXXXX")
    local name
    local -a existing=()
    sudo cat "$w/waydroid.cfg" > "$draft/waydroid.cfg"
    sudo cat "$w/waydroid_base.prop" > "$draft/waydroid_base.prop"
    sudo cat "$nodes" > "$draft/config_nodes"
    printf '%s\n' "$pci" > "$draft/gpu"
    android_prop persist.waydroid.multi_windows > "$draft/multi_windows.before"
    (cd "$pkg/guest/vendor" && find lib lib64 -type f -name '*.so' -print | LC_ALL=C sort) > "$draft/vendor.list"
    sudo mkdir -p "$overlay"
    while IFS= read -r name; do
        if sudo test -e "$overlay/$name" || sudo test -L "$overlay/$name"; then
            existing+=("$name")
        fi
    done < "$draft/vendor.list"
    sudo tar -C "$overlay" -cpf "$draft/vendor.before.tar" -T /dev/null -- "${existing[@]}"
    write_config "$draft"
    mv -- "$draft" "$backup"
    draft=
    printf 'Backup saved to %s\n' "$backup"

    if [[ $(cat "$backup/multi_windows.before") == true ]]; then
        waydroid prop set persist.waydroid.multi_windows false
        [[ $(android_prop persist.waydroid.multi_windows) == false ]] ||
            die 'Could not switch to the full Android window. Choose Uninstall to restore the backup.'
    fi
    stop_android || die 'Waydroid did not stop. Choose Uninstall to restore the backup.'
    if ! apply_install || ! save_systemui_shader_caches "$backup/systemui-cache.before"; then
        die 'Installation was interrupted. Choose Uninstall to restore the backup.'
    fi
    printf 'Driver installed. Choose Start when you want to use it again.\n'
    start_driver
}

start_driver() {
    [[ -f $backup/gpu ]] || die 'Choose Install first.'
    local pci mode configured i
    pci=$(cat "$backup/gpu")
    resolve_gpu "$pci" || die "No NVIDIA render node for $pci."
    [[ -c /dev/dma_heap/system ]] || die '/dev/dma_heap/system is missing.'
    configured=$(sudo awk -F= '$1 == "gralloc.gbm.device" {print $2}' "$w/waydroid_base.prop")
    [[ $configured == "$render" ]] || die "Configured render node is $configured, but $pci now uses $render. Uninstall and install again."
    if session_running; then
        confirm 'Close the current Android session and start with the packaged driver?' || exit 0
        stop_android || die 'Waydroid did not stop.'
    fi
    ensure_manager
    mkdir -p -m 0755 -- "$sockdir"
    mode=$(stat -c %a -- "$sockdir")
    if (( (8#$mode & 0111) != 0111 )); then
        [[ -f $backup/sockdir.mode ]] || printf '%s\n' "$mode" > "$backup/sockdir.mode"
        chmod a+x -- "$sockdir"
    fi
    [[ -w $sockdir ]] || die "Your desktop user cannot write to $sockdir."
    rm -f -- "$socket"
    socket_created=true
    "$pkg/host/droidloom-gpu-server" --gpu "$pci" --render-node "$render" --socket "$socket" 9>&- &
    gpu_pid=$!
    for ((i=0; i<100; i++)); do
        [[ -S $socket ]] && break
        kill -0 "$gpu_pid" 2>/dev/null || die 'The GPU server exited during startup.'
        sleep 0.1
    done
    [[ -S $socket ]] || die 'The GPU server did not create its socket.'
    chmod 0666 -- "$socket"
    open_android
    wait_for_android || die 'Android did not finish booting. Choose Uninstall to restore the previous driver.'
    [[ $(android_prop ro.hardware.gralloc) == minigbm_gbm_mesa &&
        $(android_prop ro.hardware.egl) == angle && $(android_prop ro.hardware.vulkan) == droidloom ]] ||
        die 'Android did not load the packaged graphics settings. Choose Uninstall to restore the previous driver.'
    printf 'Waydroid is running. Keep this terminal open. Press Ctrl+C to stop.\n'
    while kill -0 "$ui_pid" 2>/dev/null && kill -0 "$gpu_pid" 2>/dev/null; do
        sleep 1
    done
    if session_running; then die 'The GPU server or Android window exited unexpectedly.'; fi
}

uninstall_driver() {
    [[ -d $backup ]] || die "No installer backup at $backup."
    printf 'Restore the Waydroid files saved in %s\n' "$backup"
    confirm 'Restore the saved configuration and close any running Android apps?' || exit 0
    stop_android || die 'Waydroid did not stop.'
    restore_files &&
        save_systemui_shader_caches "$backup/systemui-cache.after" ||
        die "Restore did not finish. The backup is still at $backup."
    rm -f -- "$socket"
    if [[ $(cat "$backup/multi_windows.before") == true ]]; then
        ensure_manager
        open_android
        wait_for_android || die 'Files restored. Start Android and run: waydroid prop set persist.waydroid.multi_windows true'
        waydroid prop set persist.waydroid.multi_windows true
        [[ $(android_prop persist.waydroid.multi_windows) == true ]] ||
            die 'Files restored. Run: waydroid prop set persist.waydroid.multi_windows true'
        stop_android || die 'Waydroid did not stop after restoring its window mode.'
    fi
    mv -- "$backup" "$(mktemp -d "$state/restored.XXXXXXXX")/backup"
    printf 'Previous Waydroid configuration restored. Start Waydroid as usual.\n'
}

[[ $EUID != 0 ]] || die 'Run this script as your Wayland desktop user. It asks for sudo when needed.'
display=${WAYLAND_DISPLAY:-wayland-0}
if [[ $display != /* ]]; then
    display="${XDG_RUNTIME_DIR:-/run/user/$EUID}/$display"
fi
[[ -S $display ]] || die 'Open a terminal in your Wayland desktop session.'
[[ $(uname -m) == x86_64 && -x $pkg/host/droidloom-gpu-server && -d $pkg/guest/vendor ]] ||
    die 'Run the script from the extracted x86_64 package.'
command -v waydroid >/dev/null || die 'Install and initialize Waydroid first.'
[[ -f $w/waydroid.cfg && -f $w/waydroid_base.prop && -f $nodes ]] ||
    die 'Initialize Waydroid and boot Android successfully before installing this driver.'
mkdir -p -- "$state"
exec 9>"$state/lock"
flock -n 9 || die 'Another installer or packaged GPU server is already running.'
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' HUP TERM

printf 'Waydroid NVIDIA graphics driver\n'
PS3='Choose an action: '
select action in Install Start Uninstall Quit; do
    case $action in
        Install) sudo -v; install_driver; break ;;
        Start) sudo -v; start_driver; break ;;
        Uninstall) sudo -v; uninstall_driver; break ;;
        Quit) break ;;
        *) printf 'Enter the number for an action.\n' ;;
    esac
done
