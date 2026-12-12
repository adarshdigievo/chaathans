"""Read-only runtime files for foreground Codex commands on macOS."""

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HOMEBREW_CELLARS = (Path("/opt/homebrew/Cellar"), Path("/usr/local/Cellar"))


def executable_file(path):
    try:
        path = path.resolve(strict=True)
        if path.is_file() and os.access(path, os.X_OK):
            return path
    except (OSError, RuntimeError):
        pass
    return None


def python_installation(binary, owner):
    """A workspace symlink can select a known interpreter, never a grant root."""
    if not binary or not (version := re.fullmatch(r"python(3\.\d+t?)", binary.name)):
        return None
    prefix = binary.parent.parent
    if binary.parent.name != "bin":
        return None
    if prefix.parent == owner / ".local/share/uv/python":
        if not re.fullmatch(
            r"cpython-3\.[\w.]+-macos-(?:aarch64|x86_64)-none", prefix.name
        ):
            return None
    elif prefix.parent == Path("/Library/Frameworks/Python.framework/Versions"):
        if prefix.name != version[1]:
            return None
    else:
        cellar = next((c for c in HOMEBREW_CELLARS if prefix.is_relative_to(c)), None)
        if not cellar:
            return None
        parts = prefix.relative_to(cellar).parts
        if (len(parts) != 6 or parts[0] != "python@" + version[1]
                or not re.fullmatch(r"\d+\.\d+\.\d+(?:_\d+)?", parts[1])
                or parts[2:] != ("Frameworks", "Python.framework", "Versions", version[1])):
            return None
    lib = prefix / "lib"
    stdlib = lib / binary.name
    if not stdlib.is_dir() or stdlib.resolve() != stdlib:
        return None
    reads = {binary, stdlib}
    if any(prefix.is_relative_to(c) for c in HOMEBREW_CELLARS):
        # Homebrew's bin/pythonX.Y is a keg-local symlink into the framework.
        keg_bin = prefix.parents[3] / "bin"
        if keg_bin.is_dir() and keg_bin.resolve() == keg_bin:
            reads.add(keg_bin)
        reads.update(homebrew_libraries([binary, *(stdlib / "lib-dynload").glob("*.so")]))
    for path in (lib / f"lib{binary.name}.dylib", prefix / "Python"):
        if path.is_file() and path.resolve().is_relative_to(prefix):
            reads.add(path.resolve())
    return reads, stdlib / "site-packages"


def node_installation(candidate, owner, project):
    if not candidate.is_absolute() or candidate.is_relative_to(project):
        return None
    binary = executable_file(candidate)
    if (
        not binary
        or binary.is_relative_to(project)
        or binary.name != "node"
        or binary.parent.name != "bin"
    ):
        return None
    prefix = binary.parent.parent
    nvm = prefix.parent == owner / ".nvm/versions/node"
    fnm = (
        prefix.name == "installation"
        and prefix.parent.parent == owner / ".local/share/fnm/node-versions"
    )
    if nvm and re.fullmatch(r"v\d+\.\d+\.\d+", prefix.name):
        return binary
    if fnm and re.fullmatch(r"v\d+\.\d+\.\d+", prefix.parent.name):
        return binary
    if prefix in (Path("/usr/local"), Path("/usr")):
        return binary
    # An owner-installed alias may point to a standard standalone Node
    # distribution in another location. Never grant its enclosing directory.
    if (
        candidate == owner / ".local/bin/node"
        and prefix != owner
        and prefix.is_relative_to(owner)
        and (prefix / "include/node/node_version.h").is_file()
    ):
        return binary
    return None


def homebrew_libraries(images):
    """Read load commands from trusted runtimes without running them."""
    if sys.platform != "darwin":
        return set()
    try:
        listing = subprocess.run(
            ["/usr/bin/otool", "-L", *images], capture_output=True, text=True, timeout=3, check=True,
            cwd="/", env={"PATH": "/usr/bin:/bin"},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    reads = set()
    for name in re.findall(r"^\s+(/[^\n]+?\.dylib) \(compatibility version", listing, re.MULTILINE):
        path = Path(name)
        resolved = path.resolve()
        if path.is_file() and any(resolved.is_relative_to(cellar) for cellar in HOMEBREW_CELLARS):
            reads.add(resolved)
    return reads


def ruby_tools(project, owner):
    if not (project / "Gemfile").is_file() and not (project / ".ruby-version").is_file():
        return {}, set(), {}
    version_file = project / ".ruby-version"
    if not version_file.exists():
        version_file = owner / ".rbenv/version"
    try:
        if version_file.is_symlink() or not version_file.is_file():
            return {}, set(), {}
        with version_file.open("rb") as handle:
            version = handle.read(80).strip().decode("ascii")
    except (OSError, UnicodeError):
        return {}, set(), {}
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        return {}, set(), {}
    prefix = owner / ".rbenv/versions" / version
    minor = version.rsplit(".", 1)[0]
    abi = minor + ".0"
    lib = prefix / "lib"
    stdlib = lib / "ruby" / abi
    binary = prefix / "bin/ruby"
    if prefix.resolve() != prefix or executable_file(binary) != binary or not stdlib.is_dir() or stdlib.resolve() != stdlib:
        return {}, set(), {}
    commands = {"ruby": binary}
    libraries = homebrew_libraries([binary, *stdlib.glob("*-darwin*/*.bundle")])
    reads = {binary, stdlib, *libraries}
    gems = lib / "ruby/gems" / abi
    for path in (lib / f"libruby.{minor}.dylib", gems / "specifications/default",
                 lib / "ruby/site_ruby", lib / "ruby/vendor_ruby"):
        if path.exists() and path.resolve() == path:
            reads.add(path)
    bundle = prefix / "bin/bundle"
    if executable_file(bundle) == bundle:
        commands["bundle"] = bundle
        reads.add(bundle)
        reads.update(p for p in (gems / "gems").glob("bundler-*") if p.is_dir() and p.resolve() == p)
    settings = {"RBENV_VERSION": version, "BUNDLE_DISABLE_VERSION_CHECK": "true"}
    if (project / "vendor/bundle").is_dir():
        settings["BUNDLE_PATH"] = str(project / "vendor/bundle")
        vendored = str(project / "vendor/bundle/ruby" / abi)
        settings.update(GEM_HOME=vendored, GEM_PATH=vendored)
    return commands, reads, settings


def python_candidates(project_python, owner, *, requested=None):
    if requested and re.fullmatch(r"3\.\d{1,2}(?:\.\d{1,3})?", requested):
        # An untrusted version file can select only an existing supported distribution.
        store = owner / ".local/share/uv/python"
        for install in sorted(store.glob(f"cpython-{requested}-macos-*-none")):
            yield install / "bin/python3"
        if requested.count(".") == 1:
            yield Path("/Library/Frameworks/Python.framework/Versions") / requested / "bin/python3"
            for prefix in (Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
                yield prefix / f"python{requested}"
    yield project_python
    yield Path(sys.executable)
    # A frozen desktop service is not a Python executable. Pick an installed
    # interpreter without running a shim or trusting a directory from PATH.
    if discovered := shutil.which("python3"):
        yield Path(discovered)
    uv_store = owner / ".local/share/uv/python"
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    for install in sorted(uv_store.glob(f"cpython-{minor}-macos-*-none")):
        yield install / "bin/python3"
    for prefix in (Path("/Library/Frameworks/Python.framework/Versions/Current"),
                   Path("/opt/homebrew"), Path("/usr/local")):
        yield prefix / "bin/python3"


def go_installation():
    """Resolve the installed Go distribution without running a PATH or project shim."""
    roots = []
    for cellar in HOMEBREW_CELLARS:
        selected = (cellar.parent / "opt/go/libexec").resolve()
        if (selected.parent.parent == cellar / "go" and selected.name == "libexec"
                and re.fullmatch(r"\d+[.\d]*(?:_\d+)?", selected.parent.name)):
            roots.append(selected)
    roots.append(Path("/usr/local/go"))
    for root in roots:
        if (root.resolve() == root and executable_file(root / "bin/go") == root / "bin/go"
                and (root / "src/runtime").is_dir() and (root / "pkg/tool").is_dir()):
            return root
    return None


def foreground_tools(project, session, *, owner=None, allow_downloads=False, scratch=None, python_version=None):
    """Return shell env and exact grants; never execute project discovery code."""
    owner = owner or Path.home()
    commands, reads, ruby_env = ruby_tools(project, owner)
    denies = set()
    project_python = project / ".venv/bin/python"
    use_venv = False
    for candidate in python_candidates(project_python, owner, requested=python_version):
        binary = executable_file(candidate)
        installation = python_installation(binary, owner)
        if installation:
            paths, site = installation
            commands.update(python=binary, python3=binary)
            use_venv = candidate == project_python and (project / ".venv/pyvenv.cfg").is_file()
            reads.update(paths)
            distribution = binary.parent.parent
            if (
                candidate == project / ".venv/bin/python"
                and distribution.parent == owner / ".local/share/uv/python"
            ):
                # Seatbelt canonicalizes individual allow rules. Following uv's
                # minor-version directory symlink also needs readlink on its
                # original inode. Scope that grant to the installation store and
                # close its other entries, including downloads and other versions.
                family, release, platform = distribution.name.split("-", 2)
                minor = ".".join(release.split(".")[:2])
                store = distribution.parent
                alias = store / f"{family}-{minor}-{platform}"
                if alias.is_symlink() and alias.resolve() == distribution:
                    reads.add(store)
                    for sibling in store.iterdir():
                        if (
                            sibling not in (alias, distribution)
                            and not sibling.is_symlink()
                        ):
                            denies.add(sibling)
                    for folder, allowed in (
                        (distribution, {"bin", "lib"}),
                        (binary.parent, {binary.name}),
                        (
                            distribution / "lib",
                            {binary.name, f"lib{binary.name}.dylib"},
                        ),
                    ):
                        for child in folder.iterdir():
                            if child.name not in allowed and not child.is_symlink():
                                denies.add(child)
                    for sensitive in (
                        ".env*",
                        ".netrc",
                        ".npmrc",
                        ".pypirc",
                        "*.pem",
                        "*.key",
                        "auth.json",
                        "credentials*",
                    ):
                        denies.add(store / "**" / sensitive)
            denies.add(site)
            break
    # Quarantine PATH to aliases. In particular never add ~/.local/bin,
    # a global npm prefix, or the user's general-purpose agent directory.
    discovered = shutil.which("node")
    node_candidates = [Path(discovered)] if discovered else []
    for candidate in [
        *node_candidates,
        owner / ".local/bin/node",
        Path("/usr/local/bin/node"),
        Path("/usr/bin/node"),
    ]:
        binary = node_installation(candidate, owner, project.resolve())
        if not binary:
            continue
        commands["node"] = binary
        reads.add(binary)
        npm = binary.parent.parent / "lib/node_modules/npm"
        entry = npm / "bin/npm-cli.js"
        if npm.exists() and npm.resolve() == npm and executable_file(entry) == entry:
            reads.add(npm)
            commands["npm"] = entry
        break
    uv = owner / ".local/bin/uv"
    if executable_file(uv) == uv:
        commands["uv"] = uv
        reads.add(uv)
    go = go_installation()
    if go:
        for name in ("go", "gofmt"):
            binary = go / "bin" / name
            if executable_file(binary) == binary:
                commands[name] = binary
                reads.add(binary)
        for name in ("VERSION", "go.env", "src", "pkg", "lib"):
            item = go / name
            if item.exists() and item.resolve() == item:
                reads.add(item)
    # Apple's shasum loads libperl and Digest::SHA from the OS-supplied
    # version directory. Leave the site, user and Extras module paths closed.
    for runtime in Path("/System/Library/Perl").glob("[0-9]*"):
        if re.fullmatch(r"\d+\.\d+", runtime.name) and runtime.is_dir() and not runtime.is_symlink():
            reads.add(runtime)
    # The system shims use xcrun; select the developer tools without opening
    # the user's general PATH or a writable toolchain directory.
    apple_env = {}
    for developer in (Path("/Library/Developer/CommandLineTools"), Path("/Applications/Xcode.app/Contents/Developer")):
        user_bin = developer / "usr/bin"
        if executable_file(user_bin / "git") == user_bin / "git":
            for name, installed in (("git", "git"), ("make", "gnumake")):
                binary = user_bin / installed
                if executable_file(binary) == binary:
                    commands[name] = binary
                    reads.add(binary)
            xcode = developer.name == "Developer"
            toolchain = developer / "Toolchains/XcodeDefault.xctoolchain" if xcode else developer
            for name in ("ar", "ranlib"):
                # ranlib may be a symlink to libtool; preserve its invocation name.
                supplied = toolchain / "usr/bin" / name
                binary = executable_file(supplied)
                if binary and binary.is_relative_to(toolchain):
                    commands[name] = binary
                    reads.add(binary)
            sdk_root = developer / "Platforms/MacOSX.platform/Developer/SDKs" if xcode else developer / "SDKs"
            sdk = (sdk_root / "MacOSX.sdk").resolve()
            cc = toolchain / "usr/bin/clang"
            ld = toolchain / "usr/bin/ld"
            if (executable_file(cc) == cc and executable_file(ld) == ld and sdk.is_dir()
                    and sdk.is_relative_to(developer)):
                commands.update(dict.fromkeys(("cc", "clang", "c++", "clang++"), cc), ld=ld)
                # Apple's gcc and g++ compatibility drivers dispatch to clang
                # via xcrun, which would require the whole developer directory.
                for name in ("gcc", "g++"):
                    driver = executable_file(cc.with_name(name))
                    if driver and driver.is_relative_to(toolchain):
                        commands[name] = cc
                lib = toolchain / "usr/lib"
                reads.update((cc, ld, sdk, lib / "clang"))
                reads.update(p for p in lib.glob("*.dylib") if p.resolve().is_relative_to(toolchain))
                apple_env["SDKROOT"] = str(sdk)
            break
    if not commands and not reads:
        return {}, {}
    directory = session / "tool-bin"
    directory.mkdir(mode=0o700, exist_ok=True)
    for name in ("python", "python3", "uv", "node", "npm", "git", "ruby", "bundle",
                 "make", "cc", "clang", "c++", "clang++", "gcc", "g++", "ld", "ar", "ranlib", "go", "gofmt"):
        alias = directory / name
        if alias.is_symlink() or alias.is_file():
            alias.unlink()
        if name in commands:
            if use_venv and name in ("python", "python3"):
                # CPython discovers pyvenv.cfg from its invocation path.
                # An alias directly to the base interpreter loses project dependencies.
                alias.write_text(f'#!/bin/sh\nexec {shlex.quote(str(project_python))} "$@"\n')
                alias.chmod(0o700)
            elif name == "ar" and "ranlib" in commands:
                # Apple ar locates ranlib beside its resolved executable.
                # Keep the pair together without exposing the developer bin directory.
                shutil.copy2(commands[name], alias)
            else:
                alias.symlink_to(commands[name])
    reads.add(directory)
    scratch = scratch if scratch is not None else session / "tool-tmp"
    scratch.mkdir(mode=0o700, exist_ok=True)
    if ruby_env and "GEM_HOME" not in ruby_env:
        ruby_env.update(GEM_HOME=str(scratch / "gems"), GEM_PATH=str(scratch / "gems"))
    for cellar in HOMEBREW_CELLARS:
        if any(path.is_relative_to(cellar) for path in reads):
            # macOS needs readlink on opt/<formula> before it can reach the
            # exact allowed keg files. Unrelated symlink destinations remain denied.
            opt = cellar.parent / "opt"
            if opt.is_dir() and opt.resolve() == opt:
                reads.add(opt)
                denies.update(child for child in opt.iterdir() if not child.is_symlink())
    grants = {
        **dict.fromkeys(reads, "read"),
        **dict.fromkeys(denies, "deny"),
        scratch: "write",
    }
    if allow_downloads:
        package_env = {
            "XDG_CACHE_HOME": str(scratch / "cache"),
            "UV_CACHE_DIR": str(scratch / "uv-cache"),
            "NPM_CONFIG_CACHE": str(scratch / "npm-cache"),
        }
    else:
        package_env = {"UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never", "UV_NO_CACHE": "1", "NPM_CONFIG_OFFLINE": "true"}
    if go:
        package_env.update(GOROOT=str(go), GOCACHE=str(scratch / "go-cache"), GOPATH=str(scratch / "gopath"),
                           GOENV="off", GOTELEMETRY="off")
        if not allow_downloads:
            package_env.update(GOPROXY="off", GOTOOLCHAIN="local")
    return {
        "PATH": f"{directory}:/usr/bin:/bin",
        "TMPDIR": str(scratch),
        "TMPPREFIX": str(scratch / "zsh"),
        "UV_PYTHON_INSTALL_DIR": str(scratch / "uv-python"),
        "OPENSSL_CONF": "/dev/null",
        "PYTHONNOUSERSITE": "1",
        **({"VIRTUAL_ENV": str(project_python.parent.parent)} if use_venv else {}),
        **ruby_env,
        **apple_env,
        **package_env,
        "NPM_CONFIG_USERCONFIG": "/dev/null",
        "NPM_CONFIG_UPDATE_NOTIFIER": "false",
        "NPM_CONFIG_LOGS_MAX": "0",
    }, grants
