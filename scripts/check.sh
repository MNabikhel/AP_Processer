#!/bin/bash
# Whether this checkout is fit to hand back: ruff on the whole tree, the rules that check the whole tree, and the
# tests of every file that differs from main (committed on this branch, changed and not committed, new, or deleted).
# Picking the tests is scripts/check.py's job (with --rules and --since); this names the files for it.
#
#   bash scripts/check.sh          (from any folder; it asks nothing and reads no input)
#   bash scripts/check.sh --again  (also when these same files have passed already)
#
# The first run makes .venv and installs AP Coder with its test tools (".[dev,parallel]", by uv where it is there: 8 s
# in place of pip's 30), again when pyproject.toml changes. Main is the newer of origin/main and main, fetched when
# neither is here (with none, every test runs). A run that passed is remembered: until a file, main, the packages or
# the day changes, the next one says so at once (D-454). Exit code 0 when everything passed; otherwise the last lines
# say what failed.
cd "$(dirname "$0")/.." || exit 2
export GIT_TERMINAL_PROMPT=0 PIP_NO_INPUT=1
log=$(mktemp)
trap 'rm -f "$log"' EXIT

# 1. Python: this checkout's own .venv, with what the tests need.
py=.venv/bin/python
stamp=.venv/check-sh-installed
want=$(git hash-object pyproject.toml)
if [ ! -x "$py" ] || [ "$(cat "$stamp" 2> /dev/null)" != "$want" ]; then
  echo "Setting up .venv (pip install -e \".[dev,parallel]\")..."
  with_uv() {
    command -v uv > /dev/null &&
      { [ -x "$py" ] || uv venv -q --seed --allow-existing --python "$(command -v python3)" .venv; } &&
      uv pip install -q --python "$py" -e ".[dev,parallel]"
  }
  with_pip() {  # (also where uv failed: it does not read pip's own settings, such as a company's package index)
    { "$py" -m pip --version > /dev/null 2>&1 || python3 -m venv .venv; } &&
      "$py" -m pip install -q --disable-pip-version-check -e ".[dev,parallel]"
  }
  if ! { with_uv || with_pip; } > "$log" 2>&1 < /dev/null; then
    tail -n 30 "$log"
    echo "scripts/check.sh: FAILED: could not set up .venv (what uv, where it is there, and pip said is above)"
    exit 1
  fi
  echo "$want" > "$stamp"
fi

# 2. What differs from main: everything since the commit this branch left main at. Main is the newer of origin/main
# and main (on main itself origin/main, so commits not pushed yet are checked), fetched from origin when neither is
# here; when history is too short to find that commit, main's own (more files are checked, never fewer).
refs="origin/main"
[ "$(git symbolic-ref -q --short HEAD)" = main ] || refs="origin/main main"
find_base() {
  for ref in $refs; do
    git rev-parse -q --verify "$ref^{commit}" > /dev/null || continue
    at=$(git merge-base "$ref" HEAD 2> /dev/null || git rev-parse "$ref")
    if [ -z "$since" ] || git merge-base --is-ancestor "$since" "$at" 2> /dev/null; then since=$at base=$ref; fi
  done
}
since="" base=""
find_base
if [ -z "$since" ] && timeout 60 git fetch -q origin main:refs/remotes/origin/main < /dev/null 2> /dev/null; then
  find_base
fi
files=()
if [ -n "$since" ]; then
  while IFS= read -r f; do files+=("$f"); done < <({ git -c core.quotepath=off diff --name-only --no-renames "$since"
    git -c core.quotepath=off ls-files --others --exclude-standard; } | sort -u)
  echo "Compared with $base (at $(git rev-parse --short "$since")): ${#files[@]} file(s) differ."
  args=(--rules --since "$since" "${files[@]}")
else
  echo "No main branch here, nor one to fetch: every test runs, as if every file had changed."
  args=(--rules --walk pyproject.toml)  # (pyproject.toml is a file every test uses: the whole default run)
fi

# 3. Whether these same files passed already: every file git doesn't ignore as it is now (and which git has yet), the
# commit compared with, .venv's packages, AP Coder's own variables and the day (some tests read the date).
passed=.venv/check-sh-passed
state() {
  # (A copy of the index, so what is staged stays as it is; -p: with a newer time git misses an edit just made.)
  cp -p "$(git rev-parse --git-path index)" "$log.index" 2> /dev/null
  { GIT_INDEX_FILE="$log.index" git add -A && GIT_INDEX_FILE="$log.index" git write-tree || echo "unknown $RANDOM"
    git ls-files --others --exclude-standard
    echo "$since"
    ls .venv/lib/python*/site-packages | grep -v __pycache__
    env | grep '^AP_' | sort
    date +%F; } 2> /dev/null | git hash-object --stdin
  rm -f "$log.index"
}
now=$(state)
if [ "$1" != --again ] && [ "$now" = "$(cat "$passed" 2> /dev/null)" ]; then
  echo "scripts/check.sh: OK: these same files passed today already (--again: run it all the same)"
  exit 0
fi

# 4. The checks: what failed is gathered for the end. An earlier pass is forgotten first: these files may fail now.
rm -f "$passed"
failed=()
add() { while IFS= read -r line; do failed+=("  $line"); done; }
lint=$({ "$py" -m ruff check -q ap_coder tests scripts; "$py" -m ruff format --check -q ap_coder tests scripts; } 2>&1)
if [ -n "$lint" ]; then
  echo "$lint"
  failed+=("ruff (python -m ruff check / format --check ap_coder tests scripts):")
  add < <(echo "$lint" | head -n 15)
fi
"$py" scripts/check.py "${args[@]}" < /dev/null 2>&1 | tee "$log"
if [ "${PIPESTATUS[0]}" -ne 0 ]; then
  failed+=("python scripts/check.py (its whole output is above):")
  found=$(grep -E '^(FAILED|ERROR|NO TESTS RAN|RULE NOT FOUND|first-day walk: FAILED)' "$log" | head -n 30)
  [ -n "$found" ] || found=$(tail -n 25 "$log")
  add <<< "$found"
fi

# 5. The verdict, last (a pass is remembered unless a file changed while the checks ran).
echo
if [ "${#failed[@]}" -eq 0 ]; then
  [ "$(state)" != "$now" ] || echo "$now" > "$passed"
  echo "scripts/check.sh: OK in ${SECONDS} s"
  exit 0
fi
echo "scripts/check.sh: what failed"
printf '%s\n' "${failed[@]}"
echo "scripts/check.sh: FAILED in ${SECONDS} s"
exit 1
