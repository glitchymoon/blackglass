#!/bin/sh
# pre-push hook: changes reach main through pull requests. Git passes one line per ref on stdin.
# Creating main on an empty remote is allowed, so the very first push works.
zero=0000000000000000000000000000000000000000
while read -r _local_ref _local_sha remote_ref remote_sha; do
    if [ "$remote_ref" = "refs/heads/main" ] && [ "$remote_sha" != "$zero" ]; then
        echo "Pushing directly to main is blocked. Push a branch and open a pull request." >&2
        exit 1
    fi
done
