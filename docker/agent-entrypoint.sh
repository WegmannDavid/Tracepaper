#!/bin/sh
# Starts the agent's container: the home folder is a volume that outlives the image, so the
# skill in it is a link to the image's, which is then always this image's version.
set -e
mkdir -p "$HOME/.claude/skills"
ln -sfn /opt/tracepaper/skill "$HOME/.claude/skills/tracepaper"
exec "$@"
