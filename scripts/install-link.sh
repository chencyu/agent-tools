#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob dotglob

# Equivalent of install-link.ps1 for Linux/macOS.
# Creates symlinks for skills/agents/instructions into the selected profile target directories.

usage() {
    cat <<EOF
Usage: $(basename "$0") [-a AGENT] [-d AGENT_DIR_NAME] [-t TARGET_ROOT] [--list | --pick ITEMS]

Options:
  -a AGENT            Agent profile: agent | claude | codex | github | copilot (default: agent)
  -d AGENT_DIR_NAME   Override agent directory; Copilot skills remain in .agents
  -t TARGET_ROOT      Base directory for target folders (default: \$HOME)
  --list              Print the on/off state of every pickable entry; changes nothing
  --pick ITEMS        Switch only the listed entries, leaving the others as they are.
                      ITEMS is comma-separated KEY=on|off, e.g. skills/chrome-use=on,agents/foo=off
                      KEY is agents/<name>, instructions/<name> or skills/<name>
  -h                  Show this help message

Without --list and --pick, every entry under .agents is linked, including names
that --list and --pick do not cover.
EOF
}

# getopts has no long options, so --list and --pick are rewritten to -l and -p
args=()
for arg in "$@"; do
    case "$arg" in
        --list) args+=(-l) ;;
        --pick) args+=(-p) ;;
        --pick=*) args+=(-p "${arg#--pick=}") ;;
        *) args+=("$arg") ;;
    esac
done
set -- ${args[@]+"${args[@]}"}

AGENT="agent"
AGENT_DIR_NAME=""
TARGET_ROOT="$HOME"
LIST=0
PICK_GIVEN=0
PICK=""

while getopts ":a:d:t:hlp:" opt; do
    case "$opt" in
        a) AGENT="$OPTARG" ;;
        d) AGENT_DIR_NAME="$OPTARG" ;;
        t) TARGET_ROOT="$OPTARG" ;;
        l) LIST=1 ;;
        p) PICK_GIVEN=1; PICK="$OPTARG" ;;
        h) usage; exit 0 ;;
        \?) echo "Invalid option: -$OPTARG" >&2; usage; exit 1 ;;
        :) echo "Option -$OPTARG requires an argument." >&2; usage; exit 1 ;;
    esac
done

if [ "$LIST" = 1 ] && [ "$PICK_GIVEN" = 1 ]; then
    echo "--list and --pick cannot be used together." >&2
    usage
    exit 1
fi

case "$AGENT" in
    agent|claude|codex|github|copilot) ;;
    *) echo "Invalid agent: $AGENT" >&2; usage; exit 1 ;;
esac

if [ -n "$AGENT_DIR_NAME" ]; then
    case "$AGENT_DIR_NAME" in
        .agents|.claude|.codex|.github|.copilot) ;;
        *) echo "Invalid agent dir name: $AGENT_DIR_NAME" >&2; usage; exit 1 ;;
    esac
fi

if [ -z "$TARGET_ROOT" ]; then
    echo "TARGET_ROOT must not be empty." >&2
    usage
    exit 1
fi
case "$TARGET_ROOT" in
    /*) ;;
    *) TARGET_ROOT="$PWD/$TARGET_ROOT" ;;
esac
while [ "$TARGET_ROOT" != "/" ] && [ "${TARGET_ROOT%/}" != "$TARGET_ROOT" ]; do
    TARGET_ROOT="${TARGET_ROOT%/}"
done
if { [ -e "$TARGET_ROOT" ] || [ -L "$TARGET_ROOT" ]; } && [ ! -d "$TARGET_ROOT" ]; then
    echo "TARGET_ROOT exists and is not a directory: $TARGET_ROOT" >&2
    exit 1
fi

resolve_profile() {
    local default_agent_dir

    case "$AGENT" in
        agent|codex) default_agent_dir=".agents" ;;
        claude) default_agent_dir=".claude" ;;
        github) default_agent_dir=".github" ;;
        copilot) default_agent_dir=".copilot" ;;
    esac

    agent_dir_name="${AGENT_DIR_NAME:-$default_agent_dir}"
    skills_target_dir="$agent_dir_name/skills"
    agents_target_dir="$agent_dir_name/agents"
    instructions_target_dir="$agent_dir_name/instructions"

    case "$AGENT" in
        claude) instructions_target_dir="$agent_dir_name/rules" ;;
        copilot) skills_target_dir=".agents/skills" ;;
    esac
}

resolve_profile

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
SOURCE_DIR="$REPO_DIR/.agents"

remove_dangling_links() {
    local source_dir="$1"
    local target_dir="$2"
    [ -d "$target_dir" ] || return 0

    local link_path link_target
    for link_path in "$target_dir"/*; do
        [ -L "$link_path" ] || continue
        link_target="$(readlink "$link_path")"
        case "$link_target" in
            "$source_dir"/*)
                if [ ! -e "$link_target" ]; then
                    printf '\033[33mRemoving dangling symlink: %s -> %s\033[0m\n' "$link_path" "$link_target"
                    rm "$link_path"
                fi
                ;;
        esac
    done
}

NL=$'\n'

# Prints on | off | blocked; blocked is a path that exists but is not a link to the entry
link_state() {
    local link_path="$1"
    local entry="$2"
    if [ -L "$link_path" ] && [ "$(readlink "$link_path")" = "$entry" ]; then
        echo on
    elif [ -e "$link_path" ] || [ -L "$link_path" ]; then
        echo blocked
    else
        echo off
    fi
}

warn_blocked() {
    printf '\033[33mSkipped, path exists and is not a link to %s: %s\033[0m\n' "$2" "$1" >&2
}

link_entry() {
    local link_path="$1"
    local entry="$2"
    case "$(link_state "$link_path" "$entry")" in
        on) printf '\033[33mAlready linked: %s\033[0m\n' "$link_path" ;;
        blocked) warn_blocked "$link_path" "$entry" ;;
        off)
            echo "Creating symlink: $link_path -> $entry"
            ln -s "$entry" "$link_path"
            ;;
    esac
}

unlink_entry() {
    local link_path="$1"
    local entry="$2"
    case "$(link_state "$link_path" "$entry")" in
        off) printf '\033[33mNot linked: %s\033[0m\n' "$link_path" ;;
        blocked) warn_blocked "$link_path" "$entry" ;;
        on)
            echo "Removing symlink: $link_path"
            rm "$link_path"
            ;;
    esac
}

add_agent_entries() {
    local source_dir="$1"
    local target_dir="$2"
    [ -d "$source_dir" ] || return 0

    mkdir -p "$target_dir"

    local entry
    for entry in "$source_dir"/*; do
        link_entry "$target_dir/$(basename "$entry")" "$entry"
    done
}

install_agent_entries() {
    local source_dir="$1"
    local target_dir="$2"

    # Removing first frees names that a moved entry's new link would otherwise collide with.
    remove_dangling_links "$source_dir" "$target_dir"
    add_agent_entries "$source_dir" "$target_dir"
}

kind_suffix() {
    case "$1" in
        agents) echo ".agent.md" ;;
        instructions) echo ".instructions.md" ;;
        skills) echo "" ;;
    esac
}

kind_target_dir() {
    case "$1" in
        agents) echo "$TARGET_ROOT/$agents_target_dir" ;;
        instructions) echo "$TARGET_ROOT/$instructions_target_dir" ;;
        skills) echo "$TARGET_ROOT/$skills_target_dir" ;;
    esac
}

# Prints "<kind>/<name>" for every pickable source entry, ordered by key
list_pickable() {
    local kind suffix entry name
    for kind in agents instructions skills; do
        suffix="$(kind_suffix "$kind")"
        for entry in "$SOURCE_DIR/$kind"/*; do
            if [ "$kind" = skills ]; then
                [ -d "$entry" ] || continue
            else
                [ -f "$entry" ] || continue
            fi
            name="$(basename "$entry")"
            case "$name" in
                *"$suffix") ;;
                *) continue ;;
            esac
            [ "${#name}" -gt "${#suffix}" ] || continue
            echo "$kind/${name%"$suffix"}"
        done
    done
}

# Sets item_entry and item_link_path for a "<kind>/<name>" key
locate_item() {
    local kind="${1%%/*}"
    local file="${1#*/}$(kind_suffix "$kind")"
    item_entry="$SOURCE_DIR/$kind/$file"
    item_link_path="$(kind_target_dir "$kind")/$file"
}

# Newline-delimited "key=value" lines, starting with a newline so each key can be matched whole
PICK_MAP="$NL"

parse_pick() {
    [ -n "$PICK" ] || return 0
    case ",$PICK," in
        *,,*) echo "Invalid --pick, empty item: $PICK" >&2; exit 1 ;;
    esac

    local pickable="$NL$(list_pickable)$NL"
    local items item key value
    IFS=',' read -r -a items <<< "$PICK"
    for item in "${items[@]}"; do
        case "$item" in
            *=*) ;;
            *) echo "Invalid --pick item, expected KEY=on|off: $item" >&2; exit 1 ;;
        esac
        key="${item%=*}"
        value="${item##*=}"
        case "$pickable" in
            *"$NL$key$NL"*) ;;
            *) echo "Unknown key in --pick: $key" >&2; exit 1 ;;
        esac
        case "$value" in
            on|off) ;;
            *) echo "Invalid value for $key in --pick: $value (expected on or off)" >&2; exit 1 ;;
        esac
        case "$PICK_MAP" in
            *"$NL$key="*) echo "Duplicate key in --pick: $key" >&2; exit 1 ;;
        esac
        PICK_MAP="$PICK_MAP$key=$value$NL"
    done
}

# Prints the picked value for a key, or nothing when the key was not picked
picked_value() {
    local needle="$NL$1="
    case "$PICK_MAP" in
        *"$needle"*)
            local rest=${PICK_MAP#*"$needle"}
            echo "${rest%%"$NL"*}"
            ;;
    esac
}

list_items() {
    local key
    while IFS= read -r key; do
        locate_item "$key"
        case "$(link_state "$item_link_path" "$item_entry")" in
            on) echo "$key: on" ;;
            off) echo "$key: off" ;;
            blocked) echo "$key: off (attention: $item_link_path exists and is not a link to $item_entry)" ;;
        esac
    done < <(list_pickable)
}

pick_items() {
    local key desired
    while IFS= read -r key; do
        desired="$(picked_value "$key")"
        [ -n "$desired" ] || continue
        locate_item "$key"
        if [ "$desired" = on ]; then
            mkdir -p "$(dirname "$item_link_path")"
            link_entry "$item_link_path" "$item_entry"
        else
            unlink_entry "$item_link_path" "$item_entry"
        fi
    done < <(list_pickable)
}

if [ "$LIST" = 1 ]; then
    list_items
elif [ "$PICK_GIVEN" = 1 ]; then
    # Validating everything first keeps a bad key from leaving the pick half applied
    parse_pick
    pick_items
else
    install_agent_entries "$SOURCE_DIR/skills" "$TARGET_ROOT/$skills_target_dir"
    install_agent_entries "$SOURCE_DIR/agents" "$TARGET_ROOT/$agents_target_dir"
    install_agent_entries "$SOURCE_DIR/instructions" "$TARGET_ROOT/$instructions_target_dir"
fi
