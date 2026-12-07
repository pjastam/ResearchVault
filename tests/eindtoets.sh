#!/bin/bash
# eindtoets.sh — does this repository stand on its own?
#
# Clones the repository into an empty directory and checks, with an empty home directory and
# an empty environment:
#   (a) pipeline.py check names what is missing and nothing else
#   (b) all tests pass
#   (c) pipeline.py intake --dry-run shows the chain and starts nothing
#   (d) no trace of the author's machine is left in the tracked files
#
# usage: tests/eindtoets.sh [traces-file [own-feed-list]]
#   traces-file    your own search terms, one per line: <name><TAB><extended regex>[<TAB><regex of paths where
#                  the term is allowed, e.g. LICENSE>]; '#' starts a comment
#   own-feed-list  your private feed list; none of its URLs may occur in the clone
#   PYTHON=...     the Python to use (3.10 or newer); default python3
#
# For (d) the output names file, line and pattern name, never the matched text.

set -uo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
SPOREN=${1:-}
FEEDS=${2:-}
PY=$(command -v "${PYTHON:-python3}") || { echo "eindtoets: no Python found" >&2; exit 2; }
TMP=$(mktemp -d)
trap '/bin/rm -rf "$TMP"' EXIT
mkdir "$TMP/home"
git clone -q "$REPO" "$TMP/kopie" || { echo "eindtoets: clone failed" >&2; exit 2; }
cd "$TMP/kopie" || exit 2

kaal() { env -i HOME="$TMP/home" PATH=/usr/bin:/bin PYTHONPATH=bin PYTHONDONTWRITEBYTECODE=1 "$@"; }
mislukt=0
oordeel() {  # oordeel <letter> <0 = passed> <text>
  if [ "$2" -eq 0 ]; then echo "($1) passed  $3"; else echo "($1) FAILED  $3"; mislukt=1; fi
}

# (a) check: exit 1 (an empty machine misses things), only MISSING/optional lines, nothing on stderr
kaal "$PY" bin/pipeline.py check >"$TMP/a.uit" 2>"$TMP/a.err"; rc=$?
vreemd=$(grep -c -v -E '^(MISSING|optional)  |^[0-9]+ required part\(s\) missing\.$' "$TMP/a.uit")
[ "$rc" -eq 1 ] && [ "$vreemd" -eq 0 ] && [ ! -s "$TMP/a.err" ]
oordeel a $? "check: exit $rc, $(grep -c '^MISSING' "$TMP/a.uit") required missing, $vreemd other line(s), $(wc -l <"$TMP/a.err" | tr -d ' ') line(s) on stderr"

# (b) the tests
kaal "$PY" -m unittest discover -s tests -p 'test_*.py' >"$TMP/b.uit" 2>&1; rc=$?
oordeel b "$rc" "tests: $(grep -E '^(Ran [0-9]+ tests|OK|FAILED)' "$TMP/b.uit" | tr '\n' ' ')"
[ "$rc" -eq 0 ] || grep -E '^(ERROR|FAIL): ' "$TMP/b.uit" | sed 's/^/      /'

# (c) dry run: five commands, exit 0
kaal "$PY" bin/pipeline.py intake --dry-run >"$TMP/c.uit" 2>"$TMP/c.err"; rc=$?
stappen=$(grep -c '^  would run: ' "$TMP/c.uit")
[ "$rc" -eq 0 ] && [ "$stappen" -eq 5 ]
oordeel c $? "dry run: exit $rc, $stappen command(s) shown"

# (d) traces: general patterns, then the caller's own
treffers=0
PADEN=(. ':!tests/eindtoets.sh')
zoek() {  # zoek <name> <regex> [grep flag] [regex of allowed paths]
  local n
  n=$(git grep -n -I ${3:-} -E -e "$2" -- "${PADEN[@]}" | grep -v -E "$VRIJ" | grep -v -E "^(${4:-\$^}):" | cut -d: -f1,2 | sed "s/^/      $1  /" | tee -a "$TMP/d.uit" | wc -l)
  treffers=$((treffers + n))
}
# placeholders and public addresses that are not a trace
VRIJ='100\.64\.0\.1([^0-9]|$)|100\.64\.0\.0/10([^0-9]|$)|@(example\.(org|com)|voorbeeld\.nl)|noreply@|git@github\.com|/Users/(you|yourname|username)([^a-z]|$)'
algemeen() {  # no \b here: git grep -E silently matches nothing with it
  zoek home-path   '/Users/[a-z]'
  zoek e-mail      '[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[a-z]{2,}'
  zoek tailnet-ip  '(^|[^0-9.])100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}'
  zoek tailnet     '[a-z0-9-]+\.ts\.net'
}
# A detector that finds nothing proves nothing: first it must find four planted traces.
printf 'x /Users/someone y\nmail a@b.nl\nip 100.100.1.2\nhost mini.tail1.ts.net\n/Users/yourname/x a@example.org\n' >plant.txt
git add plant.txt
PADEN=(plant.txt); algemeen; geplant=$treffers
git rm -q -f plant.txt; treffers=0; : >"$TMP/d.uit"; PADEN=(. ':!tests/eindtoets.sh')
if [ "$geplant" -ne 4 ]; then echo "(d) FAILED  the general patterns found $geplant of 4 planted traces"; mislukt=1; fi
algemeen
if [ -n "$SPOREN" ]; then
  regel=0
  while IFS=$'\t' read -r naam re toegestaan; do
    regel=$((regel + 1))
    case "$naam" in ''|'#'*) continue ;; esac
    # An empty pattern matches every line: a line needs a tab between name and pattern.
    if [ -z "$re" ]; then echo "(d) FAILED  traces file line $regel has no tab-separated pattern"; mislukt=1; continue; fi
    zoek "$naam" "$re" -i "$toegestaan"
  done <"$SPOREN"
fi
eigen=0
if [ -n "$FEEDS" ]; then
  grep -v '^[[:space:]]*#' "$FEEDS" | awk 'NF {print $1}' >"$TMP/feeds"
  eigen=$(git grep -l -I -F -f "$TMP/feeds" -- . ':!feedreader-list.example.txt' | wc -l | tr -d ' ')
fi
[ "$treffers" -eq 0 ] && [ "$eigen" -eq 0 ]
oordeel d $? "traces: $treffers line(s) match a pattern, $eigen file(s) carry a URL from the own feed list"
[ -s "$TMP/d.uit" ] && sort "$TMP/d.uit" | uniq

exit $mislukt
