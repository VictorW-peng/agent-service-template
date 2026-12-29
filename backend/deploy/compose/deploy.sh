#!/usr/bin/env bash
set -euo pipefail

stage=${1:-deploy}
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

fail() {
    printf '%s: %s\n' "$stage" "$1" >&2
    exit 1
}

usage() {
    fail 'usage: bash deploy.sh prepare (--pull | --load FILE) | check | db-prepare | db-migrate | admin-init | activate'
}

# Treat the release as data. Never evaluate its contents or inherit an alternate image.
unset RELEASE_NAME RELEASE_VERSION RELEASE_COMMIT RELEASE_IMAGE BASELINE_VERSION BASELINE_COMMIT
[[ -f $root/release.env ]] || fail 'missing release.env'
while IFS='=' read -r key value; do
    case "$key" in
        RELEASE_NAME|RELEASE_VERSION|RELEASE_COMMIT|RELEASE_IMAGE|BASELINE_VERSION|BASELINE_COMMIT)
            [[ ! -v $key && -n $value ]] || fail 'duplicate or empty release field'
            export "$key=$value" ;;
        *) fail 'unknown release field' ;;
    esac
done < "$root/release.env"

version='^[0-9]+\.[0-9]+\.[0-9]+$'
revision='^[0-9a-f]{40}([0-9a-f]{24})?$'
[[ ${RELEASE_NAME:-} =~ ^[a-z0-9]+(-[a-z0-9]+)*$ &&
   ${RELEASE_VERSION:-} =~ $version && ${BASELINE_VERSION:-} =~ $version &&
   ${RELEASE_COMMIT:-} =~ $revision && ${BASELINE_COMMIT:-} =~ $revision &&
   ${RELEASE_IMAGE:-} =~ ^[a-z0-9][a-z0-9._:/-]+$ &&
   $RELEASE_IMAGE == */"$RELEASE_NAME:$RELEASE_VERSION" ]] || fail 'invalid release.env'

verify_image() {
    local labels format
    format='{{index .Config.Labels "io.agentos.image.role"}}'
    format+=' {{index .Config.Labels "org.opencontainers.image.title"}}'
    format+=' {{index .Config.Labels "org.opencontainers.image.version"}}'
    format+=' {{index .Config.Labels "org.opencontainers.image.revision"}}'
    format+=' {{index .Config.Labels "io.agentos.template.version"}}'
    format+=' {{index .Config.Labels "io.agentos.template.revision"}}'
    labels=$(docker image inspect --format "$format" "$RELEASE_IMAGE") ||
        fail 'image unavailable, run prepare first'
    [[ $labels == "backend $RELEASE_NAME $RELEASE_VERSION $RELEASE_COMMIT $BASELINE_VERSION $BASELINE_COMMIT" ]] ||
        fail 'image role, application, revision or template baseline mismatch'
}

files=(-f "$root/compose.yaml")
compose() {
    docker compose -p "$RELEASE_NAME" --env-file /dev/null "${files[@]}" "$@"
}

configuration() {
    verify_image
    if [[ -v APP_ENV_FILE ]]; then
        [[ $APP_ENV_FILE == /* && -f $APP_ENV_FILE && -r $APP_ENV_FILE ]] ||
            fail 'set APP_ENV_FILE to an absolute readable production configuration path'
        files+=(-f "$root/compose.file.yaml")
    fi
    if [[ -v AGENT_CERT_DIR ]]; then
        [[ $AGENT_CERT_DIR == /* && -d $AGENT_CERT_DIR ]] || fail 'invalid AGENT_CERT_DIR'
        files+=(-f "$root/compose.certificates.yaml")
    fi
    export AGENT_TARGET_DIR=${AGENT_TARGET_DIR:-"${root%/*}/.startup/targets"}
    [[ $AGENT_TARGET_DIR == /* && -d $AGENT_TARGET_DIR && ! -L $AGENT_TARGET_DIR ]] ||
        fail 'set AGENT_TARGET_DIR to the approved binding directory'
    compose config --quiet || fail 'invalid Compose configuration'
}

check() {
    configuration
    # Only show the application's sanitized preflight diagnostics.
    compose run --rm --no-deps -T --pull never app .venv/bin/python -m app.serve --check \
        --host 0.0.0.0 --port 8000 --expected-name "$RELEASE_NAME" --expected-version "$RELEASE_VERSION" \
        </dev/null 2>&1 | sed -n '/^serve\.py: error: /p' >&2 ||
        fail 'preflight failed, check production settings, access policy and workspace'
}

case "$stage" in
    prepare)
        if [[ $# == 2 && $2 == --pull ]]; then
            docker pull "$RELEASE_IMAGE" || fail 'cannot pull target image'
        elif [[ $# == 3 && $2 == --load && -f $3 ]]; then
            loaded=$(docker load --input "$3") || fail 'cannot import image archive'
            [[ $loaded == "Loaded image: $RELEASE_IMAGE" ]] || fail 'archive image reference mismatch'
        else
            usage
        fi
        verify_image ;;
    db-prepare|db-migrate|admin-init)
        [[ $# == 1 ]] || usage
        configuration
        if [[ $stage == admin-init ]]; then
            [[ ${FIRST_ADMIN_FILE:-} == /* && -f $FIRST_ADMIN_FILE ]] || fail 'provide FIRST_ADMIN_FILE'
            files+=(-f "$root/compose.admin.yaml")
        else
            files+=(-f "$root/compose.prepare.yaml")
        fi
        compose run --rm --no-deps -T --pull never app .venv/bin/python -B -m app.startup "$stage" production --json </dev/null ;;
    check|activate)
        [[ $# == 1 ]] || usage
        check
        if [[ $stage == activate ]]; then
            verify_image
            compose up -d --no-build --pull never --force-recreate --wait --wait-timeout 120 app ||
                fail 'deployment failed, check Compose ps and logs before rollback'
        fi ;;
    *) usage ;;
esac
