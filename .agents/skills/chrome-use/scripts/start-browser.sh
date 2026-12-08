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
Usage: start-browser.sh [options]

Start Chrome or Edge on a dedicated profile with a DevTools port.

Options:
  --browser chrome|edge        Browser to start
                               (default: BROWSER in start-browser.env, else the system default)
  --mode auto|window|headless  How to run the browser (default: auto)
                                 auto      keep the mode of the browser already running on the
                                           profile; else window if DISPLAY or WAYLAND_DISPLAY is
                                           set, else headless
                                 window    normal window
                                 headless  no window; viewport is the largest landscape screen
                                           (xrandr), else 1920x1080
  --port N                     DevTools port (default: 9222)
  --profile-dir DIR            Profile directory
                               (default: ~/.cache/chrome-devtools-mcp/{chrome,msedge}-profile)
  --executable PATH            Browser executable (default: detected)
  -h, --help                   Show this help

Defaults for options can be set in start-browser.env as BROWSER, MODE, PORT,
PROFILE_DIR and EXECUTABLE (see start-browser.example.env). Command-line
options override them.

A browser already running on the profile is reused when its mode matches;
otherwise it is closed with SIGTERM and started again in the requested mode.

Output:
  stdout  the port the browser serves (it can differ from --port when the
          profile's browser already runs on another port) and the
          chrome-devtools command that attaches to it
  stderr  the reason, on failure

Exit status:
  0  the browser is running with a DevTools port
  1  failure: another process holds the port, the profile runs without a
     fixed DevTools port, or the browser cannot be found or started
EOF
}

browser="" mode="" port="" profile_dir="" executable=""

while (($#)); do
    case $1 in
    -h | --help) usage; exit 0 ;;
    --browser | --mode | --port | --profile-dir | --executable)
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
        MODE) name=mode ;;
        PORT) name=port ;;
        PROFILE_DIR) name=profile_dir ;;
        EXECUTABLE) name=executable ;;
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
    0) die "Neither Chrome nor Edge is installed. Install a browser (see references/install-browser.md) or pass --executable." ;;
    1) echo "${installed[0]}" ;;
    *) die "Chrome and Edge are both installed and neither is the system default. Set the default (xdg-settings set default-web-browser <name>.desktop), pass --browser, or copy start-browser.example.env to $defaults_path and set BROWSER there." ;;
    esac
}

load_defaults
mode=${mode:-auto}
port=${port:-9222}

[[ $port =~ ^[0-9]+$ ]] && ((port >= 1 && port <= 65535)) || die "--port must be an integer from 1 to 65535."
mode=${mode,,}
case $mode in
auto | window | headless) ;;
*) die "--mode must be auto, window, or headless." ;;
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
    executable=$(find_installed "$browser") || die "$browser_label executable not found. Install it (see references/install-browser.md) or pass --executable."
fi
[[ -x $executable ]] || die "$executable is not an executable file."

profile_dir=$(realpath -m -- "${profile_dir:-$HOME/.cache/chrome-devtools-mcp/$profile_name}")
mkdir -p -- "$profile_dir"

has_screen() {
    [[ -n ${DISPLAY:-}${WAYLAND_DISPLAY:-} ]]
}

# "W,H" of the largest landscape screen (a landscape screen beats a larger portrait one); 1920,1080 without a screen
headless_window_size() {
    local size=""
    if has_screen && command -v xrandr >/dev/null; then
        size=$(xrandr --query 2>/dev/null | awk '
            / connected/ {
                for (i = 1; i <= NF; i++) {
                    if ($i !~ /^[0-9]+x[0-9]+\+[0-9]+\+[0-9]+$/) continue
                    split($i, d, /[x+]/)
                    landscape = (d[1] >= d[2]); area = d[1] * d[2]
                    if (landscape > best_landscape || (landscape == best_landscape && area > best_area)) {
                        best_landscape = landscape; best_area = area; w = d[1]; h = d[2]
                    }
                }
            }
            END { if (best_area) printf "%d,%d", (w > h ? w : h), (w > h ? h : w) }') || true
    fi
    echo "${size:-1920,1080}"
}

devtools_ready() {
    curl --noproxy '*' -fs --max-time 2 -o /dev/null "http://127.0.0.1:$1/json/version"
}

# $1: port. $2: optional pid of the browser just launched, so a crash fails fast instead of waiting out the timeout
wait_for_devtools() {
    local deadline=$((SECONDS + 30))
    until devtools_ready "$1"; do
        ((SECONDS < deadline)) || die "The browser did not serve DevTools on port $1 within 30 seconds."
        [[ -z ${2:-} ]] || kill -0 "$2" 2>/dev/null || die "The browser exited before serving DevTools on port $1."
        sleep 0.5
    done
}

# The profile's browser process, whatever port it serves: a second browser started on a profile in use only hands off to the first.
# Sets running_pid, running_mode and running_port (empty without a fixed port); returns 1 when the profile is not running.
find_running_profile() {
    local cmdline cmd
    running_pid="" running_mode="" running_port=""
    for cmdline in /proc/[0-9]*/cmdline; do
        # Chrome rewrites its own argv into one space-separated string, so arguments are matched as space-delimited
        # words; the delimiting spaces also stop a profile directory that merely shares a prefix from matching.
        cmd=" $({ tr '\0' ' ' <"$cmdline"; } 2>/dev/null)" || true
        [[ $cmd == *" --user-data-dir=$profile_dir "* || $cmd == *" --user-data-dir=$profile_dir/ "* ]] || continue
        [[ $cmd != *" --type="* ]] || continue
        running_pid=${cmdline#/proc/}
        running_pid=${running_pid%/cmdline}
        [[ $cmd =~ [[:space:]]--headless([[:space:]=]) ]] && running_mode=headless || running_mode=window
        [[ $cmd =~ [[:space:]]--remote-debugging-port=([1-9][0-9]*)[[:space:]] ]] && running_port=${BASH_REMATCH[1]}
        return 0
    done
    running_pid="" running_mode="" running_port=""
    return 1
}

resolve_mode() {
    if [[ $mode != auto ]]; then
        echo "$mode"
    elif [[ -n $running_pid ]]; then
        echo "$running_mode"
    elif has_screen; then
        echo window
    else
        echo headless
    fi
}

# Dies when the port is held by anything other than the running profile's own browser, which is about to be closed
assert_port_available() {
    [[ -n $(ss -Hltn "sport = :$port") ]] || return 0
    local holder
    holder=$(ss -Hltnp "sport = :$port" | grep -o 'pid=[0-9]*' | head -n1 | cut -d= -f2 || true)
    [[ -n $running_pid && $holder == "$running_pid" ]] && return 0
    die "Port $port is held by another process or browser profile. Choose another --port."
}

stop_running_profile() {
    local pid=$running_pid deadline=$((SECONDS + 30))
    kill -TERM "$pid"
    while find_running_profile; do
        ((SECONDS < deadline)) || die "$browser_label (PID $pid) did not exit within 30 seconds of a graceful close request."
        sleep 0.5
    done
}

# $1: window or headless
start_profile() {
    local -a args=("--remote-debugging-port=$port" "--user-data-dir=$profile_dir")
    [[ $1 != headless ]] || args+=(--headless=new "--window-size=$(headless_window_size)")
    setsid nohup "$executable" "${args[@]}" >/dev/null 2>&1 &
    launched_pid=$!
}

# $1: port. $2: window or headless
report() {
    echo "$browser_label is serving DevTools on port $1 for $profile_dir ($2)"
    echo "Next: chrome-devtools start --browserUrl http://127.0.0.1:$1"
}

find_running_profile || true
[[ -z $running_pid || -n $running_port ]] ||
    die "$browser_label is already running on $profile_dir without a fixed DevTools port, so it can be neither reused nor closed gracefully. Close it and run this launcher again."

resolved_mode=$(resolve_mode)
if [[ $running_mode == "$resolved_mode" ]]; then
    wait_for_devtools "$running_port"
    report "$running_port" "$resolved_mode"
    exit 0
fi

assert_port_available
[[ -z $running_pid ]] || stop_running_profile
start_profile "$resolved_mode"
wait_for_devtools "$port" "$launched_pid"
report "$port" "$resolved_mode"
