#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
build_venv="${project_root}/.venv-build"
build_root="${project_root}/build/nuitka-linux"
release_root="${project_root}/release/linux-x86_64"
runtime_lib_root="${build_root}/runtime-libs"
mode="onefile"

if [[ "${1:-}" == "--standalone" ]]; then
    mode="standalone"
elif [[ -n "${1:-}" ]]; then
    echo "Usage: scripts/build_linux.sh [--standalone]" >&2
    exit 2
fi

echo "[1/5] Preparing the isolated build environment"
if [[ ! -x "${build_venv}/bin/python" ]]; then
    python3 -m venv "${build_venv}"
fi
if ! "${build_venv}/bin/python" -c "import nuitka, PySide6, PIL, cryptography, pypdf, pytest, ordered_set, zstandard; from pypdf.xmp import XmpInformation; assert hasattr(XmpInformation, 'create')" 2>/dev/null; then
    "${build_venv}/bin/python" -m pip install --upgrade pip
    "${build_venv}/bin/python" -m pip install -r "${project_root}/requirements-build.txt" -r "${project_root}/requirements-dev.txt"
fi

if ! command -v patchelf >/dev/null 2>&1; then
    echo "patchelf is required. On Ubuntu/Debian: sudo apt install patchelf" >&2
    exit 1
fi

export PYTHONPATH="${project_root}/src${PYTHONPATH:+:${PYTHONPATH}}"
mkdir -p "${build_root}" "${release_root}" "${runtime_lib_root}"
find "${runtime_lib_root}" -mindepth 1 -maxdepth 1 -type f -delete

find_runtime_library() {
    local library_name="$1"
    local search_dir
    local resolved_path=""

    IFS=':' read -r -a search_dirs <<< "${LD_LIBRARY_PATH:-}"
    for search_dir in "${search_dirs[@]}"; do
        if [[ -n "${search_dir}" && -e "${search_dir}/${library_name}" ]]; then
            resolved_path="${search_dir}/${library_name}"
            break
        fi
    done

    if [[ -z "${resolved_path}" ]] && command -v ldconfig >/dev/null 2>&1; then
        resolved_path="$(ldconfig -p 2>/dev/null | awk -v name="${library_name}" '$1 == name { print $NF; exit }')"
    fi

    if [[ -n "${resolved_path}" && -e "${resolved_path}" ]]; then
        cp -L "${resolved_path}" "${runtime_lib_root}/${library_name}"
        return 0
    fi
    return 1
}

# PySide's manylinux wheel deliberately relies on the OS graphics dispatcher.
# Bundle it so even a minimal glibc desktop can start the portable executable.
if ! find_runtime_library "libEGL.so.1"; then
    echo "libEGL.so.1 is required for the build. On Ubuntu/Debian: sudo apt install libegl1" >&2
    exit 1
fi

# These XCB helpers are bundled when present. They are normally installed on a
# desktop build host and make the resulting binary work on lean X11 systems.
for optional_library in \
    libGLdispatch.so.0 \
    libxcb-cursor.so.0 \
    libxcb-icccm.so.4 \
    libxcb-image.so.0 \
    libxcb-keysyms.so.1 \
    libxcb-render-util.so.0 \
    libxcb-util.so.1 \
    libxcb-xkb.so.1 \
    libxkbcommon-x11.so.0; do
    find_runtime_library "${optional_library}" || true
done
export TWISTED_MIRROR_RUNTIME_LIBS="${runtime_lib_root}"

echo "[2/5] Running the source test suite"
"${build_venv}/bin/python" -m pytest -q "${project_root}/tests"

echo "[3/5] Compiling the ${mode} offline executable"
# Request only plug-in families present across supported PySide6 wheels. Nuitka
# adds available platform-specific integrations and imported QML modules.
"${build_venv}/bin/python" -m nuitka \
    "--mode=${mode}" \
    --assume-yes-for-downloads \
    --enable-plugin=pyside6 \
    --include-qt-plugins=platforms,platforminputcontexts,generic,imageformats,iconengines,multimedia,qml \
    --include-package=twisted_mirror \
    --include-package=pypdf \
    --include-package-data=twisted_mirror \
    --user-package-configuration-file="${project_root}/scripts/nuitka-linux-package.config.yml" \
    --nofollow-import-to=PySide6.Qt3D*,PySide6.QtCharts,PySide6.QtDataVisualization,PySide6.QtGraphs,PySide6.QtQuick3D*,PySide6.QtWebEngine*,PySide6.QtWebView \
    --noinclude-data-files=PySide6/Qt/qml/Qt3D/** \
    --noinclude-data-files=PySide6/Qt/qml/QtCharts/** \
    --noinclude-data-files=PySide6/Qt/qml/QtDataVisualization/** \
    --noinclude-data-files=PySide6/Qt/qml/QtGraphs/** \
    --noinclude-data-files=PySide6/Qt/qml/QtQuick3D/** \
    --noinclude-data-files=PySide6/Qt/qml/QtWebEngine/** \
    --noinclude-data-files=PySide6/Qt/qml/QtWebView/** \
    --output-dir="${build_root}" \
    --output-filename=TwistedMirror \
    --company-name="Twisted Mirror" \
    --product-name="Twisted Mirror" \
    --file-description="Twisted Mirror mixed-media capsule utility" \
    --product-version=1.0.0 \
    --file-version=1.0.0 \
    "${project_root}/run_twisted_mirror.py"

echo "[4/5] Smoke-testing the compiled application"
if [[ "${mode}" == "onefile" ]]; then
    built_binary="${build_root}/TwistedMirror"
else
    built_binary="${build_root}/run_twisted_mirror.dist/TwistedMirror"
fi
"${built_binary}" --cli --version
# The GUI also isolates --smoke-test internally. The build process keeps
# the per-user settings environment isolated as a second safeguard.
(
    smoke_config="$(mktemp -d)"
    trap 'rm -rf -- "${smoke_config}"' EXIT
    XDG_CONFIG_HOME="${smoke_config}" APPDATA="${smoke_config}" \
        QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software QT_MEDIA_BACKEND=ffmpeg \
        timeout 60s "${built_binary}" --smoke-test
)

echo "[5/5] Publishing the portable build"
if [[ "${mode}" == "onefile" ]]; then
    destination="${release_root}/TwistedMirror"
    cp -f "${built_binary}" "${destination}"
    chmod +x "${destination}"
    sha256sum "${destination}" > "${destination}.sha256"
    echo "Built: ${destination}"
else
    destination="${release_root}/TwistedMirror.dist"
    if [[ -d "${destination}" ]]; then
        # Preserve a previous portable settings file for explicit portable use
        # or migration. Do not copy stale settings from the build directory.
        find "${destination}" -mindepth 1 -maxdepth 1 ! -name settings.json -exec rm -rf -- {} +
    fi
    mkdir -p "${destination}"
    find "${build_root}/run_twisted_mirror.dist" -mindepth 1 -maxdepth 1 ! -name settings.json \
        -exec cp -a -- {} "${destination}/" \;
    sha256sum "${destination}/TwistedMirror" > "${destination}/TwistedMirror.sha256"
    echo "Built: ${destination}/TwistedMirror"
fi
echo "Build complete. The published executable runs offline and needs no Python installation."
