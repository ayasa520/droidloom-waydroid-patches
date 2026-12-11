"""Build the three ANGLE vendor modules from their Android 13 Soong definitions."""

from collections import defaultdict
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys


LIBRARIES = ("libGLESv2_angle", "libEGL_angle", "libGLESv1_CM_angle")


def ninja_paths(paths):
    escaped = (str(path).replace("$", "$$").replace(" ", "$ ").replace(":", "$:") for path in paths)
    return " ".join(escaped)


def read_modules(blueprint):
    # The generated Android.bp consists of module blocks with literal values.
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|//[^\n]*|\w+|[{}\[\]:,]', blueprint)
    tokens = [token for token in tokens if not token.startswith("//")]
    modules = {}
    index = 0
    while index < len(tokens):
        kind = tokens[index]
        start = index + 1
        depth = 1
        index = start + 1
        while depth:
            depth += (tokens[index] == "{") - (tokens[index] == "}")
            index += 1
        properties = []
        for token, following in zip(tokens[start:index], tokens[start + 1:index] + [""]):
            if following == ":" and not token.startswith('"'):
                token = json.dumps(token)
            if token != "," or following not in ("}", "]"):
                properties.append(token)
        module = json.loads(" ".join(properties))
        if "name" in module:
            modules[module["name"]] = kind, module
    return modules


def target_properties(modules, name):
    _, module = modules[name]
    properties = defaultdict(list)
    keys = (
        "srcs", "local_include_dirs", "generated_headers", "cflags", "cppflags",
        "static_libs", "shared_libs", "ldflags", "exclude_srcs",
    )
    for default in module.get("defaults", []):
        for key, values in target_properties(modules, default).items():
            properties[key].extend(values)
    arch = module.get("arch", {}).get("x86_64", {})
    android = module.get("target", {}).get("android", {})
    for key in keys:
        for variant in (module, arch, android):
            properties[key].extend(variant.get(key, []))
    return {key: list(dict.fromkeys(values)) for key, values in properties.items()}


def build(source, output):
    ndk = Path(os.environ["ANDROID_NDK_ROOT"])
    tools = ndk / "toolchains/llvm/prebuilt/linux-x86_64/bin"
    cpu_features = ndk / "sources/android/cpufeatures"
    if not (cpu_features / "cpu-features.c").is_file():
        raise SystemExit(f"Missing NDK cpufeatures source in {cpu_features}")
    modules = read_modules((source / "Android.bp").read_text())
    modules["cpufeatures"] = "cc_library_static", {
        "srcs": [str(cpu_features / "cpu-features.c")],
        "local_include_dirs": [str(cpu_features)],
        "shared_libs": ["libdl"],
    }

    output.mkdir(parents=True, exist_ok=True)
    generated = output / "gen"
    generated.mkdir(exist_ok=True)
    sources = {}
    done = set()
    ninja = [
        "rule generate", "  command = $command", "  restat = 1",
        "rule compile", "  command = $compiler $flags -MMD -MF $out.d -c $in -o $out",
        "  depfile = $out.d", "  deps = gcc",
        "rule archive", f"  command = {shlex.quote(str(tools / 'llvm-ar'))} rcs $out $in",
        "rule link", f"  command = {shlex.quote(str(tools / 'x86_64-linux-android28-clang++'))} "
        "-shared -static-libstdc++ -Wl,--as-needed -Wl,--no-undefined -Wl,--gc-sections "
        "-Wl,-z,max-page-size=16384 $in $flags -o $out",
    ]

    def generate(name):
        _, module = modules[name]
        outputs = [str(generated / file) for file in module["out"]]
        if name not in done:
            script, = module["tool_files"]
            inputs = module.get("srcs", [])
            locations = dict(zip(module["out"], outputs))
            locations.update({file: file for file in inputs})
            command = module["cmd"].replace("$(location)", shlex.quote(script))
            command = re.sub(r"\$\(location ([^)]+)\)",
                             lambda match: shlex.quote(locations[match[1]]), command)
            ninja.append(f"build {ninja_paths(outputs)}: generate {ninja_paths([script, *inputs])}")
            command = f"{shlex.quote(sys.executable)} {command}"
            ninja.append(f"  command = {command.replace('$', '$$')}")
            done.add(name)
        return outputs

    def dependencies(name):
        if name not in sources:
            props = target_properties(modules, name)
            sources[name] = props
            for library in props["static_libs"]:
                dependencies(library)
        return sources[name]

    for name in LIBRARIES:
        dependencies(name)

    for name, props in sources.items():
        headers = [file for rule in props["generated_headers"] for file in generate(rule)]
        objdir = output / "obj" / name
        objdir.mkdir(parents=True, exist_ok=True)
        objects = []
        flags = ["-fPIC", "-ffunction-sections", "-fdata-sections",
                 "-I" + str(generated), "-I" + str(cpu_features)]
        flags.extend("-I" + (directory or ".") for directory in props["local_include_dirs"])
        flags.extend(props["cflags"])
        for index, file in enumerate(props["srcs"]):
            if file in props["exclude_srcs"]:
                continue
            cxx = Path(file).suffix in (".cpp", ".cc", ".cxx")
            compiler = tools / ("x86_64-linux-android28-clang++" if cxx else "x86_64-linux-android28-clang")
            obj = str(objdir / f"{index}-{Path(file).stem}.o")
            cxx_flags = ["-std=gnu++17", *props["cppflags"]] if cxx else []
            edge = f"build {ninja_paths([obj])}: compile {ninja_paths([file])}"
            ninja.append(edge + (" | " + ninja_paths(headers) if headers else ""))
            ninja.append(f"  compiler = {shlex.quote(str(compiler)).replace('$', '$$')}")
            ninja.append(f"  flags = {shlex.join(flags + cxx_flags).replace('$', '$$')}")
            objects.append(obj)

        if name not in LIBRARIES:
            ninja.append(f"build {ninja_paths([output / (name + '.a')])}: archive {ninja_paths(objects)}")
            continue

        # Soong includes the transitive static libraries in each shared module's link.
        waiting = list(props["static_libs"])
        static = {}
        shared = dict.fromkeys(props["shared_libs"])
        while waiting:
            library = waiting.pop(0)
            if library not in static:
                static[library] = output / (library + ".a")
                waiting.extend(sources[library]["static_libs"])
                shared.update(dict.fromkeys(sources[library]["shared_libs"]))
        dynamic = [str(output / (library + ".so")) for library in shared if library in LIBRARIES]
        system = ["-l" + library.removeprefix("lib") for library in shared if library not in LIBRARIES]
        operands = [*objects, *map(str, static.values()), *dynamic]
        soname = name + ".so"
        ninja.append(f"build {ninja_paths([output / soname])}: link {ninja_paths(operands)}")
        ninja.append(f"  flags = {shlex.join(['-Wl,-soname,' + soname, *system, *props['ldflags']])}")

    ninja.append("default " + ninja_paths(output / (name + ".so") for name in LIBRARIES))
    graph = output / "build.ninja"
    graph.write_text("\n".join(ninja) + "\n")
    subprocess.run(["ninja", "-f", graph, "-j", os.environ.get("ANGLE_JOBS", "8")],
                   cwd=source, check=True)
    for name in LIBRARIES:
        subprocess.run([tools / "llvm-strip", "--strip-unneeded", output / (name + ".so")], check=True)
    _, license_module = modules["external_angle_license"]
    notices = output / "notices"
    for file in license_module["license_text"]:
        destination = notices / file
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / file, destination)
    shutil.copyfile(cpu_features / "NOTICE", notices / "NDK-cpufeatures.txt")


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
