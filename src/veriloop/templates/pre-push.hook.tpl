#!/usr/bin/env sh
# Installed by veriloop init --with-hook
# Runs fast deterministic guardrails before pushing.

if ! command -v veriloop >/dev/null 2>&1; then
  echo "[veriloop] CLI not found on PATH; skipping pre-push check (fail-open)." >&2
  exit 0
fi

is_zero_sha() {
  case "$1" in
    ""|*[!0]*) return 1 ;;
    *) return 0 ;;
  esac
}

is_hex_sha() {
  case "$1" in
    ""|*[!0-9a-fA-F]*) return 1 ;;
  esac
  case "${#1}" in
    40|64) return 0 ;;
    *) return 1 ;;
  esac
}

cr=$(printf '\r')
saw_input=0
ran_default=0

if [ ! -t 0 ]; then
  while read -r local_ref local_sha remote_ref remote_sha || [ -n "$local_ref" ]; do
    local_ref="${local_ref%%"$cr"*}"
    local_sha="${local_sha%%"$cr"*}"
    remote_ref="${remote_ref%%"$cr"*}"
    remote_sha="${remote_sha%%"$cr"*}"

    if [ -z "$local_ref" ] && [ -z "$local_sha" ]; then
      continue
    fi
    saw_input=1

    # Skip branch/tag delete pushes (local_sha is all zeros)
    if is_zero_sha "$local_sha"; then
      continue
    fi

    if is_hex_sha "$remote_sha" && ! is_zero_sha "$remote_sha" && git rev-parse --verify --quiet "${remote_sha}^{commit}" >/dev/null 2>&1; then
      veriloop check --fast --base "$remote_sha" </dev/null
      rc=$?
      if [ "$rc" -ne 0 ]; then
        exit "$rc"
      fi
    elif [ "$ran_default" -eq 0 ]; then
      ran_default=1
      veriloop check --fast </dev/null
      rc=$?
      if [ "$rc" -ne 0 ]; then
        exit "$rc"
      fi
    fi
  done
fi

if [ "$saw_input" -eq 0 ]; then
  veriloop check --fast
  exit $?
fi

exit 0
