#!/usr/bin/env bash
# =============================================================================
# install.sh — Install the `expiry` CLI on the host (EC2 instance)
#
# Run as root or with sudo:
#   sudo bash install.sh
#
# This lets any user on the machine run `expiry add / list / remove`
# and those entries are shared with the Docker scheduler.
# =============================================================================

set -euo pipefail

APP_DIR="/opt/expiry-reminder"
BIN_PATH="/usr/local/bin/expiry"

echo "──────────────────────────────────────────────"
echo "  Expiry Reminder — Host CLI Installer"
echo "──────────────────────────────────────────────"

# Check running as root
if [[ $EUID -ne 0 ]]; then
    echo "ERROR: Please run as root: sudo bash install.sh"
    exit 1
fi

# Install Python3 + pip if missing
if ! dpkg -s python3-venv &>/dev/null; then
    echo "→ Installing Python dependencies..."
    apt-get update -qq
    apt-get install -y python3 python3-venv python3-pip
fi

# Install Python dependencies
echo "→ Installing Python dependencies..."
echo "→ Setting up Python virtual environment..."

VENV_DIR="${APP_DIR}/venv"

apt-get update -qq
apt-get install -y python3-venv

python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --quiet requests pyyaml

# Create directory structure
echo "→ Creating directories..."
mkdir -p "${APP_DIR}/data"
mkdir -p "${APP_DIR}/config"

# Copy app script
echo "→ Installing expiry.py..."
cp "$(dirname "$0")/expiry.py" "${APP_DIR}/expiry.py"
chmod 755 "${APP_DIR}/expiry.py"

# Permissions: data dir writable by all users so anyone can add reminders
# Config dir readable by all but only writable by root
chmod 777 "${APP_DIR}/data"
chmod 755 "${APP_DIR}/config"

# Create the /usr/local/bin/expiry wrapper
echo "→ Creating CLI wrapper at ${BIN_PATH}..."
cat > "${BIN_PATH}" << 'EOF'
#!/usr/bin/env bash
# expiry CLI wrapper — writes to shared DB accessible by the Docker scheduler
export EXPIRY_DB="/opt/expiry-reminder/data/reminders.db"
export EXPIRY_CONFIG="/opt/expiry-reminder/config/config.yaml"
exec /opt/expiry-reminder/venv/bin/python /opt/expiry-reminder/expiry.py "$@"
EOF
chmod +x "${BIN_PATH}"

# Copy example config if none exists yet
if [[ ! -f "${APP_DIR}/config/config.yaml" ]]; then
    echo "→ Copying example config..."
    cp "$(dirname "$0")/config.example.yaml" "${APP_DIR}/config/config.yaml"
    echo ""
    echo "  ⚠  ACTION REQUIRED: Edit ${APP_DIR}/config/config.yaml"
    echo "     and fill in your Entra credentials and email addresses."
else
    echo "→ Config already exists at ${APP_DIR}/config/config.yaml — leaving untouched."
fi

echo ""
echo "──────────────────────────────────────────────"
echo "  Installation complete!"
echo ""
echo "  Quick start:"
echo "    expiry add \"SSL cert prod.example.com\" 2026-12-31"
echo "    expiry list"
echo "    expiry check --dry-run"
echo "──────────────────────────────────────────────"
