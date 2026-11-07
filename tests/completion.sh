#!/bin/bash
# Checks the bash completion script that `openjail completion bash` prints. Offline, no container engine needed.
# usage: tests/completion.sh   (exit 1 on any failure)
set -u
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck disable=SC1090
source <("$here/../openjail" completion bash) || { echo "FAIL  the script does not load"; exit 1; }
pass=0 fail=0
tmp=$(mktemp -d) && mkdir -p "$tmp/projA" "$tmp/projB" && touch "$tmp/images.tar.gz"
trap 'rm -rf "$tmp"' EXIT

# t "words typed, the last one being completed" "expected replies (sorted, space-separated; * = at least one)"
t() {
    read -r -a COMP_WORDS <<< "$1"
    case "$1" in *" ") COMP_WORDS+=("");; esac
    COMP_CWORD=$((${#COMP_WORDS[@]} - 1))
    COMPREPLY=()
    _openjail
    got=$(printf '%s\n' "${COMPREPLY[@]}" | sed '/^$/d' | sort | tr '\n' ' ' | sed 's/ $//')
    if [ "$2" = "*" ] && [ -n "$got" ] || [ "$got" = "$2" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1)); echo "FAIL  [$1] expected [$2], got [$got]"
    fi
}

t "openjail ser" "serve"
t "openjail re" "reload reload-opencode"
t "openjail llm u" "unload up"
t "openjail llm build --backend " "cpu cuda rocm"
t "openjail llm build --rocm-runtime t" "trim"
t "openjail build --claude-channel " "latest stable"
t "openjail build --cl" "--claude --claude-channel --claude-version"
t "openjail --gpu amd ser" "serve"                      # a global option with its value is skipped
t "openjail -C $tmp/proj" "$tmp/projA $tmp/projB"      # directories
t "openjail --dry-run llm st" "status"
t "openjail plugin " "add"
t "openjail completion " "bash zsh"
t "openjail info --" "--help --json --sizes"
t "openjail import $tmp/ima" "$tmp/images.tar.gz"       # file positional
t "openjail export -o $tmp/ima" "$tmp/images.tar.gz"    # file option
t "openjail exec ser" ""                                # everything after exec belongs to the command
t "openjail opencode --" ""
t "openjail logs -n 5 -" "*"                            # -n takes a value: still in `logs`
t "openjail " "*"
echo "--- completion: $pass passed, $fail failed"
[ "$fail" = 0 ]
