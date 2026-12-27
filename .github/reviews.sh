#!/usr/bin/env bash
# Keep the entire private checkout outside the public source tree and Pages artifact.
set -euo pipefail
umask 077
: "${RUNNER_TEMP:?}" "${REVIEW_STORE_KEY:?}"
store="$RUNNER_TEMP/review-store"
repo=git@github.com:pavel-vel/the-constantinopolitan-reviews.git
key=$(mktemp "$RUNNER_TEMP/identity.XXXXXXXX")
trap 'unlink "$key"' EXIT
printf '%s\n' "$REVIEW_STORE_KEY" > "$key"
unset REVIEW_STORE_KEY
# Pin GitHub's published Ed25519 host key, independent of the network at run time.
printf '%s\n' 'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl' > "$key.hosts"
trap 'unlink "$key"; unlink "$key.hosts"' EXIT
export GIT_SSH_COMMAND="ssh -F /dev/null -i '$key' -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile='$key.hosts'"
case "$1" in
  load)
    git clone --quiet --single-branch --branch main --depth 1 "$repo" "$store"
    test -f "$store/slack-review.json" && test ! -L "$store/slack-review.json" || exit 1
    git -C "$store" push --dry-run --quiet "$repo" HEAD:refs/heads/main
    echo "REVIEW_FILE=$store/slack-review.json" >> "$GITHUB_ENV"
    ;;
  save)
    git -C "$store" add -- slack-review.json
    for file in source-health.json review-backlog.json source-baselines.json news-usage.json; do
      if test -f "$store/$file"; then
        git -C "$store" add -- "$file"
      fi
    done
    if ! git -C "$store" diff --cached --quiet; then
      git -C "$store" -c user.name='github-actions[bot]' \
        -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
        commit --quiet -m 'Save editorial decisions and delivery receipts'
      git -C "$store" push --quiet "$repo" HEAD:refs/heads/main
    fi
    ;;
  *) exit 2 ;;
esac
