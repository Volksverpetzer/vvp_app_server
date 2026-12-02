#!/usr/bin/env bash
# Deploy an image to a Scaleway Serverless Container and wait for the result.
#
#   scripts/scaleway-deploy.sh <label> <container-id> <image>
#
# Env: SCW_SECRET_KEY, SCW_REGION (required); SCW_API_URL,
# SCW_WAIT_TIMEOUT (seconds for the whole deploy, default 900),
# SCW_POLL_INTERVAL (default 10), SCW_READY_GRACE (default 30),
# SCW_REQUEST_TIMEOUT (seconds per HTTP request, default 30).
#
# A PATCH returns at once while Scaleway keeps rolling the container out, so
# a PATCH from the next run would get "409 resource is in a transient state",
# and a container that never comes up would still leave the job green.
# So: wait until the container is idle, PATCH it, then wait until it is
# "ready" again and fail if it ends in "error". All three phases share one
# deadline, so a deploy never takes longer than SCW_WAIT_TIMEOUT (plus at
# most one request timeout).
#
# Status values: scaleway-sdk-go api/container/v1beta1 ContainerStatus.
set -euo pipefail

label=$1
container_id=$2
image=$3

: "${SCW_SECRET_KEY:?SCW_SECRET_KEY is not set}"
: "${SCW_REGION:?SCW_REGION is not set}"
api_url=${SCW_API_URL:-https://api.scaleway.com}
timeout=${SCW_WAIT_TIMEOUT:-900}
interval=${SCW_POLL_INTERVAL:-10}
request_timeout=${SCW_REQUEST_TIMEOUT:-30}
# A PATCH that answers "ready" may not have flipped the status yet: only
# trust "ready" once a rollout state was seen or after this grace period.
grace=${SCW_READY_GRACE:-30}

url="$api_url/containers/v1beta1/regions/$SCW_REGION/containers/$container_id"
deadline=$((SECONDS + ${timeout%.*}))

api() {
    # Prints the body; returns curl's status (22 on HTTP >= 400, 28 on timeout).
    curl --silent --show-error --fail-with-body \
        --connect-timeout 10 --max-time "$request_timeout" \
        -H "X-Auth-Token: $SCW_SECRET_KEY" \
        -H "Content-Type: application/json" "$@" "$url"
}

status_of() { jq -r '.status // "unknown"' <<<"$1"; }

timed_out() { ((SECONDS >= deadline)); }

wait_until_idle() {
    local body status
    while true; do
        body=$(api) || { echo "::error::$label: reading the container failed: $body"; exit 1; }
        status=$(status_of "$body")
        case $status in
            ready | error | created) return 0 ;;
            locked)
                # "Resource cannot be modified" (e.g. an account lock):
                # waiting won't help and a PATCH would be rejected.
                echo "::error::$label: container is locked and cannot be modified; not deploying"
                exit 1
                ;;
        esac
        if timed_out; then
            echo "::error::$label: container still '$status' after ${timeout}s; not deploying"
            exit 1
        fi
        echo "$label: container is '$status', waiting before deploying…"
        sleep "$interval"
    done
}

patch_image() {
    local body payload
    payload=$(jq -nc --arg image "$image" '{registry_image: $image}')
    while true; do
        # Never start a rollout once the deadline has passed (a slow GET or
        # a retry's sleep may have used it up): the job would fail right
        # after while the rollout keeps going.
        if timed_out; then
            echo "::error::$label: deadline of ${timeout}s reached before the container could be updated; not deploying" >&2
            exit 1
        fi
        if body=$(api -X PATCH -d "$payload"); then
            status_of "$body"
            return 0
        fi
        # Lost a race with another rollout: wait and retry until the deadline.
        if [[ $(jq -r '.type // empty' <<<"$body" 2>/dev/null) == transient_state ]] && ! timed_out; then
            echo "$label: container became busy, retrying…" >&2
            sleep "$interval"
            continue
        fi
        echo "::error::$label: deploy request failed: $body" >&2
        exit 1
    done
}

wait_until_ready() {
    local status=$1 patched_at=$SECONDS seen_rollout=false body
    while true; do
        case $status in
            error)
                body=$(api) || true
                echo "::error::$label: container failed to start: $(jq -r '.error_message // "no error message"' <<<"$body" 2>/dev/null)"
                exit 1
                ;;
            ready)
                if $seen_rollout || ((SECONDS - patched_at >= grace)); then
                    echo "$label: container is ready"
                    return 0
                fi
                ;;
            *) seen_rollout=true ;;
        esac
        if timed_out; then
            echo "::error::$label: container still '$status' after ${timeout}s"
            exit 1
        fi
        sleep "$interval"
        body=$(api) || { echo "::error::$label: reading the container failed: $body"; exit 1; }
        status=$(status_of "$body")
        echo "$label: container is '$status'"
    done
}

wait_until_idle
echo "$label: deploying"
status=$(patch_image)
wait_until_ready "$status"
