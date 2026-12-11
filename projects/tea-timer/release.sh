#!/usr/bin/env bash
# idle-code's test project: tag the next patch version on main and push the tag. Runs in a worktree of main.
set -euo pipefail
last=$(git tag --list 'v*' --sort=-v:refname | head -1)
last=${last:-v0.1.0}
IFS=. read -r maj min pat <<<"${last#v}"
next="v$maj.$min.$((pat + 1))"
git tag "$next"
git push -q origin "$next"
echo "Released $next"
