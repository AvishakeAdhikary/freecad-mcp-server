#!/bin/sh
# FreeCAD MCP server installer for Linux, macOS and WSL.
#
#   curl -LsSf https://raw.githubusercontent.com/AvishakeAdhikary/freecad-mcp-server/main/scripts/install.sh | sh
#
# FreeCAD runs on Linux and macOS, so the server is installed next to it. Without a
# FreeCAD, plan authoring, inspect_cad_plan, describe_cad_ops, skills and dry runs work.
#
# WSL without a Linux FreeCAD: installs the Windows server too (through powershell.exe and
# install.ps1) and registers the MCP clients inside WSL with the Windows executable, so a
# Linux-side agent drives FreeCAD on the host over WSL interop.
#
# Environment (all optional):
#   FREECAD_MCP_HOME         install directory (default: ${XDG_DATA_HOME:-~/.local/share}/freecad-mcp/server)
#   FREECAD_MCP_REF          branch or tag to install (default: main)
#   FREECAD_MCP_SOURCE       local checkout to copy instead of downloading (CI)
#   FREECAD_MCP_SCOPE        global | project | local   (skips the question)
#   FREECAD_MCP_CLIENTS      comma list, 'all' or 'detected'
#   FREECAD_MCP_PROJECT_DIR  project directory for project/local scope
#   FREECAD_MCP_YES          1 = never prompt; use defaults
#   FREECAD_MCP_NO_REGISTER  1 = install only; do not register clients
#   FREECAD_MCP_NO_ADDON     1 = do not put the add-on into FreeCAD
#   FREECAD_MCP_WSL_BRIDGE   on WSL: 1 = use the Windows FreeCAD, 0 = never
#                            (default: only when no Linux FreeCAD is found)

set -eu

REPO="https://github.com/AvishakeAdhikary/freecad-mcp-server"
REF="${FREECAD_MCP_REF:-main}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
TARGET="${FREECAD_MCP_HOME:-$DATA_HOME/freecad-mcp/server}"

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}
has() { command -v "$1" >/dev/null 2>&1; }

download() { # url -> stdout
    if has curl; then
        curl -LsSf "$1"
    elif has wget; then
        wget -qO- "$1"
    else
        die "curl or wget is required"
    fi
}

is_wsl() {
    [ -n "${WSL_DISTRO_NAME:-}" ] && return 0
    [ -r /proc/version ] && grep -qi microsoft /proc/version
}

# Whether this system has its own FreeCAD (the server looks in more places than this).
has_freecad() {
    [ -n "${FREECAD_MCP_EXE:-}" ] && return 0
    for name in freecad FreeCAD freecadcmd FreeCADCmd; do
        has "$name" && return 0
    done
    [ -d /Applications/FreeCAD.app ]
}

use_wsl_bridge() {
    is_wsl || return 1
    case "${FREECAD_MCP_WSL_BRIDGE:-auto}" in
        0) return 1 ;;
        1) return 0 ;;
        *) ! has_freecad ;;
    esac
}

# Whether prompts can be read from the terminal even when this script is piped.
have_tty() {
    [ "${FREECAD_MCP_YES:-0}" = "1" ] && return 1
    (: </dev/tty) 2>/dev/null
}

ensure_uv() {
    has uv && return 0
    say "Installing uv (https://astral.sh/uv) ..."
    download https://astral.sh/uv/install.sh | sh
    for dir in "$HOME/.local/bin" "$HOME/.cargo/bin"; do
        if [ -d "$dir" ]; then
            PATH="$dir:$PATH"
        fi
    done
    export PATH
    has uv || die "uv was installed but is not on PATH; open a new shell and re-run this installer"
}

# Copy a source tree into $TARGET, keeping an existing .venv.
copy_tree() {
    mkdir -p "$TARGET"
    find "$TARGET" -mindepth 1 -maxdepth 1 ! -name .venv -exec rm -rf {} +
    (cd "$1" && tar --exclude=./.git --exclude=./.venv --exclude='*/__pycache__' -cf - .) |
        (cd "$TARGET" && tar -xf -)
}

fetch() {
    mkdir -p "$(dirname "$TARGET")"
    if [ -n "${FREECAD_MCP_SOURCE:-}" ]; then
        say "Copying $FREECAD_MCP_SOURCE ..."
        copy_tree "$FREECAD_MCP_SOURCE"
    elif has git; then
        if [ -d "$TARGET/.git" ]; then
            say "Updating $TARGET ($REF) ..."
            git -C "$TARGET" fetch --quiet --depth 1 origin "$REF"
            git -C "$TARGET" checkout --quiet --force FETCH_HEAD
        else
            [ -e "$TARGET" ] && die "$TARGET exists but is not a git checkout; remove it or set FREECAD_MCP_HOME"
            say "Cloning $REPO ($REF) ..."
            git clone --quiet --depth 1 --branch "$REF" "$REPO.git" "$TARGET"
        fi
    else
        tmp=$(mktemp -d)
        say "Downloading $REPO ($REF) ..."
        download "$REPO/archive/$REF.tar.gz" | tar -xzf - -C "$tmp"
        set -- "$tmp"/*/
        copy_tree "$1"
        rm -rf "$tmp"
    fi
}

# Run the Windows installer on the host; print the Windows executable as a WSL path.
wsl_bridge() {
    has powershell.exe || return 1
    has wslpath || return 1
    script=$(wslpath -w "$TARGET/scripts/install.ps1")
    say "Installing the Windows server on the host (powershell.exe) ..." >&2
    # Pass the answers through to Windows; /p converts paths between the two systems.
    WSLENV="${WSLENV:+$WSLENV:}FREECAD_MCP_REF:FREECAD_MCP_SCOPE:FREECAD_MCP_CLIENTS:FREECAD_MCP_YES:FREECAD_MCP_NO_ADDON:FREECAD_MCP_PROJECT_DIR/p:FREECAD_MCP_SOURCE/p"
    export WSLENV
    if have_tty; then
        powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$script" </dev/tty >&2
    else
        powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$script" >&2
    fi
    # shellcheck disable=SC2016 # PowerShell variables, expanded by powershell.exe
    win_home=$(powershell.exe -NoProfile -Command \
        '$h = $env:FREECAD_MCP_HOME; if (-not $h) { $h = Join-Path $env:LOCALAPPDATA "freecad-mcp\server" }; $h' |
        tr -d '\r')
    exe=$(wslpath -u "$win_home\\.venv\\Scripts\\freecad-mcp.exe")
    [ -f "$exe" ] || return 1
    printf '%s\n' "$exe"
}

register() {
    if [ "${FREECAD_MCP_NO_REGISTER:-0}" = "1" ]; then
        say "Installed. Register later with: uv run --project \"$TARGET\" freecad-mcp install"
        return 0
    fi
    set -- install
    [ "${FREECAD_MCP_NO_ADDON:-0}" = "1" ] && set -- "$@" --no-addon
    if have_tty; then
        uv run --quiet --no-sync --project "$TARGET" freecad-mcp "$@" </dev/tty
    else
        uv run --quiet --no-sync --project "$TARGET" freecad-mcp "$@"
    fi
}

main() {
    say "FreeCAD MCP server installer"
    say "  install directory: $TARGET"
    ensure_uv
    fetch
    say "Syncing the environment (uv sync) ..."
    uv sync --quiet --locked --no-dev --project "$TARGET"

    if use_wsl_bridge; then
        if exe=$(wsl_bridge); then
            say "Registering MCP clients inside WSL with the Windows server: $exe"
            FREECAD_MCP_COMMAND="$exe"
            FREECAD_MCP_NO_ADDON=1 # the Windows installer has put it into the Windows FreeCAD
            export FREECAD_MCP_COMMAND FREECAD_MCP_NO_ADDON
        else
            warn "Windows install through powershell.exe failed; continuing without FreeCAD."
        fi
    else
        case "$(uname -s)" in
            MINGW* | MSYS* | CYGWIN*)
                warn "On Windows, prefer scripts/install.ps1; continuing with this shell's environment." ;;
            *)
                has_freecad ||
                    warn "FreeCAD was not found. Plans, skills and dry runs work without it; install FreeCAD 1.0+, or set FREECAD_MCP_EXE to it, for the rest." ;;
        esac
    fi
    register
}

main "$@"
