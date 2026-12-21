#!/bin/bash
# Shell completion through argcomplete: asks openjail for completions the way the shell does (argcomplete's
# environment protocol), plus the "argcomplete not installed" case. Offline; the container-name case needs an engine
# with an openjail container running and is skipped otherwise.
# usage: tests/completion.sh   (exit 1 on any failure)
set -u
here=$(cd "$(dirname "$0")" && pwd)
oj="$here/../openjail"
python3 -c "import argcomplete" 2>/dev/null || { echo "SKIP  argcomplete not installed (pip install argcomplete)"; exit 0; }
pass=0 fail=0
tmp=$(mktemp -d) && mkdir -p "$tmp/projA" "$tmp/projB" && touch "$tmp/images.tar.gz"
trap 'rm -rf "$tmp"' EXIT
printf '[models.qwen38]\nfile = "a.gguf"\n[models.small]\nfile = "b.gguf"\n[instances.big]\nmodels = ["qwen38"]\nport = 1\n[instances.small]\nmodels = ["small"]\nport = 2\n' > "$tmp/llm.toml"

# what openjail offers for a command line (completing its last word)
comp() {
    : > "$tmp/out"
    COMP_LINE="$1" COMP_POINT=${#1} _ARGCOMPLETE=1 _ARGCOMPLETE_IFS=$'\013' _ARGCOMPLETE_SUPPRESS_SPACE=1 \
        _ARGCOMPLETE_STDOUT_FILENAME="$tmp/out" OPENJAIL_LLM_CONFIG="$tmp/llm.toml" "$oj" 8>/dev/null 9>/dev/null
    tr '\013' '\n' < "$tmp/out" | sed 's/ $//; /^$/d' | sort | tr '\n' ' ' | sed 's/ $//'
}
# t LINE EXPECTED   (EXPECTED: sorted replies, space-separated; "*" = at least one)
t() {
    got=$(comp "$1")
    if [ "$2" = "*" ] && [ -n "$got" ] || [ "$got" = "$2" ]; then pass=$((pass + 1))
    else fail=$((fail + 1)); echo "FAIL  [$1] expected [$2], got [$got]"; fi
}

t "openjail ser" "serve"
t "openjail --net " "containers host internet lan"          # the bare rules of --net / --net-only
t "openjail --net-only " "containers host internet lan none"
t "openjail --net-only n" "none"
t "openjail --net l" "lan"
t "openjail re" "reload reload-opencode"
t "openjail llm u" "unload up"
t "openjail llm build --backend " "cpu cuda rocm"
t "openjail build --claude-channel " "latest stable"
t "openjail --gpu amd ser" "serve"
t "openjail -C $tmp/proj" "$tmp/projA/ $tmp/projB/"
t "openjail plugin " "add"
t "openjail info --s" "--sizes"
t "openjail import $tmp/ima" "$tmp/images.tar.gz"
t "openjail llm load " "default qwen38 small"            # model names from llm.toml
t "openjail llm bench q" "qwen38"
t "openjail llm load --instance " "big small"   # instance names from llm.toml
t "openjail " "*"
names=$("$oj" list 2>/dev/null | awk 'NR > 1 {print $1}' | sort | tr '\n' ' ' | sed 's/ $//')
if [ -n "$names" ]; then t "openjail stop " "$names"; else echo "SKIP  container names (no openjail container running)"; fi

# without argcomplete: normal runs are unaffected, and completion requests produce nothing
mkdir -p "$tmp/noac/argcomplete" && echo 'raise ImportError("hidden for the test")' > "$tmp/noac/argcomplete/__init__.py"
if PYTHONPATH="$tmp/noac" "$oj" --help >/dev/null 2>&1; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL  --help without argcomplete"; fi
: > "$tmp/out"
PYTHONPATH="$tmp/noac" COMP_LINE="openjail ser" COMP_POINT=12 _ARGCOMPLETE=1 _ARGCOMPLETE_STDOUT_FILENAME="$tmp/out" \
    "$oj" >/dev/null 2>&1
if [ ! -s "$tmp/out" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL  completion without argcomplete wrote something"; fi

echo "--- completion: $pass passed, $fail failed"
[ "$fail" = 0 ]
