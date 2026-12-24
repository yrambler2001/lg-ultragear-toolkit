#!/usr/bin/env bash
# bin2src.sh -- LG 27GP950 / 27GP95R flash dump -> .asm + .lst + .c for every program in it
#
#   bash bin2src.sh "fw/27gp950 1.bin"            # writes src/27gp950_1/<part>.{asm,lst,c,functions.tsv}
#   bash bin2src.sh "fw/27gp950 1.bin" outdir     # writes outdir/<part>.*
#   bash bin2src.sh -p bank_a_main dump.bin       # only this part (-p can be repeated)
#   bash bin2src.sh -l dump.bin                   # only list the parts
#   bash bin2src.sh -k dump.bin                   # also keep the Ghidra projects in <outdir>/ghidra
#
# Needs Ghidra 12.x, JDK 21, Node 22.2+ and, for the first run, git and internet access.
# The CPU support comes from github.com/eb4x/ghidra-plugin-aeon (Apache-2.0), pinned below. It is built
# into .cache/ next to this script; your own Ghidra installation and settings are not changed.
#
# Names: put ADDRESS<tab>func|data<tab>NAME<tab>COMMENT lines in symbols/<dump>/<part>.tsv and run again.
# Env overrides: GHIDRA_HOME, JAVA_HOME, JOBS (parts at a time, default 3), PART_TIMEOUT (seconds, default 900)
set -euo pipefail

PLUGIN_URL=https://github.com/eb4x/ghidra-plugin-aeon
PLUGIN_SHA=788cf8a6308c1a01c8e47e26fc85598bc88bbd63
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
CACHE="$HERE/.cache"
die() { echo "Error: $*" >&2; exit 1; }

# ------------------------------------------------------------------ tools
if [[ -z "${GHIDRA_HOME:-}" ]]; then
  for d in /opt/homebrew/opt/ghidra/libexec /usr/local/opt/ghidra/libexec; do [[ -x "$d/support/launch.sh" ]] && { GHIDRA_HOME="$d"; break; }; done
fi
[[ -x "${GHIDRA_HOME:-}/support/launch.sh" ]] || die "Ghidra not found, set GHIDRA_HOME"
if [[ -z "${JAVA_HOME:-}" ]]; then
  for d in /opt/homebrew/opt/openjdk@21 /usr/local/opt/openjdk@21; do [[ -d "$d" ]] && { JAVA_HOME="$d/libexec/openjdk.jdk/Contents/Home"; break; }; done
fi
[[ -x "${JAVA_HOME:-}/bin/javac" ]] || die "JDK 21 not found, set JAVA_HOME"
GHIDRA_HOME="$(cd "$GHIDRA_HOME" && pwd -P)"
export GHIDRA_HOME JAVA_HOME PATH="$JAVA_HOME/bin:$PATH" XDG_CONFIG_HOME="$CACHE/config" XDG_CACHE_HOME="$CACHE/cache"
VERSION="$(sed -n 's/^application.version=//p' "$GHIDRA_HOME/Ghidra/application.properties")"
RELEASE="$(sed -n 's/^application.release.name=//p' "$GHIDRA_HOME/Ghidra/application.properties")"
# Ghidra names this folder "ghidra" below the home directory and "<user>-ghidra" elsewhere.
EXT="$XDG_CONFIG_HOME/ghidra/ghidra_${VERSION}_${RELEASE}/Extensions/AeonR2"

setup_plugin() {
  [[ "$(cat "$EXT/.built" 2>/dev/null)" == "$PLUGIN_SHA" ]] && return
  echo "Building the AEON processor module for Ghidra $VERSION"
  local src="$CACHE/plugin" log="$CACHE/plugin-build.log"
  mkdir -p "$CACHE"
  if [[ "$(git -C "$src" rev-parse HEAD 2>/dev/null)" != "$PLUGIN_SHA" ]]; then
    rm -rf "$src"
    git init -q "$src"
    git -C "$src" fetch -q --depth 1 "$PLUGIN_URL" "$PLUGIN_SHA"
    git -C "$src" checkout -q FETCH_HEAD
  fi
  "$GHIDRA_HOME/support/sleigh" -a "$src/data/languages" >"$log" 2>&1 || { tail -20 "$log" >&2; die "sleigh failed"; }
  local cp classes="$CACHE/plugin-classes"
  cp="$(find "$GHIDRA_HOME/Ghidra" -name '*.jar' | tr '\n' ':')"
  rm -rf "$classes" "$EXT"
  mkdir -p "$classes" "$EXT/lib"
  ln -sfn ghidra "$XDG_CONFIG_HOME/$(id -un)-ghidra"
  javac -nowarn -cp "$cp" -d "$classes" "$src/src/main/java/aeon/AeonAddressAnalyzer.java" >>"$log" 2>&1 || { tail -20 "$log" >&2; die "javac failed"; }
  jar cf "$EXT/lib/AeonR2.jar" -C "$classes" .
  cp -R "$src/data" "$src/LICENSE" "$src/Module.manifest" "$EXT/"
  printf 'name=AeonR2\ndescription=MStar AEON R2\nauthor=eb4x\ncreatedOn=\nversion=%s\n' "$VERSION" >"$EXT/extension.properties"
  echo "$PLUGIN_SHA" >"$EXT/.built"
}

# ---------------------------------------------------------------- one part
# Called through xargs: bin2src.sh --part NAME, with the B2S_* environment of the main run.
run_part() {
  local name="$1" line proj log="$B2S_WORK/$1.log" opts=(-deleteProject)
  line="$(grep "^$name	" "$B2S_WORK/parts.tsv")"
  local f=()
  while IFS= read -r x; do f+=("$x"); done < <(tr '\t' '\n' <<<"$line")
  proj="$B2S_WORK/project-$name"
  if [[ "$B2S_KEEP" == 1 ]]; then proj="$B2S_OUT/ghidra/$name"; opts=(-overwrite); fi
  mkdir -p "$proj"
  local args=("$B2S_OUT/$name" "$B2S_TITLE $name" 3) sym="$HERE/symbols/$B2S_STEM/$name.tsv"
  [[ -f "$sym" ]] && args+=("$sym")
  rm -f "$B2S_OUT/$name".{asm,lst,c,functions.tsv}
  perl -e 'alarm shift; exec @ARGV' "${PART_TIMEOUT:-900}" \
    "$GHIDRA_HOME/support/launch.sh" fg jdk Ghidra-Headless 6G "-XX:ParallelGCThreads=2 -Djava.awt.headless=true" \
    ghidra.app.util.headless.AnalyzeHeadless "$proj" "$name" -import "$B2S_WORK/$name.bin" \
    -loader BinaryLoader -loader-baseAddr "${f[2]}" -processor "${f[1]}" -scriptPath "$HERE/ghidra_scripts" \
    -preScript SetupPart.java "${f[@]:4}" -postScript ExportSource.java "${args[@]}" "${opts[@]}" >"$log" 2>&1 </dev/null || true
  # analyzeHeadless exits with 0 even if a script fails, so judge by the final report line and the files.
  if ! grep -q '\[bin2src\] done' "$log" || [[ ! -s "$B2S_OUT/$name.asm" || ! -s "$B2S_OUT/$name.lst" || ! -s "$B2S_OUT/$name.c" ]]; then
    cp "$log" "$B2S_OUT/$name.log"
    echo "FAILED $name, see $B2S_OUT/$name.log" >&2
    grep -E 'Exception|ERROR|error:' "$log" | head -5 >&2 || true
    return 1
  fi
  grep -oE '\[bin2src\] (done|warning).*' "$log" | sed -e 's/ (GhidraScript) *$//' -e 's/^\[bin2src\] done: /  /'
}
if [[ "${1:-}" == --part ]]; then run_part "$2"; exit; fi

# -------------------------------------------------------------------- main
KEEP=0 LIST=0 ONLY=()
while getopts "klp:h" o; do
  case "$o" in
    k) KEEP=1 ;; l) LIST=1 ;; p) ONLY+=("$OPTARG") ;;
    *) sed -n '2,17p' "${BASH_SOURCE[0]}"; exit 2 ;;
  esac
done
shift $((OPTIND - 1))
[[ $# -ge 1 && $# -le 2 ]] || { sed -n '2,17p' "${BASH_SOURCE[0]}"; exit 2; }
[[ -f "$1" ]] || die "no such file: $1"
BIN="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
STEM="$(basename "${BIN%.*}" | tr -c 'A-Za-z0-9._\n-' '_')"
OUT="${2:-$HERE/../src/$STEM}"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
node "$HERE/parts.js" "$BIN" "$WORK"
if [[ $LIST == 1 ]]; then cut -f1-4 "$WORK/parts.tsv" | (printf 'part\tcpu\tload address\tend\n'; cat) | column -t -s "$(printf '\t')"; exit; fi
NAMES="$(cut -f1 "$WORK/parts.tsv")"
if [[ ${#ONLY[@]} -gt 0 ]]; then
  for p in "${ONLY[@]}"; do grep -qx -- "$p" <<<"$NAMES" || die "no part '$p', use -l to list them"; done
  NAMES="$(printf '%s\n' "${ONLY[@]}")"
fi
setup_plugin
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
export B2S_WORK="$WORK" B2S_OUT="$OUT" B2S_KEEP="$KEEP" B2S_STEM="$STEM" B2S_TITLE="$(basename "$BIN")"
echo "$BIN -> $OUT"
xargs -n 1 -P "${JOBS:-3}" bash "$HERE/bin2src.sh" --part <<<"$NAMES" || die "some parts failed"
