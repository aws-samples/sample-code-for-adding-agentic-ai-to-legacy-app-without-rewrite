#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# OrderDesk development-only code-quality + static-security runner.
#
# THIS IS A REPORT GENERATOR, NOT A GATE.
#   * It ALWAYS exits 0, even when checks find problems. Findings are data, not failures.
#   * It is not referenced by `npm run build`, `npm test`, `npm run synth`, `npm run deploy`, or any
#     CI/deploy path. Nothing here can block a release.
#   * Every artifact lands under out/ (git-ignored), with out/SUMMARY.md as the index.
#
# Usage:
#   scripts/quality/dev-checks.sh          # report only; never modifies tracked files
#   scripts/quality/dev-checks.sh --fix    # additionally auto-format and apply safe lint fixes
#   npm run checks / npm run checks:fix
#
# Optional heavier scanners (bandit, semgrep, cfn-lint, checkov, pip-audit) are auto-detected on
# PATH. A missing tool is recorded as SKIPPED with an install hint and never fails the run — see
# DEVELOPMENT.md for install instructions.
#
# Deliberately NOT using `set -e`: a non-zero exit from a checker is an expected outcome that must
# be recorded and reported, not something that aborts the script.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

OUT_DIR="$REPO_ROOT/out"
LOG_DIR="$OUT_DIR/logs"
SUMMARY="$OUT_DIR/SUMMARY.md"
NAG_OUT="$OUT_DIR/cdk-nag/synth"

FIX_MODE=0
for arg in "$@"; do
  case "$arg" in
    --fix) FIX_MODE=1 ;;
    -h|--help) sed -n '2,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) printf 'dev-checks: unknown argument %s (try --help)\n' "$arg" >&2; exit 0 ;;
  esac
done

rm -rf "$OUT_DIR"
mkdir -p "$LOG_DIR"

# --- result accumulator --------------------------------------------------------------------------
# One record per check, joined into the SUMMARY table at the end. Using parallel arrays rather than
# associative arrays so this works on the bash 3.2 that ships with macOS.
declare -a R_NAME R_STATUS R_DETAIL R_LOG

record() { # name status detail logfile
  R_NAME+=("$1"); R_STATUS+=("$2"); R_DETAIL+=("$3"); R_LOG+=("${4:-}")
}

C_RESET=$'\033[0m'; C_DIM=$'\033[2m'; C_GREEN=$'\033[32m'; C_YELLOW=$'\033[33m'; C_BLUE=$'\033[34m'
if [ ! -t 1 ]; then C_RESET=''; C_DIM=''; C_GREEN=''; C_YELLOW=''; C_BLUE=''; fi

say() { printf '%s\n' "$*"; }
step() { printf '%s▶ %s%s\n' "$C_BLUE" "$*" "$C_RESET"; }

# --- tool resolution -----------------------------------------------------------------------------
# Look on PATH first, then in the three virtualenvs this repo documents in README.md. Without the
# venv fallback `pytest` and `ruff` would report SKIPPED on a machine where they are installed only
# inside a project venv, which is the normal setup here.
VENV_BINS=(
  "$REPO_ROOT/.venv-infra/bin"
  "$REPO_ROOT/services/agent/.venv/bin"
  "$REPO_ROOT/services/legacy-app/.venv/bin"
)

resolve_tool() { # name -> prints absolute path, or returns 1
  local name="$1" p
  if p="$(command -v "$name" 2>/dev/null)"; then printf '%s\n' "$p"; return 0; fi
  for bin in "${VENV_BINS[@]}"; do
    if [ -x "$bin/$name" ]; then printf '%s\n' "$bin/$name"; return 0; fi
  done
  return 1
}

# Python interpreter used for `-m pytest`. Prefers a venv that actually has pytest installed.
resolve_python_with_pytest() {
  for bin in "${VENV_BINS[@]}"; do
    if [ -x "$bin/python" ] && "$bin/python" -c 'import pytest' 2>/dev/null; then
      printf '%s\n' "$bin/python"; return 0
    fi
  done
  if command -v python3 >/dev/null 2>&1 && python3 -c 'import pytest' 2>/dev/null; then
    printf '%s\n' "$(command -v python3)"; return 0
  fi
  return 1
}

# --- check runner --------------------------------------------------------------------------------
# Runs a command, tees output to a log, and records PASS/FINDINGS based on its exit status.
# `detail_fn` (optional) is a function name that turns the log into a short human summary, e.g.
# a finding count, so SUMMARY.md is readable without opening every log.
run_check() { # name logbase detail_fn -- cmd...
  local name="$1" logbase="$2" detail_fn="$3"; shift 3
  [ "$1" = "--" ] && shift
  local log="$LOG_DIR/$logbase.log"
  step "$name"
  { printf '$ %s\n\n' "$*"; "$@" 2>&1; } >"$log"
  local rc=$?
  local detail=''
  if [ -n "$detail_fn" ] && declare -F "$detail_fn" >/dev/null; then
    detail="$("$detail_fn" "$log" "$rc")"
  fi
  if [ "$rc" -eq 0 ]; then
    printf '  %sPASS%s %s\n' "$C_GREEN" "$C_RESET" "$detail"
    record "$name" "PASS" "$detail" "$logbase.log"
  else
    printf '  %sFINDINGS%s %s %s(exit %d)%s\n' "$C_YELLOW" "$C_RESET" "$detail" "$C_DIM" "$rc" "$C_RESET"
    record "$name" "FINDINGS" "$detail" "$logbase.log"
  fi
  return 0
}

skip_check() { # name reason
  step "$1"
  printf '  %sSKIPPED%s %s\n' "$C_DIM" "$C_RESET" "$2"
  record "$1" "SKIPPED" "$2" ""
}

info_check() { # name detail  -- a check that produced no pass/fail, just a note
  record "$1" "NOTE" "$2" ""
}

# --- detail extractors ---------------------------------------------------------------------------
d_eslint() { # counts from the JSON report written alongside
  local json="$LOG_DIR/eslint.json"
  [ -s "$json" ] || { printf 'see log'; return; }
  node -e '
    const r=require(process.argv[1]);
    const e=r.reduce((a,f)=>a+f.errorCount,0), w=r.reduce((a,f)=>a+f.warningCount,0);
    process.stdout.write(`${r.length} files, ${e} errors, ${w} warnings`);
  ' "$json" 2>/dev/null || printf 'see log'
}
d_prettier() {
  local n; n=$(grep -cE '^\[warn\] [^ ]' "$1" 2>/dev/null || true)
  [ "${n:-0}" -gt 0 ] && printf '%s file(s) need formatting' "$n" || printf 'all formatted'
}
d_prettier_fix() {
  # `prettier --write` prints one line per file as "<path> <n>ms", appending "(unchanged)" when it
  # made no edit. Rewritten files are therefore the timed lines that lack that suffix.
  local total unchanged
  total=$(grep -cE '[0-9]+ms' "$1" 2>/dev/null || true)
  unchanged=$(grep -cE '\(unchanged\)$' "$1" 2>/dev/null || true)
  printf '%s of %s file(s) reformatted' "$(( ${total:-0} - ${unchanged:-0} ))" "${total:-0}"
}
d_tsc() {
  local n; n=$(grep -cE 'error TS[0-9]+' "$1" 2>/dev/null || true)
  [ "${n:-0}" -gt 0 ] && printf '%s type error(s)' "$n" || printf 'no type errors'
}
d_ruff() {
  # Under --fix ruff reports "Found N errors (M fixed, K remaining)"; report what is left rather
  # than N, which would overstate the outstanding work.
  local rem found
  rem=$(grep -oE '[0-9]+ remaining' "$1" 2>/dev/null | grep -oE '[0-9]+' | head -1)
  if [ -n "${rem:-}" ]; then printf '%s finding(s) remaining' "$rem"; return; fi
  found=$(grep -oE 'Found [0-9]+ error' "$1" 2>/dev/null | grep -oE '[0-9]+' | head -1)
  [ -n "${found:-}" ] && printf '%s finding(s)' "$found" || printf 'clean'
}
d_ruff_format() {
  local n; n=$(grep -oE '[0-9]+ file(s)? would be reformatted' "$1" 2>/dev/null | grep -oE '^[0-9]+' | head -1)
  [ -n "${n:-}" ] && printf '%s file(s) need formatting' "$n" || printf 'all formatted'
}
d_bandit() {
  local n; n=$(grep -cE '^>> Issue: ' "$1" 2>/dev/null || true)
  printf '%s issue(s)' "${n:-0}"
}
d_pytest() {
  local line; line=$(grep -oE '[0-9]+ (passed|failed)[^=]*' "$1" 2>/dev/null | tail -1)
  [ -n "${line:-}" ] && printf '%s' "$(printf '%s' "$line" | tr -s ' ')" || printf 'see log'
}
d_npm_audit() {
  local n; n=$(grep -oE '[0-9]+ vulnerabilities' "$1" 2>/dev/null | grep -oE '^[0-9]+' | head -1)
  if grep -q 'found 0 vulnerabilities' "$1" 2>/dev/null; then printf '0 vulnerabilities'; return; fi
  [ -n "${n:-}" ] && printf '%s vulnerabilit(ies)' "$n" || printf 'see log'
}
d_nag() {
  local line; line=$(grep -oE '[0-9]+ error\(s\), [0-9]+ warning\(s\)' "$1" 2>/dev/null | head -1)
  [ -n "${line:-}" ] && printf '%s' "$line" || printf 'see log'
}
d_cfnlint() {
  local n; n=$(grep -cE '^[EWI][0-9]{4} ' "$1" 2>/dev/null || true)
  printf '%s finding(s)' "${n:-0}"
}
d_checkov() {
  local p f
  p=$(grep -oE 'Passed checks: [0-9]+' "$1" 2>/dev/null | grep -oE '[0-9]+' | head -1)
  f=$(grep -oE 'Failed checks: [0-9]+' "$1" 2>/dev/null | grep -oE '[0-9]+' | head -1)
  [ -n "${f:-}" ] && printf '%s failed / %s passed' "$f" "${p:-0}" || printf 'see log'
}
d_semgrep() {
  # semgrep prints a boxed "N Code Findings" banner when it has findings; match its actual
  # capitalisation. Under --quiet a clean run prints NOTHING at all, so an empty log (just the
  # echoed command line) means zero findings rather than an unparsed result.
  local n; n=$(grep -oE '[0-9]+ Code Finding' "$1" 2>/dev/null | grep -oE '^[0-9]+' | head -1)
  if [ -n "${n:-}" ]; then printf '%s finding(s)' "$n"; return; fi
  grep -q 'No findings' "$1" 2>/dev/null && { printf '0 findings'; return; }
  # 2 lines = the "$ <cmd>" header plus its trailing blank line.
  [ "$(wc -l <"$1" 2>/dev/null || echo 99)" -le 2 ] && printf '0 findings' || printf 'see log'
}

say ""
say "OrderDesk dev checks  $( [ "$FIX_MODE" = 1 ] && printf '(--fix: formatters and safe lint fixes WILL modify files)' || printf '(report only; no files modified)')"
say "repo: $REPO_ROOT"
say ""

# =================================================================================================
# JavaScript / TypeScript
# =================================================================================================

# The repository's own files, named rather than '.', so local working folders stay out of the check.
PRETTIER_GLOBS=('*.md' '*.json' '*.mjs' '.checkov.yaml' frontends infra scripts services)

if [ "$FIX_MODE" = 1 ]; then
  run_check "Prettier (write)" "prettier" "d_prettier_fix" -- \
    npx prettier --write --log-level log "${PRETTIER_GLOBS[@]}"
else
  run_check "Prettier (check)" "prettier" "d_prettier" -- \
    npx prettier --check "${PRETTIER_GLOBS[@]}"
fi

# `--no-config-lookup -c eslint.config.mjs` is REQUIRED, not stylistic. ESLint 10 resolves config
# per-directory, so a bare `eslint .` would hand infra/** and frontends/assist/** to their own
# workspace configs and this repo-wide security scan would silently inspect almost nothing.
ESLINT_ARGS=(--no-config-lookup -c eslint.config.mjs .)
if [ "$FIX_MODE" = 1 ]; then
  ESLINT_ARGS=(--no-config-lookup -c eslint.config.mjs --fix .)
fi
# Write a machine-readable report next to the log so the summary can count precisely.
npx eslint "${ESLINT_ARGS[@]}" --format json >"$LOG_DIR/eslint.json" 2>/dev/null
run_check "ESLint + eslint-plugin-security$( [ "$FIX_MODE" = 1 ] && printf ' (--fix)')" \
  "eslint" "d_eslint" -- npx eslint "${ESLINT_ARGS[@]}" --format stylish

# Type safety. This is the real type gate: ESLint above runs UNTYPED for speed, so `tsc --noEmit`
# is what actually validates types. Three runnable projects exist — tsconfig.base.json has no
# `include` (it is a settings fragment), and each frontend's tsconfig.node.json is `composite`,
# which conflicts with --noEmit.
run_check "tsc --noEmit (infra)" "tsc-infra" "d_tsc" -- \
  npx tsc --noEmit -p infra/tsconfig.json
run_check "tsc --noEmit (frontends/assist)" "tsc-assist" "d_tsc" -- \
  npx tsc --noEmit -p frontends/assist/tsconfig.json
run_check "tsc --noEmit (frontends/legacy-console)" "tsc-legacy-console" "d_tsc" -- \
  npx tsc --noEmit -p frontends/legacy-console/tsconfig.json

# =================================================================================================
# Python
# =================================================================================================

if RUFF="$(resolve_tool ruff)"; then
  if [ "$FIX_MODE" = 1 ]; then
    run_check "ruff check --fix" "ruff-check" "d_ruff" -- "$RUFF" check --fix --no-cache .
    run_check "ruff format" "ruff-format" "d_ruff_format" -- "$RUFF" format --no-cache .
  else
    run_check "ruff check" "ruff-check" "d_ruff" -- "$RUFF" check --no-cache .
    run_check "ruff format --check" "ruff-format" "d_ruff_format" -- "$RUFF" format --check --no-cache .
  fi
else
  skip_check "ruff check" "ruff not found — pip install ruff (or: pipx install ruff)"
  skip_check "ruff format --check" "ruff not found — pip install ruff (or: pipx install ruff)"
fi

# Python SAST. Security rules are kept OUT of ruff's select list on purpose so findings are not
# reported twice under two different rule IDs. Each Python root is scanned separately because they
# have no shared packaging root.
if BANDIT="$(resolve_tool bandit)"; then
  for target in services/agent/app services/legacy-app/app infra/lambdas scripts; do
    [ -d "$target" ] || continue
    label="$(printf '%s' "$target" | tr '/' '-')"
    run_check "bandit ($target)" "bandit-$label" "d_bandit" -- \
      "$BANDIT" -q -r "$target" -c pyproject.toml
  done
else
  skip_check "bandit" "bandit not found — pipx install 'bandit[toml]' (the [toml] extra is required to read pyproject.toml)"
fi

# Pure-logic self-test: the interceptor handler is stdlib-only, so this validates real business
# logic with no AWS credentials, no network and no deployed stack.
if PY="$(resolve_python_with_pytest)"; then
  run_check "Self-test: interceptor + spec normalizer (pure logic)" "selftest-interceptor" "d_pytest" -- \
    "$PY" -m pytest infra/lambdas/tests/test_agentcore_interceptor.py scripts/tests -q
else
  skip_check "Self-test: interceptor + spec normalizer (pure logic)" "pytest not found on PATH or in .venv-infra / services/*/.venv — pip install pytest"
fi

# =================================================================================================
# Dependency audit
# =================================================================================================

# npm workspaces share ONE root lockfile, so the audit is inherently a root-level operation; the
# per-workspace `-w` form filters that same lockfile rather than auditing independently.
run_check "npm audit (workspace root)" "npm-audit" "d_npm_audit" -- npm audit

if PIP_AUDIT="$(resolve_tool pip-audit)"; then
  # Audit each exact transitive graph independently: service environments intentionally resolve a
  # few shared packages to different versions, so combining their lock files would create a false
  # dependency conflict. --no-deps keeps pip-audit from resolving a graph other than the locked one.
  PIP_LOCKS=()
  for req in scripts/requirements.lock services/*/requirements.lock \
    infra/lambdas/*/*/requirements.lock; do
    [ -f "$req" ] && PIP_LOCKS+=("$req")
  done
  audit_python_locks() {
    local auditor="$1" lock rc=0
    shift
    for lock in "$@"; do
      printf '\n== %s ==\n' "$lock"
      "$auditor" --no-deps -r "$lock" || rc=1
    done
    return "$rc"
  }
  if [ "${#PIP_LOCKS[@]}" -gt 0 ]; then
    run_check "pip-audit (locked runtime deps)" "pip-audit" "" -- \
      audit_python_locks "$PIP_AUDIT" "${PIP_LOCKS[@]}"
  else
    skip_check "pip-audit (locked runtime deps)" "no lock files found"
  fi
else
  skip_check "pip-audit (locked runtime deps)" "pip-audit not found — pipx install pip-audit"
fi

# =================================================================================================
# Cross-language SAST (optional)
# =================================================================================================

if SEMGREP="$(resolve_tool semgrep)"; then
  run_check "semgrep p/security-audit" "semgrep" "d_semgrep" -- \
    "$SEMGREP" --config p/security-audit --error --quiet \
    --exclude node_modules --exclude .venv --exclude '.venv*' --exclude dist --exclude build \
    --exclude cdk.out --exclude out --exclude __pycache__ .
else
  skip_check "semgrep p/security-audit" "semgrep not found — pipx install semgrep (first run downloads the ruleset)"
fi

# =================================================================================================
# Infrastructure as Code
# =================================================================================================

# Both frontend stacks deploy their workspace's dist/ as an S3 asset, so synth needs those
# directories to exist. On a fresh clone they will not (git-ignored build output). Create a
# placeholder rather than running a full Vite build: the IaC scanners read the CloudFormation
# templates, and the asset's *contents* do not change the template.
DIST_PLACEHOLDER=0
for site in assist legacy-console; do
  SITE_DIST="$REPO_ROOT/frontends/$site/dist"
  if [ ! -d "$SITE_DIST" ] || [ -z "$(ls -A "$SITE_DIST" 2>/dev/null)" ]; then
    mkdir -p "$SITE_DIST"
    printf '<!doctype html><title>placeholder</title>\n' >"$SITE_DIST/index.html"
    DIST_PLACEHOLDER=1
    info_check "frontends/$site/dist" \
      "was missing; a placeholder was created so cdk synth could stage the S3 asset. Run \`npm run build\` for the real bundles."
  fi
done

# cdk-nag runs INSIDE the CDK app (infra/bin/orderdesk.ts applies infra/lib/nag.ts), so this synthesizes
# the real app, exactly as `cdk deploy` does, and a finding here is one that would fail a deploy.
# JEST_WORKER_ID makes lib/bundling.ts skip its containerised pip install, which keeps the synth
# hermetic: no container runtime, no network and no AWS credentials. Run through the CDK CLI so it
# loads infra/cdk.json exactly as deploy does, including security and compatibility context flags.
# The findings are read from the assembly's metadata files, where the CLI reads them to refuse a synth.
nag_synth() {
  rm -rf "$NAG_OUT" && mkdir -p "$NAG_OUT" &&
    (cd infra && env JEST_WORKER_ID=dev-checks npx cdk synth --quiet --output "$NAG_OUT") &&
    python3 - "$NAG_OUT" <<'PY'
import glob, json, sys
errors = warnings = 0
for path in sorted(glob.glob(f"{sys.argv[1]}/*.metadata.json")):
    for node, entries in json.load(open(path)).items():
        for entry in entries:
            kind = entry.get("type")
            if kind in ("aws:cdk:error", "aws:cdk:warning"):
                errors += kind == "aws:cdk:error"
                warnings += kind == "aws:cdk:warning"
                print(f"[{kind[8:]}] {node}: {str(entry.get('data'))[:300]}")
print(f"findings: {errors} error(s), {warnings} warning(s)")
sys.exit(1 if errors else 0)
PY
}
run_check "cdk-nag AwsSolutionsChecks (in the CDK app)" "cdk-nag" "d_nag" -- nag_synth

# Collect the synthesized templates for the template scanners below.
TEMPLATES=()
if [ -d "$NAG_OUT" ]; then
  while IFS= read -r t; do TEMPLATES+=("$t"); done < <(find "$NAG_OUT" -maxdepth 1 -name '*.template.json' | sort)
fi

if [ "${#TEMPLATES[@]}" -eq 0 ]; then
  skip_check "cfn-lint" "no synthesized templates found in out/cdk-nag/synth"
  skip_check "checkov" "no synthesized templates found in out/cdk-nag/synth"
else
  if CFN_LINT="$(resolve_tool cfn-lint)"; then
    # Exactly one rule is relaxed, because of the generated-template context:
    #   W3005 — redundant DependsOn. CDK emits explicit DependsOn edges alongside references by
    #           design, so this fires on its own output.
    # W3037 (invalid IAM action) stays ON, so an action typo in a policy is reported. If it fires on
    # a real but newer bedrock-agentcore action missing from cfn-lint's bundled list, confirm the
    # action in the service authorization reference and relax it by exception, not by rule.
    run_check "cfn-lint (synth output)" "cfn-lint" "d_cfnlint" -- \
      "$CFN_LINT" --ignore-checks W3005 -- "${TEMPLATES[@]}"
  else
    skip_check "cfn-lint (synth output)" "cfn-lint not found — pipx install cfn-lint"
  fi

  if CHECKOV="$(resolve_tool checkov)"; then
    # --config-file is passed explicitly rather than relying on checkov's cwd auto-discovery of
    # .checkov.yaml, so the demo-scope skip list applies no matter where this script is invoked from.
    run_check "checkov (synth output)" "checkov" "d_checkov" -- \
      "$CHECKOV" --config-file "$REPO_ROOT/.checkov.yaml" \
      -d "$NAG_OUT" --framework cloudformation --quiet --compact
  else
    skip_check "checkov (synth output)" "checkov not found — pipx install checkov"
  fi
fi

# =================================================================================================
# SUMMARY.md
# =================================================================================================

total=${#R_NAME[@]}
n_pass=0; n_find=0; n_skip=0; n_note=0
for s in "${R_STATUS[@]}"; do
  case "$s" in
    PASS) n_pass=$((n_pass+1)) ;;
    FINDINGS) n_find=$((n_find+1)) ;;
    SKIPPED) n_skip=$((n_skip+1)) ;;
    NOTE) n_note=$((n_note+1)) ;;
  esac
done

{
  printf '# Dev checks summary\n\n'
  printf -- '- Generated: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  printf -- '- Mode: %s\n' "$( [ "$FIX_MODE" = 1 ] && printf '`--fix` (formatters and safe lint fixes applied)' || printf 'report only (no files modified)' )"
  printf -- '- Checks: %d total — %d passed, %d with findings, %d skipped\n' \
    "$((total - n_note))" "$n_pass" "$n_find" "$n_skip"
  printf '\n'
  printf 'This is a report, not a gate: **findings never fail the run** and this runner always\n'
  printf 'exits 0. It is not wired into any build, test, synth, deploy or CI path.\n\n'

  printf '| Check | Status | Detail | Log |\n'
  printf '|---|---|---|---|\n'
  i=0
  while [ "$i" -lt "$total" ]; do
    name="${R_NAME[$i]}"; status="${R_STATUS[$i]}"; detail="${R_DETAIL[$i]}"; log="${R_LOG[$i]}"
    case "$status" in
      PASS)     badge='✅ pass' ;;
      FINDINGS) badge='⚠️ findings' ;;
      SKIPPED)  badge='⏭️ skipped' ;;
      *)        badge='ℹ️ note' ;;
    esac
    if [ -n "$log" ]; then link="[\`$log\`](logs/$log)"; else link='—'; fi
    printf '| %s | %s | %s | %s |\n' "$name" "$badge" "${detail:-—}" "$link"
    i=$((i+1))
  done

  printf '\n## What ran\n\n'
  printf -- '- **JS/TS**: Prettier, ESLint (`@eslint/js` recommended + typescript-eslint recommended\n'
  printf -- '  *untyped* + `eslint-plugin-security` + `eslint-plugin-react-hooks` on the two SPAs, with\n'
  printf -- '  `eslint-config-prettier` last), and `tsc --noEmit` per package — the latter is the real\n'
  printf -- '  type gate, since ESLint runs untyped for speed.\n'
  printf -- '- **Python**: `ruff check` + `ruff format`, `bandit` per source root (security rules are kept\n'
  printf -- '  out of ruff so findings are not duplicated), and a credentials-free pure-logic self-test.\n'
  printf -- '- **Dependencies**: `npm audit` against the shared workspace lockfile; `pip-audit` over the\n'
  printf -- '  exact-pinned Python requirements when available.\n'
  printf -- '- **IaC**: `cdk-nag` AwsSolutionsChecks, which the CDK app itself applies on every synth\n'
  printf -- '  (`infra/lib/nag.ts`; an unsuppressed finding fails `cdk deploy`), then `cfn-lint` and\n'
  printf -- '  `checkov` over the synthesized templates in `cdk-nag/synth/`.\n'
  printf -- '- **Cross-language**: `semgrep --config p/security-audit`.\n'

  if [ "$n_skip" -gt 0 ]; then
    printf '\n## Skipped checks\n\n'
    printf 'A missing optional tool is skipped, never failed. To enable:\n\n'
    printf '```\n'
    printf 'pipx install ruff\n'
    printf "pipx install 'bandit[toml]'   # the [toml] extra is required to read pyproject.toml\n"
    printf 'pipx install pip-audit\n'
    printf 'pipx install semgrep\n'
    printf 'pipx install cfn-lint\n'
    printf 'pipx install checkov\n'
    printf '```\n'
  fi

  if [ "$DIST_PLACEHOLDER" = 1 ]; then
    printf '\n## Notes\n\n'
    printf -- '- A frontend `dist/` was empty, so a placeholder `index.html` was created to let\n'
    printf -- '  `cdk synth` stage the S3 asset. Template output is unaffected by the asset contents.\n'
  fi

  printf '\n---\n\n'
  printf 'Regenerate with `npm run checks`, or `npm run checks:fix` to auto-format and apply safe\n'
  printf 'lint fixes. Full docs: [DEVELOPMENT.md](../DEVELOPMENT.md).\n'
} >"$SUMMARY"

say ""
say "${C_GREEN}Summary written:${C_RESET} out/SUMMARY.md"
printf '  %d checks — %d passed, %d with findings, %d skipped\n' \
  "$((total - n_note))" "$n_pass" "$n_find" "$n_skip"
say ""
say "${C_DIM}This runner always exits 0; findings are reported, not enforced.${C_RESET}"

# Unconditional success: see the header. Findings are data, not build failures.
exit 0
