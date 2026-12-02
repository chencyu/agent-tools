#!/usr/bin/env bash
# Linux counterpart of start-browser.ps1: starts Chrome or Edge with a dedicated profile and DevTools port.
set -euo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
defaults_path="$script_dir/start-browser.env"

die() {
    echo "$*" >&2
    exit 1
}

usage() {
    cat <<'EOF'
Usage: start-browser.sh [--browser chrome|edge] [--port N] [--profile-dir DIR] [--executable PATH]
                        [--headless auto|on|off]

Each option can also be set in start-browser.env (BROWSER, PORT, PROFILE_DIR, EXECUTABLE, HEADLESS);
options given on the command line win.
EOF
}

browser="" port="" profile_dir="" executable="" headless=""

while (($#)); do
    case $1 in
    -h | --help) usage; exit 0 ;;
    --browser | --port | --profile-dir | --executable | --headless)
        (($# >= 2)) || die "$1 needs a value."
        name=${1#--}
        printf -v "${name//-/_}" %s "$2"
        shift 2
        ;;
    *) die "Unknown option '$1'. See --help." ;;
    esac
done

load_defaults() {
    [[ -f $defaults_path ]] || return 0
    local line key value name
    while IFS= read -r line || [[ -n $line ]]; do
        line=${line#"${line%%[![:space:]]*}"}
        [[ -z $line || $line == '#'* ]] && continue
        key=${line%%=*}
        value=${line#*=}
        value=${value%"${value##*[![:space:]]}"}
        value=${value#[\"\']}
        value=${value%[\"\']}
        case $key in
        BROWSER) name=browser ;;
        PORT) name=port ;;
        PROFILE_DIR) name=profile_dir ;;
        EXECUTABLE) name=executable ;;
        HEADLESS) name=headless ;;
        *) die "$defaults_path sets '$key', which is not a launcher setting." ;;
        esac
        # Command-line options already bound the variable, so only fill the gaps
        [[ -n ${!name} ]] || printf -v "$name" %s "$value"
    done <"$defaults_path"
}

executable_names() {
    case $1 in
    chrome) echo google-chrome-stable google-chrome ;;
    edge) echo microsoft-edge-stable microsoft-edge ;;
    esac
}

find_installed() {
    local name path
    for name in $(executable_names "$1"); do
        path=$(command -v "$name" 2>/dev/null) && { echo "$path"; return 0; }
    done
    return 1
}

system_default_browser() {
    command -v xdg-settings >/dev/null || return 0
    case $(xdg-settings get default-web-browser 2>/dev/null || true) in
    google-chrome*.desktop) echo chrome ;;
    microsoft-edge*.desktop) echo edge ;;
    esac
}

select_browser() {
    local default candidate
    local -a installed=()

    default=$(system_default_browser)
    if [[ -n $default ]] && find_installed "$default" >/dev/null; then
        echo "$default"
        return
    fi
    for candidate in chrome edge; do
        find_installed "$candidate" >/dev/null && installed+=("$candidate")
    done
    case ${#installed[@]} in
    0) die "Neither Chrome nor Edge is installed. Install one (see references/setup.md) or pass --executable." ;;
    1) echo "${installed[0]}" ;;
    *) die "Chrome and Edge are both installed and neither is the system default. Set the default (xdg-settings set default-web-browser <name>.desktop), pass --browser, or set BROWSER in $defaults_path." ;;
    esac
}

is_headless_session() {
    [[ -z ${DISPLAY:-}${WAYLAND_DISPLAY:-} ]]
}

load_defaults
port=${port:-9222}
headless=${headless:-auto}

[[ $port =~ ^[0-9]+$ ]] && ((port >= 1 && port <= 65535)) || die "--port must be an integer from 1 to 65535."
case $headless in
auto | on | off) ;;
*) die "--headless must be auto, on, or off." ;;
esac

if [[ -z $browser ]]; then
    if [[ -n $executable ]]; then
        [[ ${executable##*/} == *edge* ]] && browser=edge || browser=chrome
    else
        browser=$(select_browser)
    fi
fi
browser=${browser,,}
case $browser in
chrome) browser_label=Chrome profile_name=chrome-profile ;;
edge) browser_label=Edge profile_name=msedge-profile ;;
*) die "--browser must be chrome or edge." ;;
esac

if [[ -z $executable ]]; then
    executable=$(find_installed "$browser") || die "$browser_label executable not found. Install it (see references/setup.md) or pass --executable."
fi
[[ -x $executable ]] || die "$executable is not an executable file."

profile_dir=$(realpath -m -- "${profile_dir:-$HOME/.cache/chrome-devtools-mcp/$profile_name}")
mkdir -p -- "$profile_dir"

devtools_ready() {
    curl --noproxy '*' -fs --max-time 2 -o /dev/null "http://127.0.0.1:$port/json/version"
}

# $1: optional pid of the browser just launched, so a crash fails fast instead of waiting out the timeout
wait_for_devtools() {
    local deadline=$((SECONDS + 30))
    until devtools_ready; do
        ((SECONDS < deadline)) || die "The browser did not serve DevTools on port $port within 30 seconds."
        [[ -z ${1:-} ]] || kill -0 "$1" 2>/dev/null || die "The browser exited before serving DevTools on port $port."
        sleep 0.5
    done
}

listener_serves_profile() {
    local pid
    pid=$(ss -Hltnp "sport = :$port" | grep -o 'pid=[0-9]*' | head -n1 | cut -d= -f2 || true)
    [[ -n $pid ]] || return 1
    # Arguments are NUL-separated, so the trailing space after the directory also pins its end
    [[ $(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null) == *"--user-data-dir=$profile_dir "* ]]
}

if [[ -n $(ss -Hltn "sport = :$port") ]]; then
    listener_serves_profile || die "Port $port is held by another process or browser profile. Choose another --port and use the same port for the CLI connection."
    wait_for_devtools
    echo "$browser_label is already serving DevTools on port $port for $profile_dir"
    exit 0
fi

args=("--remote-debugging-port=$port" "--user-data-dir=$profile_dir")
mode=""
if [[ $headless == on ]] || { [[ $headless == auto ]] && is_headless_session; }; then
    args+=(--headless=new)
    mode=" (headless: no visible window or sign-in UI)"
fi

setsid nohup "$executable" "${args[@]}" >/dev/null 2>&1 &
wait_for_devtools $!

echo "$browser_label is serving DevTools on port $port for $profile_dir$mode"
echo "Next: chrome-devtools start --browserUrl http://127.0.0.1:$port"
