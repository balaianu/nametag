#!/usr/bin/env bash
# nametag session-start injection hook — POSIX shim.
#
# The logic lives in the package (nametag.inject: stdlib-only, platform-neutral)
# so that any agent on any OS can wire it directly:
#
#   python -m nametag.inject SessionStart        # or: nametag-inject SessionStart
#
# This shim exists for hook systems that invoke shell scripts. It adds one
# layer the module cannot give itself: a wall-clock timeout, on platforms that
# have timeout(1). The module never blocks by design (read-only open, sqlite
# timeout, every failure degrading to an empty injection); the guard is
# defense in depth for a hook that must never cost a session.
#
# stdin:  hook event JSON (unused by the module, which deliberately does not
#         read it — reading would block manual invocations for no benefit)
# stdout: JSON with hookSpecificOutput.additionalContext, or {} on any failure

set -uo pipefail

EVENT="${1:-SessionStart}"

if command -v nametag-inject >/dev/null 2>&1; then
    CMD=(nametag-inject)
else
    CMD=(python3 -m nametag.inject)
fi

if command -v timeout >/dev/null 2>&1; then
    timeout 5 "${CMD[@]}" "$EVENT" || echo '{}'
else
    # macOS lacks GNU timeout by default; the module's own sqlite timeout and
    # never-block design carry the guarantee there.
    "${CMD[@]}" "$EVENT" || echo '{}'
fi
