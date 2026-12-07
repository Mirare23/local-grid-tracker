#!/usr/bin/env bash
# Runs ON THE VPS. The GitHub Actions workflow pipes it over SSH (`ssh vps bash -s`) with these
# variables prepended, so no secret ever appears in a command line or in shell history:
#   ENV_B64    base64 of the ENV_FILE secret (becomes .env)
#   REPO_URL   https clone URL of this repository
#   GH_TOKEN   short-lived workflow token, used only to fetch a private repo
#   APP_DIR    optional, defaults to ~/local-grid-tracker
set -euo pipefail

APP_DIR="${APP_DIR:-$HOME/local-grid-tracker}"
: "${ENV_B64:?ENV_B64 is not set}"
: "${REPO_URL:?REPO_URL is not set}"

log() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }

log "Checking prerequisites on $(hostname)"
command -v git >/dev/null    || { echo "git is not installed on the VPS"; exit 1; }
command -v docker >/dev/null || { echo "docker is not installed on the VPS"; exit 1; }
docker compose version       || { echo "the docker compose plugin is not installed"; exit 1; }
docker info >/dev/null 2>&1  || { echo "user $(id -un) cannot reach the Docker daemon (add it to the 'docker' group)"; exit 1; }

# The token goes in an HTTP header for these git calls only. It is never written to .git/config.
git_auth() {
  if [ -n "${GH_TOKEN:-}" ]; then
    local basic
    basic="$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')"
    git -c "http.https://github.com/.extraheader=AUTHORIZATION: basic $basic" "$@"
  else
    git "$@"
  fi
}

log "Preparing $APP_DIR"
mkdir -p "$APP_DIR/reports" "$APP_DIR/data/scans" "$APP_DIR/data/bot_scans"
cd "$APP_DIR"

log "Syncing code from origin/main"
if [ -d .git ]; then
  echo "Existing clone found; updating."
else
  # init + fetch instead of `git clone`, so it also works when the folder already holds
  # reports/, data/ or .env (clone refuses a non-empty directory).
  echo "No clone found; initialising."
  git init -q
  git symbolic-ref HEAD refs/heads/main
  git remote add origin "$REPO_URL"
fi
git remote set-url origin "$REPO_URL"
git_auth fetch --prune origin main
git reset --hard origin/main
echo "Deployed commit: $(git log -1 --format='%h %s (%an, %cr)')"

log "Writing .env (mode 600)"
umask 077
printf '%s' "$ENV_B64" | base64 -d > .env.tmp
# Let the containers run as this user so they can write to ./data and ./reports.
printf '\nAPP_UID=%s\nAPP_GID=%s\n' "$(id -u)" "$(id -g)" >> .env.tmp
mv -f .env.tmp .env
chmod 600 .env
unset ENV_B64 GH_TOKEN

log "Building and starting containers"
docker compose up -d --build --remove-orphans

log "Pruning dangling images"
docker image prune -f

# Give the services a moment so a crash loop shows up in the status below.
sleep 10

log "docker compose ps"
docker compose ps

log "docker compose logs --tail=20"
docker compose logs --tail=20 --no-color

expected="$(docker compose config --services | sort)"
running="$(docker compose ps --status running --services | sort)"
if [ "$expected" != "$running" ]; then
  echo
  echo "::error::Not every service is running. Expected: $(echo $expected) | Running: $(echo $running)"
  exit 1
fi
log "Deploy finished: all services running"
