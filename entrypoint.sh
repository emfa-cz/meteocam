#!/bin/bash
set -e

# Default PUID and PGID to 0 (root) if not set
PUID=${PUID:-0}
PGID=${PGID:-0}

# If running as root, skip user creation
if [ "$PUID" = "0" ] && [ "$PGID" = "0" ]; then
    exec "$@"
fi

# Create app user if it doesn't exist
if ! id -u appuser > /dev/null 2>&1; then
    groupadd -g "$PGID" appgroup
    useradd -u "$PUID" -g "$PGID" -d /app -s /bin/bash appuser
fi

# Update existing user's UID/GID if they differ
CURRENT_UID=$(id -u appuser 2>/dev/null || echo 0)
CURRENT_GID=$(id -g appuser 2>/dev/null || echo 0)

if [ "$CURRENT_UID" != "$PUID" ] || [ "$CURRENT_GID" != "$PGID" ]; then
    groupmod -g "$PGID" appgroup 2>/dev/null || true
    usermod -u "$PUID" -g "$PGID" appuser 2>/dev/null || true
fi

# Set ownership of directories (ignore errors for NFS/read-only mounts).
# Only recurse when something is actually owned by a different user/group:
# a full chown -R over week-old capture/timelapse trees can take minutes on
# every restart even though the app already owns everything it created.
needs_chown() {
    local dir="$1" wrong
    [ -e "$dir" ] || return 1
    # Check the directory and a couple of levels of entries (job folders,
    # date folders, files). If inspection fails, fall back to chown.
    if ! wrong=$(find "$dir" -maxdepth 2 \( ! -uid "$PUID" -o ! -gid "$PGID" \) -print -quit 2>/dev/null); then
        return 0
    fi
    [ -n "$wrong" ]
}

for dir in /app/data /app/import-staging /captures /timelapses /imports; do
    if needs_chown "$dir"; then
        echo "Fixing ownership of $dir for $PUID:$PGID" >&2
        chown -R "$PUID:$PGID" "$dir" 2>/dev/null || true
    fi
done

# Add appuser to the video group for V4L2 device access
if getent group video > /dev/null 2>&1; then
    usermod -aG video appuser 2>/dev/null || true
fi

# Switch to app user and execute the command
exec gosu appuser "$@"
