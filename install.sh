#!/usr/bin/env bash
# ==============================================================================
# MUSIC BOT ALL-IN-ONE INSTALLER & MANAGER
# Developer: Gamer Aditya
# Repository: https://github.com/GAMERADITYA764/music-bot
# ==============================================================================

set -u
set -o pipefail

# ------------------------------------------------------------------------------
# CONSTANTS & DEFAULTS
# ------------------------------------------------------------------------------
readonly REPO_URL="https://github.com/GAMERADITYA764/music-bot.git"
readonly SERVICE_NAME="musicbot"
readonly SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
readonly DEFAULT_INSTALL_DIR="/opt/music-bot"
readonly DEFAULT_BOT_USER="musicbot"
readonly STATE_DIR="/etc/music-bot"
readonly STATE_FILE="${STATE_DIR}/manager.conf"
readonly LOG_DIR="/var/log/music-bot"
readonly BOT_LOG_FILE="${LOG_DIR}/bot.log"
readonly MANAGER_LOG_FILE="${LOG_DIR}/manager.log"
readonly BACKUP_ROOT="/var/backups/music-bot"
readonly RUN_DIR="/run/music-bot"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
SCRIPT_PATH="${SCRIPT_DIR}/$(basename "${BASH_SOURCE[0]}")"

# Mutable runtime state
INSTALL_DIR="${MUSICBOT_INSTALL_DIR:-$DEFAULT_INSTALL_DIR}"
ENTRY_FILE="bot.py"
DEP_FILE="requirements.txt"
SERVICE_USER="$DEFAULT_BOT_USER"
OS_ID="unknown"
OS_VERSION="unknown"
OS_LIKE=""
OS_PRETTY="Unknown Linux"
PKG_MGR="unknown"
HAS_SYSTEMD=0
HAS_SUDO=0

# Interrupted installation tracking
INSTALL_IN_PROGRESS=0
TMP_WORK_DIR=""
CREATED_INSTALL_DIR=0

# ------------------------------------------------------------------------------
# TERMINAL COLORS (RESPECTS NO_COLOR & NON-TTY TERMINALS)
# ------------------------------------------------------------------------------
init_colors() {
    if [[ -n "${NO_COLOR:-}" ]] || [[ "${TERM:-}" == "dumb" ]] || [[ ! -t 1 ]]; then
        C_RESET=""
        C_BOLD=""
        C_DIM=""
        C_RED=""
        C_GREEN=""
        C_YELLOW=""
        C_BLUE=""
        C_MAGENTA=""
        C_CYAN=""
        C_WHITE=""
    else
        C_RESET=$'\033[0m'
        C_BOLD=$'\033[1m'
        C_DIM=$'\033[2m'
        C_RED=$'\033[1;31m'
        C_GREEN=$'\033[1;32m'
        C_YELLOW=$'\033[1;33m'
        C_BLUE=$'\033[1;34m'
        C_MAGENTA=$'\033[1;35m'
        C_CYAN=$'\033[1;36m'
        C_WHITE=$'\033[1;37m'
    fi
}

init_colors

# ------------------------------------------------------------------------------
# LOGGING & SAFE OUTPUT HELPERS (NEVER LOG SECRETS)
# ------------------------------------------------------------------------------
audit_log() {
    local level="$1"
    local msg="$2"
    local ts
    ts="$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null || echo 'unknown-time')"
    if [[ -d "$LOG_DIR" ]] && [[ -w "$LOG_DIR" ]]; then
        printf '[%s] [%s] %s\n' "$ts" "$level" "$msg" >> "$MANAGER_LOG_FILE" 2>/dev/null || true
    elif [[ $EUID -eq 0 ]]; then
        mkdir -p "$LOG_DIR" 2>/dev/null || true
        chmod 750 "$LOG_DIR" 2>/dev/null || true
        printf '[%s] [%s] %s\n' "$ts" "$level" "$msg" >> "$MANAGER_LOG_FILE" 2>/dev/null || true
    fi
}

log_info() {
    printf '%s[INFO]%s %s\n' "$C_CYAN" "$C_RESET" "$1"
}

log_ok() {
    printf '%s[SUCCESS]%s %s\n' "$C_GREEN" "$C_RESET" "$1"
}

log_warn() {
    printf '%s[WARN]%s %s\n' "$C_YELLOW" "$C_RESET" "$1"
}

log_err() {
    printf '%s[ERROR]%s %s\n' "$C_RED" "$C_RESET" "$1" >&2
}

log_step() {
    printf '\n%s==> %s%s\n' "$C_BLUE" "$1" "$C_RESET"
}

pause_prompt() {
    printf '\n%sPress Enter to continue...%s' "$C_DIM" "$C_RESET"
    read -r _ || true
}

confirm_prompt() {
    local prompt_text="$1"
    local default_no="${2:-Y}"
    local reply=""
    printf '%s' "$prompt_text"
    read -r reply || true
    reply="${reply//[[:space:]]/}"
    if [[ "$default_no" == "N" ]]; then
        # Default Yes
        [[ -z "$reply" || "$reply" =~ ^[Yy]([Ee][Ss])?$ ]]
    else
        # Default No
        [[ "$reply" =~ ^[Yy]([Ee][Ss])?$ ]]
    fi
}

# ------------------------------------------------------------------------------
# SIGNAL & INTERRUPT HANDLERS
# ------------------------------------------------------------------------------
cleanup_on_interrupt() {
    printf '\n'
    if [[ "$INSTALL_IN_PROGRESS" -eq 1 ]]; then
        log_warn "Installation interrupted! Cleaning up temporary files..."
        if [[ -n "$TMP_WORK_DIR" && -d "$TMP_WORK_DIR" ]]; then
            rm -rf -- "$TMP_WORK_DIR"
        fi
        if [[ "$CREATED_INSTALL_DIR" -eq 1 && -d "$INSTALL_DIR" && ! -f "${INSTALL_DIR}/.env" ]]; then
            rm -rf -- "$INSTALL_DIR"
            log_info "Removed incomplete installation directory: $INSTALL_DIR"
        fi
        audit_log "WARN" "Installation interrupted and partial temporary artifacts cleaned up."
    fi
    exit 130
}

trap cleanup_on_interrupt INT TERM

# ------------------------------------------------------------------------------
# PRIVILEGE & SYSTEM DETECTION
# ------------------------------------------------------------------------------
ensure_root() {
    if [[ $EUID -eq 0 ]]; then
        HAS_SUDO=1
        return 0
    fi

    if command -v sudo >/dev/null 2>&1; then
        log_warn "Root privileges are required for Music Bot management."
        log_info "Elevating via sudo..."
        exec sudo -E bash "$SCRIPT_PATH" "$@"
    else
        log_err "This script must be run as root (e.g., sudo ./install.sh)."
        exit 1
    fi
}

detect_system() {
    if [[ -f /etc/os-release ]]; then
        # Safe key=value parsing without sourcing arbitrary code
        OS_ID="$(grep -E '^ID=' /etc/os-release | head -n1 | cut -d= -f2- | tr -d '"' | tr -d "'")"
        OS_VERSION="$(grep -E '^VERSION_ID=' /etc/os-release | head -n1 | cut -d= -f2- | tr -d '"' | tr -d "'")"
        OS_LIKE="$(grep -E '^ID_LIKE=' /etc/os-release | head -n1 | cut -d= -f2- | tr -d '"' | tr -d "'")"
        OS_PRETTY="$(grep -E '^PRETTY_NAME=' /etc/os-release | head -n1 | cut -d= -f2- | tr -d '"' | tr -d "'")"
    fi

    if command -v apt-get >/dev/null 2>&1; then
        PKG_MGR="apt-get"
    elif command -v dnf >/dev/null 2>&1; then
        PKG_MGR="dnf"
    elif command -v yum >/dev/null 2>&1; then
        PKG_MGR="yum"
    elif command -v pacman >/dev/null 2>&1; then
        PKG_MGR="pacman"
    elif command -v apk >/dev/null 2>&1; then
        PKG_MGR="apk"
    else
        PKG_MGR="unknown"
    fi

    if [[ -d /run/systemd/system ]] && command -v systemctl >/dev/null 2>&1 && systemctl list-units >/dev/null 2>&1; then
        HAS_SYSTEMD=1
    else
        HAS_SYSTEMD=0
    fi
}

check_disk_space() {
    local target_dir="${1:-/opt}"
    local probe_dir="$target_dir"
    while [[ ! -d "$probe_dir" && "$probe_dir" != "/" ]]; do
        probe_dir="$(dirname "$probe_dir")"
    done
    local avail_mb
    avail_mb="$(df -Pm "$probe_dir" 2>/dev/null | awk 'NR==2 {print $4}')"
    if [[ -z "$avail_mb" || ! "$avail_mb" =~ ^[0-9]+$ ]]; then
        log_warn "Could not determine free disk space on $probe_dir."
        return 0
    fi
    if (( avail_mb < 250 )); then
        log_err "Insufficient disk space (${avail_mb} MB available on ${probe_dir}; at least 250 MB required)."
        return 1
    elif (( avail_mb < 600 )); then
        log_warn "Low disk space: ${avail_mb} MB free on ${probe_dir} (recommended >= 600 MB)."
    else
        log_info "Disk Space: ${avail_mb} MB available on ${probe_dir}"
    fi
    return 0
}

check_internet() {
    if command -v curl >/dev/null 2>&1; then
        if curl -fsSLI --connect-timeout 6 --max-time 10 "https://github.com" >/dev/null 2>&1; then
            log_info "Internet Connectivity: Online"
            return 0
        fi
    fi
    if command -v python3 >/dev/null 2>&1; then
        if python3 -c "import urllib.request; urllib.request.urlopen('https://github.com', timeout=8)" >/dev/null 2>&1; then
            log_info "Internet Connectivity: Online"
            return 0
        fi
    fi
    if getent hosts github.com >/dev/null 2>&1; then
        log_warn "DNS resolved github.com, but HTTPS check failed or curl is not installed yet."
        return 0
    fi
    log_err "Internet connectivity check failed (cannot reach https://github.com)."
    return 1
}

# ------------------------------------------------------------------------------
# STATE PERSISTENCE
# ------------------------------------------------------------------------------
save_state() {
    mkdir -p "$STATE_DIR"
    chmod 755 "$STATE_DIR"
    cat > "$STATE_FILE" <<EOF
INSTALL_DIR="${INSTALL_DIR}"
ENTRY_FILE="${ENTRY_FILE}"
DEP_FILE="${DEP_FILE}"
SERVICE_USER="${SERVICE_USER}"
EOF
    chmod 644 "$STATE_FILE"
}

read_state_key() {
    local key="$1"
    local file="$2"
    grep -E "^${key}=" "$file" 2>/dev/null | head -n1 | cut -d= -f2- | sed 's/^"//; s/"$//'
}

load_state() {
    if [[ -f "$STATE_FILE" ]]; then
        local val
        val="$(read_state_key INSTALL_DIR "$STATE_FILE")"
        [[ -n "$val" ]] && INSTALL_DIR="$val"
        val="$(read_state_key ENTRY_FILE "$STATE_FILE")"
        [[ -n "$val" ]] && ENTRY_FILE="$val"
        val="$(read_state_key DEP_FILE "$STATE_FILE")"
        [[ -n "$val" ]] && DEP_FILE="$val"
        val="$(read_state_key SERVICE_USER "$STATE_FILE")"
        [[ -n "$val" ]] && SERVICE_USER="$val"
        return 0
    fi

    # Auto-detect existing installation if state file missing
    if [[ -f "${DEFAULT_INSTALL_DIR}/bot.py" ]]; then
        INSTALL_DIR="$DEFAULT_INSTALL_DIR"
        return 0
    elif [[ -f "${SCRIPT_DIR}/bot.py" && -d "${SCRIPT_DIR}/.venv" ]]; then
        INSTALL_DIR="$SCRIPT_DIR"
        return 0
    fi
    return 1
}

is_installed() {
    load_state >/dev/null 2>&1 || true
    [[ -d "$INSTALL_DIR" && -f "${INSTALL_DIR}/${ENTRY_FILE}" ]]
}

get_python_exec() {
    if command -v python3 >/dev/null 2>&1; then
        command -v python3
    elif [[ -x "${INSTALL_DIR}/.venv/bin/python3" ]]; then
        echo "${INSTALL_DIR}/.venv/bin/python3"
    elif [[ -x "${INSTALL_DIR}/venv/bin/python3" ]]; then
        echo "${INSTALL_DIR}/venv/bin/python3"
    else
        echo ""
    fi
}

get_system_python() {
    command -v python3 2>/dev/null || echo ""
}

safe_git() {
    git -c "safe.directory=${INSTALL_DIR}" -C "$INSTALL_DIR" "$@"
}

# ------------------------------------------------------------------------------
# REPOSITORY INSPECTION & SERVICE USER HELPERS
# ------------------------------------------------------------------------------
detect_entry_file() {
    local dir="$1"
    local candidate
    for candidate in bot.py main.py app.py run.py start.py; do
        if [[ -f "${dir}/${candidate}" ]] && grep -qE "discord|commands\.Bot|bot\.start" "${dir}/${candidate}" 2>/dev/null; then
            echo "$candidate"
            return 0
        fi
    done

    local found
    found="$(grep -lE "discord\.Client|commands\.Bot" "${dir}"/*.py 2>/dev/null | head -n1 || true)"
    if [[ -n "$found" ]]; then
        basename "$found"
        return 0
    fi

    echo "bot.py"
}

detect_dep_file() {
    local dir="$1"
    local candidate
    for candidate in requirements.txt requirements-prod.txt; do
        if [[ -f "${dir}/${candidate}" ]]; then
            echo "$candidate"
            return 0
        fi
    done
    echo "requirements.txt"
}

ensure_bot_user() {
    # Use a dedicated non-root user for service execution when available
    if id -u "$DEFAULT_BOT_USER" >/dev/null 2>&1; then
        SERVICE_USER="$DEFAULT_BOT_USER"
        return 0
    fi

    if command -v useradd >/dev/null 2>&1; then
        local nologin_shell="/usr/sbin/nologin"
        [[ -x "$nologin_shell" ]] || nologin_shell="/sbin/nologin"
        [[ -x "$nologin_shell" ]] || nologin_shell="/bin/false"
        if useradd --system --home-dir "$INSTALL_DIR" --shell "$nologin_shell" --user-group "$DEFAULT_BOT_USER" 2>/dev/null; then
            SERVICE_USER="$DEFAULT_BOT_USER"
            return 0
        fi
    elif command -v adduser >/dev/null 2>&1; then
        if adduser --system --group --home "$INSTALL_DIR" --no-create-home --shell /bin/false "$DEFAULT_BOT_USER" 2>/dev/null; then
            SERVICE_USER="$DEFAULT_BOT_USER"
            return 0
        fi
    fi

    # Fallback if container lacks useradd/adduser
    if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]] && id -u "${SUDO_USER}" >/dev/null 2>&1; then
        SERVICE_USER="$SUDO_USER"
    else
        SERVICE_USER="root"
    fi
}

fix_permissions() {
    mkdir -p "$LOG_DIR" "$RUN_DIR"
    if id -u "$SERVICE_USER" >/dev/null 2>&1; then
        chown -R "${SERVICE_USER}:${SERVICE_USER}" "$INSTALL_DIR" "$LOG_DIR" "$RUN_DIR" 2>/dev/null || \
            chown -R "${SERVICE_USER}" "$INSTALL_DIR" "$LOG_DIR" "$RUN_DIR" 2>/dev/null || true
    fi
    chmod 750 "$LOG_DIR" 2>/dev/null || true
    if [[ -f "${INSTALL_DIR}/.env" ]]; then
        chmod 600 "${INSTALL_DIR}/.env"
    fi
    if [[ -f "${INSTALL_DIR}/install.sh" ]]; then
        chmod +x "${INSTALL_DIR}/install.sh"
    fi
    if [[ -f "${INSTALL_DIR}/start.sh" ]]; then
        chmod +x "${INSTALL_DIR}/start.sh"
    fi
}

# ------------------------------------------------------------------------------
# SAFE .ENV PARSER & WRITER (PYTHON-BACKED, NO SHELL SOURCING)
# ------------------------------------------------------------------------------
env_get() {
    local key="$1"
    local env_file="${2:-${INSTALL_DIR}/.env}"
    local py_exec
    py_exec="$(get_python_exec)"
    [[ -f "$env_file" && -n "$py_exec" ]] || return 0

    "$py_exec" - "$env_file" "$key" <<'PYEOF'
import sys, re

path, target = sys.argv[1], sys.argv[2]
try:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].lstrip()
            k, v = line.split("=", 1)
            k = k.strip()
            if k != target:
                continue
            v = v.strip()
            if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                inner = v[1:-1]
                inner = re.sub(r'\\(.)', lambda m: {
                    '\\': '\\', '"': '"', 'n': '\n', 'r': '\r', 't': '\t'
                }.get(m.group(1), '\\' + m.group(1)), inner)
                print(inner, end="")
            elif len(v) >= 2 and v[0] == "'" and v[-1] == "'":
                inner = v[1:-1]
                inner = inner.replace("\\'", "'").replace("\\\\", "\\")
                print(inner, end="")
            else:
                v = re.sub(r'\s+#.*$', '', v).rstrip()
                print(v, end="")
            sys.exit(0)
except Exception:
    pass
PYEOF
}

env_set() {
    local key="$1"
    local value="$2"
    local env_file="${3:-${INSTALL_DIR}/.env}"
    local py_exec
    py_exec="$(get_python_exec)"
    if [[ -z "$py_exec" ]]; then
        log_err "Python 3 is required to safely write .env configuration."
        return 1
    fi

    "$py_exec" - "$env_file" "$key" "$value" <<'PYEOF'
import os, sys, tempfile

path, target_key, raw_val = sys.argv[1], sys.argv[2], sys.argv[3]
# Strip accidental CR/LF from interactive input
clean_val = raw_val.replace("\r", "").replace("\n", "")
escaped = clean_val.replace("\\", "\\\\").replace('"', '\\"')
formatted_line = f'{target_key}="{escaped}"\n'

lines = []
if os.path.isfile(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()

replaced = False
new_lines = []
for line in lines:
    stripped = line.lstrip()
    if not stripped.startswith("#") and "=" in stripped:
        check = stripped[7:].lstrip() if stripped.startswith("export ") else stripped
        k = check.split("=", 1)[0].strip()
        if k == target_key:
            if not replaced:
                new_lines.append(formatted_line)
                replaced = True
            continue
    new_lines.append(line)

if not replaced:
    if new_lines and not new_lines[-1].endswith("\n"):
        new_lines[-1] += "\n"
    new_lines.append(formatted_line)

parent = os.path.dirname(os.path.abspath(path))
os.makedirs(parent, exist_ok=True)
fd, tmp_path = tempfile.mkstemp(prefix=".env.tmp.", dir=parent)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as tmpf:
        tmpf.writelines(new_lines)
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)
except Exception:
    if os.path.exists(tmp_path):
        os.unlink(tmp_path)
    raise
PYEOF
    chmod 600 "$env_file" 2>/dev/null || true
    if id -u "$SERVICE_USER" >/dev/null 2>&1; then
        chown "${SERVICE_USER}:${SERVICE_USER}" "$env_file" 2>/dev/null || true
    fi
}

validate_discord_token() {
    local token="$1"
    if [[ -z "$token" ]]; then
        return 1
    fi
    if [[ "$token" == "your_discord_bot_token_here" ]]; then
        return 1
    fi
    if [[ "$token" =~ [[:space:]] ]]; then
        return 1
    fi
    if (( ${#token} < 20 )); then
        return 1
    fi
    return 0
}

validate_env_file() {
    local env_file="${1:-${INSTALL_DIR}/.env}"
    if [[ ! -f "$env_file" ]]; then
        log_err "Configuration file not found: $env_file"
        return 1
    fi

    local token sp_id sp_sec
    token="$(env_get "DISCORD_TOKEN" "$env_file")"
    sp_id="$(env_get "SPOTIFY_CLIENT_ID" "$env_file")"
    sp_sec="$(env_get "SPOTIFY_CLIENT_SECRET" "$env_file")"

    if ! validate_discord_token "$token"; then
        log_err "DISCORD_TOKEN in .env is missing or invalid."
        return 1
    fi
    if [[ ( -n "$sp_id" && -z "$sp_sec" ) || ( -z "$sp_id" && -n "$sp_sec" ) ]]; then
        log_warn "Partial Spotify credentials detected (both SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET are required for OAuth)."
    fi
    return 0
}

read_secret_input() {
    local out_var="$1"
    local val=""
    IFS= read -r -s val || true
    printf '\n' >&2
    printf -v "$out_var" '%s' "$val"
}

prompt_bot_configuration() {
    local env_file="${INSTALL_DIR}/.env"

    if [[ -f "$env_file" ]]; then
        log_info "Existing .env configuration detected at ${env_file}."
        if validate_env_file "$env_file" >/dev/null 2>&1; then
            printf '\n'
            printf '  [1] Keep existing configuration (Recommended)\n'
            printf '  [2] Edit individual settings\n'
            printf '  [3] Re-enter all configuration settings\n'
            local choice=""
            printf '\nSelect an option [1]: '
            read -r choice || true
            choice="${choice:-1}"
            case "$choice" in
                1)
                    chmod 600 "$env_file"
                    log_ok "Preserved existing .env configuration."
                    return 0
                    ;;
                2)
                    edit_configuration_menu "no_restart_prompt"
                    return 0
                    ;;
                3)
                    if ! confirm_prompt "Overwrite existing .env configuration? (A backup will be saved) [y/N]: "; then
                        log_info "Keeping existing .env configuration."
                        return 0
                    fi
                    mkdir -p "$BACKUP_ROOT"
                    chmod 700 "$BACKUP_ROOT"
                    cp "$env_file" "${BACKUP_ROOT}/.env.pre-reconfig.$(date +%Y%m%d_%H%M%S)"
                    chmod 600 "${BACKUP_ROOT}/.env.pre-reconfig."* 2>/dev/null || true
                    ;;
                *)
                    log_info "Keeping existing .env configuration."
                    return 0
                    ;;
            esac
        else
            log_warn "Existing .env has missing or invalid required settings. Let's update it."
        fi
    fi

    # Seed from .env.example if creating new .env so optional bot vars remain documented
    if [[ ! -f "$env_file" && -f "${INSTALL_DIR}/.env.example" ]]; then
        cp "${INSTALL_DIR}/.env.example" "$env_file"
        chmod 600 "$env_file"
    fi

    printf '\n'
    printf '%s╔══════════════════════════════════════════════╗%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║           BOT CONFIGURATION SETUP            ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s╠══════════════════════════════════════════════╣%s\n\n' "$C_CYAN" "$C_RESET"

    local token=""
    while true; do
        printf 'Enter your Discord Bot Token:\n'
        printf '> [Hidden Input] '
        read_secret_input token
        token="$(printf '%s' "$token" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
        if validate_discord_token "$token"; then
            break
        fi
        log_err "Invalid Discord Bot Token. It cannot be empty, contain spaces, or be a placeholder."
    done

    local footer=""
    printf '\nOptional Discord Embed Footer [Leave blank for clean embeds]:\n'
    printf '> '
    IFS= read -r footer || true
    footer="$(printf '%s' "$footer" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"

    local sp_id=""
    printf '\nSpotify Client ID [Optional]:\n'
    printf '> '
    IFS= read -r sp_id || true
    sp_id="$(printf '%s' "$sp_id" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"

    local sp_secret=""
    printf '\nSpotify Client Secret [Optional]:\n'
    printf '> [Hidden Input] '
    read_secret_input sp_secret
    sp_secret="$(printf '%s' "$sp_secret" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"

    printf '\n%s╚══════════════════════════════════════════════╝%s\n\n' "$C_CYAN" "$C_RESET"

    env_set "DISCORD_TOKEN" "$token" "$env_file"
    env_set "FOOTER_TEXT" "$footer" "$env_file"
    env_set "SPOTIFY_CLIENT_ID" "$sp_id" "$env_file"
    env_set "SPOTIFY_CLIENT_SECRET" "$sp_secret" "$env_file"

    if validate_env_file "$env_file"; then
        log_ok "Configuration saved successfully!"
        audit_log "INFO" "Saved .env configuration securely (credentials hidden)."
    else
        log_err "Configuration validation failed."
        return 1
    fi
}

# ------------------------------------------------------------------------------
# DEPENDENCY INSTALLATION
# ------------------------------------------------------------------------------
install_system_dependencies() {
    log_step "Installing Python, pip, and system dependencies"
    log_info "Detected OS: ${OS_PRETTY} (${OS_ID} ${OS_VERSION})"
    log_info "Package Manager: ${PKG_MGR}"
    log_info "Init System: $( [[ $HAS_SYSTEMD -eq 1 ]] && echo 'systemd' || echo 'non-systemd (container/fallback)' )"

    case "$PKG_MGR" in
        apt-get)
            export DEBIAN_FRONTEND=noninteractive
            apt update -y || apt-get update -y || { log_err "apt update failed. Check network or APT sources."; return 1; }
            apt install python3 python3-pip ffmpeg libopus0 git curl ca-certificates -y || \
                apt-get install -y python3 python3-pip ffmpeg libopus0 git curl ca-certificates || {
                    log_err "Failed installing Python, python3-pip, FFmpeg, or libopus0 via apt."
                    return 1
                }
            ;;
        dnf|yum)
            local needed_pkgs=()
            command -v python3 >/dev/null 2>&1 || needed_pkgs+=(python3 python3-pip)
            command -v pip3 >/dev/null 2>&1 || needed_pkgs+=(python3-pip)
            command -v git >/dev/null 2>&1 || needed_pkgs+=(git)
            command -v ffmpeg >/dev/null 2>&1 || needed_pkgs+=(ffmpeg)
            command -v curl >/dev/null 2>&1 || needed_pkgs+=(curl)
            ldconfig -p 2>/dev/null | grep -q libopus || needed_pkgs+=(opus)
            if (( ${#needed_pkgs[@]} > 0 )); then
                log_info "Installing packages via ${PKG_MGR}: ${needed_pkgs[*]}"
                "$PKG_MGR" install -y "${needed_pkgs[@]}" || {
                    log_err "Package installation failed via ${PKG_MGR}."
                    return 1
                }
            fi
            ;;
        pacman)
            log_info "Installing Python & dependencies via pacman..."
            pacman -Sy --noconfirm --needed python python-pip git ffmpeg opus curl ca-certificates || return 1
            ;;
        apk)
            log_info "Installing Python & dependencies via apk..."
            apk add --no-cache python3 py3-pip git ffmpeg opus curl ca-certificates || return 1
            ;;
        *)
            log_warn "Unsupported package manager (${PKG_MGR}). Verifying required binaries manually..."
            ;;
    esac

    if ! command -v python3 >/dev/null 2>&1; then
        log_err "Python 3 is not installed."
        return 1
    fi
    local py_ver py_ok
    py_ver="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')"
    py_ok="$(python3 -c 'import sys; print(1 if sys.version_info >= (3, 10) else 0)')"
    if [[ "$py_ok" != "1" ]]; then
        log_err "Python 3.10+ is required by discord.py/bot.py. Found Python ${py_ver}."
        return 1
    fi
    log_ok "Python ${py_ver} ready."

    if ! command -v pip >/dev/null 2>&1 && ! command -v pip3 >/dev/null 2>&1 && ! python3 -m pip --version >/dev/null 2>&1; then
        log_err "pip is missing. Run: apt install python3-pip -y"
        return 1
    fi
    if ! command -v git >/dev/null 2>&1; then
        log_err "Git is not installed."
        return 1
    fi
    log_ok "Git verified ($(command -v git))."
    if command -v ffmpeg >/dev/null 2>&1; then
        log_ok "FFmpeg verified ($(command -v ffmpeg))."
    else
        log_warn "System FFmpeg not found; install ffmpeg (`apt install ffmpeg -y`) for audio playback."
    fi
    if [[ "$PKG_MGR" == "apt-get" ]]; then
        apt-get clean >/dev/null 2>&1 || true
    fi
}

_run_pip_install_reqs() {
    local req_path="$1"
    local pip_cmd=()
    if command -v pip >/dev/null 2>&1; then
        pip_cmd=(pip)
    elif command -v pip3 >/dev/null 2>&1; then
        pip_cmd=(pip3)
    else
        pip_cmd=(python3 -m pip)
    fi

    # Guard against small /tmp tmpfs mounts causing [Errno 28] No space left on device
    local custom_tmp=""
    local tmp_avail_mb
    tmp_avail_mb="$(df -Pm /tmp 2>/dev/null | awk 'NR==2 {print $4}' || echo 0)"
    if [[ "$tmp_avail_mb" =~ ^[0-9]+$ ]] && (( tmp_avail_mb < 150 )) && [[ -n "${INSTALL_DIR:-}" ]]; then
        custom_tmp="${INSTALL_DIR}/.pip_tmp"
        mkdir -p "$custom_tmp"
    fi

    local rc=0
    if "${pip_cmd[@]}" install --help 2>/dev/null | grep -q -- '--break-system-packages'; then
        if [[ -n "$custom_tmp" ]]; then
            TMPDIR="$custom_tmp" "${pip_cmd[@]}" install --no-cache-dir -r "$req_path" --break-system-packages --ignore-installed || rc=$?
        else
            "${pip_cmd[@]}" install --no-cache-dir -r "$req_path" --break-system-packages --ignore-installed || rc=$?
        fi
    else
        if [[ -n "$custom_tmp" ]]; then
            TMPDIR="$custom_tmp" "${pip_cmd[@]}" install --no-cache-dir -r "$req_path" --ignore-installed || rc=$?
        else
            "${pip_cmd[@]}" install --no-cache-dir -r "$req_path" --ignore-installed || rc=$?
        fi
    fi
    [[ -n "$custom_tmp" ]] && rm -rf -- "$custom_tmp" 2>/dev/null || true
    return $rc
}

install_python_dependencies() {
    local req_path="${INSTALL_DIR}/${DEP_FILE}"

    log_step "Installing Python requirements"
    if [[ ! -f "$req_path" ]]; then
        log_err "Dependency file not found: ${req_path}"
        return 1
    fi

    log_info "Running: pip install --no-cache-dir -r ${DEP_FILE} --break-system-packages --ignore-installed"
    if ! _run_pip_install_reqs "$req_path"; then
        log_warn "Initial pip install failed. Checking if build tools are required..."
        if [[ "$PKG_MGR" == "apt-get" ]]; then
            export DEBIAN_FRONTEND=noninteractive
            apt update -y || true
            apt install -y build-essential python3-dev libffi-dev libopus-dev libsodium-dev || true
        elif [[ "$PKG_MGR" == "dnf" || "$PKG_MGR" == "yum" ]]; then
            "$PKG_MGR" install -y gcc python3-devel libffi-devel opus-devel || true
        fi
        _run_pip_install_reqs "$req_path" || {
            log_err "Failed installing Python dependencies from ${req_path}."
            return 1
        }
    fi

    if python3 -c "import discord, nacl, davey, yt_dlp, aiohttp, dotenv" 2>/dev/null; then
        log_ok "Verified Discord voice (PyNaCl + davey), yt-dlp, aiohttp, and dotenv imports."
    else
        log_warn "Some imports failed verification; run option [8] Quick Health & Repair."
    fi
    log_ok "Python dependencies installed successfully."
}

run_install_diagnostics_and_summary() {
    local py_exec
    py_exec="$(get_python_exec)"
    local env_file="${INSTALL_DIR}/.env"

    log_step "Verifying runtime setup"
    local py_stat="Missing" ff_stat="Missing" ytdlp_stat="Missing" disc_stat="Missing" sp_stat="Not configured" ck_stat="Auto-Fallback" cfg_stat="Incomplete"
    [[ -n "$py_exec" ]] && py_stat="Installed ($("$py_exec" --version 2>&1 | awk '{print $2}'))"
    if command -v ffmpeg >/dev/null 2>&1; then
        ff_stat="Installed ($(command -v ffmpeg))"
    elif [[ -n "$py_exec" ]] && "$py_exec" -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())" >/dev/null 2>&1; then
        ff_stat="Installed (imageio-ffmpeg)"
    fi
    [[ -n "$py_exec" ]] && "$py_exec" -c "import yt_dlp" 2>/dev/null && ytdlp_stat="Installed ($("$py_exec" -c "import importlib.metadata as m; print(m.version('yt-dlp'))" 2>/dev/null || echo 'ok'))"
    [[ -n "$py_exec" ]] && "$py_exec" -c "import discord, nacl, davey" 2>/dev/null && disc_stat="Installed"

    local sp_id sp_sec tok
    sp_id="$(env_get "SPOTIFY_CLIENT_ID" "$env_file")"
    sp_sec="$(env_get "SPOTIFY_CLIENT_SECRET" "$env_file")"
    [[ -n "$sp_id" && -n "$sp_sec" ]] && sp_stat="Configured"
    [[ -f "${INSTALL_DIR}/cookies.txt" ]] && ck_stat="Detected (${INSTALL_DIR}/cookies.txt)"
    tok="$(env_get "DISCORD_TOKEN" "$env_file")"
    validate_discord_token "$tok" && cfg_stat="Complete"

    printf '\n'
    printf '%s╔══════════════════════════════════════════════╗%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║            INSTALLATION SUMMARY              ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s╠══════════════════════════════════════════════╣%s\n\n' "$C_CYAN" "$C_RESET"
    printf 'Python               : %s\n' "$py_stat"
    printf 'FFmpeg               : %s\n' "$ff_stat"
    printf 'yt-dlp               : %s\n' "$ytdlp_stat"
    printf 'Discord dependencies : %s\n' "$disc_stat"
    printf 'Spotify integration  : %s\n' "$sp_stat"
    printf 'YouTube cookies      : %s\n' "$ck_stat"
    printf 'Configuration        : %s\n\n' "$cfg_stat"
    printf '%s╚══════════════════════════════════════════════╝%s\n' "$C_CYAN" "$C_RESET"
}

# ------------------------------------------------------------------------------
# PROCESS, SYSTEMD & NON-SYSTEMD DAEMON MANAGEMENT
# ------------------------------------------------------------------------------
get_pid_file() {
    if [[ -d "$RUN_DIR" && -w "$RUN_DIR" ]] || [[ $EUID -eq 0 ]]; then
        echo "${RUN_DIR}/musicbot.pid"
    else
        echo "${INSTALL_DIR}/.musicbot.pid"
    fi
}

get_lock_file() {
    if [[ -d "$RUN_DIR" && -w "$RUN_DIR" ]] || [[ $EUID -eq 0 ]]; then
        echo "${RUN_DIR}/musicbot.lock"
    else
        echo "${INSTALL_DIR}/.musicbot.lock"
    fi
}

get_bot_pid() {
    load_state >/dev/null 2>&1 || true
    if [[ "$HAS_SYSTEMD" -eq 1 && -f "$SERVICE_FILE" ]]; then
        local main_pid
        main_pid="$(systemctl show -p MainPID --value "$SERVICE_NAME" 2>/dev/null || echo 0)"
        if [[ "$main_pid" =~ ^[0-9]+$ && "$main_pid" -gt 0 && -d "/proc/${main_pid}" ]]; then
            echo "$main_pid"
            return 0
        fi
    fi

    local pid_file
    pid_file="$(get_pid_file)"
    if [[ -f "$pid_file" ]]; then
        local pid
        pid="$(cat "$pid_file" 2>/dev/null || true)"
        if [[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 0 ]] && kill -0 "$pid" 2>/dev/null; then
            echo "$pid"
            return 0
        fi
    fi

    # Fallback process search scoped strictly to INSTALL_DIR's entry file
    local pg_pid
    pg_pid="$(pgrep -f "${INSTALL_DIR}/.*${ENTRY_FILE}" 2>/dev/null | head -n1 || true)"
    if [[ -n "$pg_pid" ]]; then
        echo "$pg_pid"
        return 0
    fi
    return 1
}

is_bot_running() {
    local pid
    pid="$(get_bot_pid 2>/dev/null || true)"
    [[ -n "$pid" ]]
}

setup_service_configuration() {
    ensure_bot_user
    fix_permissions

    if [[ "$HAS_SYSTEMD" -eq 1 ]]; then
        log_step "Configuring systemd service (${SERVICE_NAME})"
        local py_exec
        py_exec="$(get_python_exec)"
        [[ -n "$py_exec" ]] || py_exec="/usr/bin/python3"
        local protect_home="read-only"
        if [[ "$INSTALL_DIR" == /home/* || "$INSTALL_DIR" == /root/* ]]; then
            protect_home="false"
        fi
        cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Discord Music Bot - Gamer Aditya
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
WorkingDirectory=${INSTALL_DIR}
ExecStart=${py_exec} -u ${INSTALL_DIR}/${ENTRY_FILE} --no-auto-install
Restart=always
RestartSec=5
KillSignal=SIGINT
TimeoutStopSec=15
NoNewPrivileges=true
ProtectSystem=full
ProtectHome=${protect_home}
PrivateTmp=true
Environment=PYTHONUNBUFFERED=1
StandardOutput=journal
StandardError=journal
SyslogIdentifier=${SERVICE_NAME}

[Install]
WantedBy=multi-user.target
EOF
        chmod 644 "$SERVICE_FILE"
        systemctl daemon-reload
        systemctl enable "$SERVICE_NAME" >/dev/null 2>&1 || true
        log_ok "Systemd service configured and enabled for automatic startup on boot."
        audit_log "INFO" "Configured systemd service at ${SERVICE_FILE} (user=${SERVICE_USER})."
    else
        log_step "Configuring non-systemd automatic startup & background daemon"
        if command -v crontab >/dev/null 2>&1; then
            local cron_marker="# musicbot-autostart-${SERVICE_NAME}"
            local cron_cmd="@reboot /usr/bin/env bash \"${INSTALL_DIR}/install.sh\" --autostart >/dev/null 2>&1 ${cron_marker}"
            local existing_cron
            existing_cron="$(crontab -l 2>/dev/null || true)"
            if ! printf '%s\n' "$existing_cron" | grep -qF "$cron_marker"; then
                (printf '%s\n' "$existing_cron" | sed '/^$/d'; printf '%s\n' "$cron_cmd") | crontab - 2>/dev/null || \
                    log_warn "Could not register @reboot cron entry in this container."
                log_ok "Registered @reboot cron autostart entry."
            else
                log_info "@reboot cron autostart entry already present."
            fi
        else
            log_warn "systemd and cron are unavailable in this container; use option [2] Restart / start via install.sh."
        fi
        audit_log "INFO" "Configured non-systemd daemon management for ${INSTALL_DIR}."
    fi
}

stop_bot_process() {
    load_state >/dev/null 2>&1 || true
    touch "${INSTALL_DIR}/.stopped" 2>/dev/null || true

    if [[ "$HAS_SYSTEMD" -eq 1 && -f "$SERVICE_FILE" ]]; then
        systemctl stop "$SERVICE_NAME" 2>/dev/null || true
    fi

    # Also stop any non-systemd watchdog / orphaned bot processes scoped to INSTALL_DIR
    local watchdog_pid_file="${INSTALL_DIR}/.watchdog.pid"
    if [[ -f "$watchdog_pid_file" ]]; then
        local wpid
        wpid="$(cat "$watchdog_pid_file" 2>/dev/null || true)"
        if [[ "$wpid" =~ ^[0-9]+$ ]] && kill -0 "$wpid" 2>/dev/null; then
            kill -TERM "$wpid" 2>/dev/null || true
        fi
        rm -f "$watchdog_pid_file"
    fi

    local pids
    pids="$(pgrep -f "${INSTALL_DIR}/.*${ENTRY_FILE}" 2>/dev/null || true)"
    if [[ -n "$pids" ]]; then
        local p
        for p in $pids; do
            kill -INT "$p" 2>/dev/null || true
        done
        local waited=0
        while (( waited < 10 )); do
            pids="$(pgrep -f "${INSTALL_DIR}/.*${ENTRY_FILE}" 2>/dev/null || true)"
            [[ -z "$pids" ]] && break
            sleep 1
            (( waited++ ))
        done
        if [[ -n "$pids" ]]; then
            for p in $pids; do
                kill -KILL "$p" 2>/dev/null || true
            done
        fi
    fi

    rm -f "$(get_pid_file)" "${INSTALL_DIR}/.musicbot.pid" 2>/dev/null || true
}

start_bot_process() {
    load_state >/dev/null 2>&1 || true
    if ! is_installed; then
        log_err "Music Bot is not installed."
        return 1
    fi
    if ! validate_env_file "${INSTALL_DIR}/.env"; then
        log_err "Cannot start bot: invalid or missing .env configuration."
        return 1
    fi

    # Prevent duplicate processes
    if is_bot_running; then
        log_warn "Music Bot is already running (PID: $(get_bot_pid))."
        return 0
    fi

    rm -f "${INSTALL_DIR}/.stopped" 2>/dev/null || true
    fix_permissions

    if [[ "$HAS_SYSTEMD" -eq 1 && -f "$SERVICE_FILE" ]]; then
        systemctl start "$SERVICE_NAME" || {
            log_err "systemd failed to start ${SERVICE_NAME}."
            journalctl -u "$SERVICE_NAME" -n 20 --no-pager 2>/dev/null || true
            return 1
        }
    else
        # Launch non-systemd watchdog in background
        nohup bash "${INSTALL_DIR}/install.sh" --daemon >/dev/null 2>&1 &
    fi

    # Verify process stays alive after startup initialization
    local checks=0
    local pid=""
    while (( checks < 5 )); do
        sleep 1
        pid="$(get_bot_pid 2>/dev/null || true)"
        if [[ -n "$pid" ]]; then
            # Wait one extra second on first sight to catch immediate crashes (e.g. bad token)
            if (( checks >= 2 )); then
                log_ok "Music Bot is running (PID: ${pid})."
                audit_log "INFO" "Music Bot started successfully (PID: ${pid})."
                return 0
            fi
        fi
        (( checks++ ))
    done

    if [[ -n "$pid" ]]; then
        log_ok "Music Bot is running (PID: ${pid})."
        audit_log "INFO" "Music Bot started successfully (PID: ${pid})."
        return 0
    fi

    log_err "Music Bot failed to stay running after startup!"
    if [[ "$HAS_SYSTEMD" -eq 1 && -f "$SERVICE_FILE" ]]; then
        log_info "Recent service logs:"
        journalctl -u "$SERVICE_NAME" -n 25 --no-pager 2>/dev/null || true
    elif [[ -f "$BOT_LOG_FILE" ]]; then
        log_info "Recent bot logs:"
        tail -n 25 "$BOT_LOG_FILE" 2>/dev/null || true
    fi
    audit_log "ERROR" "Music Bot failed startup verification."
    return 1
}

run_daemon_loop() {
    load_state >/dev/null 2>&1 || true
    if ! is_installed; then
        exit 1
    fi
    mkdir -p "$LOG_DIR" "$RUN_DIR"
    local lock_file pid_file watchdog_pid_file venv_py
    lock_file="$(get_lock_file)"
    pid_file="$(get_pid_file)"
    watchdog_pid_file="${INSTALL_DIR}/.watchdog.pid"
    venv_py="$(get_python_exec)"

    # Acquire exclusive flock to prevent duplicate bot instances
    if command -v flock >/dev/null 2>&1; then
        exec 9>"$lock_file"
        if ! flock -n 9; then
            exit 0
        fi
    fi

    echo "$$" > "$watchdog_pid_file"
    trap 'rm -f "$watchdog_pid_file" "$pid_file"; exit 0' INT TERM

    while true; do
        if [[ -f "${INSTALL_DIR}/.stopped" ]]; then
            rm -f "$watchdog_pid_file" "$pid_file"
            exit 0
        fi

        cd "$INSTALL_DIR" || exit 1
        local ts
        ts="$(date '+%Y-%m-%d %H:%M:%S')"
        printf '\n[%s] [DAEMON] Launching %s...\n' "$ts" "$ENTRY_FILE" >> "$BOT_LOG_FILE"

        if [[ "$SERVICE_USER" != "root" ]] && id -u "$SERVICE_USER" >/dev/null 2>&1 && command -v su >/dev/null 2>&1; then
            su -s /bin/sh "$SERVICE_USER" -c "cd '$INSTALL_DIR' && exec '$venv_py' -u '$ENTRY_FILE'" >> "$BOT_LOG_FILE" 2>&1 &
        else
            "$venv_py" -u "$ENTRY_FILE" >> "$BOT_LOG_FILE" 2>&1 &
        fi

        local child_pid=$!
        echo "$child_pid" > "$pid_file"
        wait "$child_pid" || true
        rm -f "$pid_file"

        if [[ -f "${INSTALL_DIR}/.stopped" ]]; then
            rm -f "$watchdog_pid_file"
            exit 0
        fi

        printf '[%s] [DAEMON] Bot process exited unexpectedly. Restarting in 5 seconds...\n' "$(date '+%Y-%m-%d %H:%M:%S')" >> "$BOT_LOG_FILE"
        sleep 5
    done
}

# ------------------------------------------------------------------------------
# MENU OPTION [1]: INSTALL MUSIC BOT
# ------------------------------------------------------------------------------
action_install() {
    clear_screen
    printf '%s╔══════════════════════════════════════════════╗%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║         MUSIC BOT INSTALLATION WIZARD        ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s╚══════════════════════════════════════════════╝%s\n\n' "$C_CYAN" "$C_RESET"

    # Existing installation detection
    if is_installed; then
        log_warn "An existing Music Bot installation was detected at: ${INSTALL_DIR}"
        printf '\nChoose an action:\n'
        printf '  [1] Update / Repair existing installation (preserves .env & data)\n'
        printf '  [2] Reconfigure .env and restart bot\n'
        printf '  [0] Return to Main Menu\n'
        local exist_choice=""
        printf '\nSelect an option [0]: '
        read -r exist_choice || true
        case "$exist_choice" in
            1)
                action_update
                return
                ;;
            2)
                prompt_bot_configuration
                setup_service_configuration
                stop_bot_process
                start_bot_process
                pause_prompt
                return
                ;;
            *)
                return
                ;;
        esac
    fi

    INSTALL_IN_PROGRESS=1
    log_step "Running pre-installation system checks"
    check_disk_space "$(dirname "$INSTALL_DIR")" || { INSTALL_IN_PROGRESS=0; pause_prompt; return 1; }

    local has_local_repo=0
    if [[ -f "${SCRIPT_DIR}/bot.py" && -f "${SCRIPT_DIR}/requirements.txt" ]]; then
        has_local_repo=1
    fi

    if [[ $has_local_repo -eq 0 ]]; then
        check_internet || {
            log_err "Cannot clone repository without internet access."
            INSTALL_IN_PROGRESS=0
            pause_prompt
            return 1
        }
    else
        check_internet || log_warn "Offline or restricted network detected; will use local repository files and check pip cache."
    fi

    install_system_dependencies || { INSTALL_IN_PROGRESS=0; pause_prompt; return 1; }

    log_step "Preparing installation directory (${INSTALL_DIR})"
    if [[ "$SCRIPT_DIR" == "$INSTALL_DIR" && -f "${INSTALL_DIR}/bot.py" ]]; then
        log_info "Using repository already located at ${INSTALL_DIR}."
    elif [[ $has_local_repo -eq 1 ]]; then
        mkdir -p "$INSTALL_DIR"
        CREATED_INSTALL_DIR=1
        log_info "Installing repository files from ${SCRIPT_DIR} to ${INSTALL_DIR}..."
        if command -v tar >/dev/null 2>&1; then
            tar -C "$SCRIPT_DIR" --exclude='.venv' --exclude='venv' --exclude='__pycache__' -cf - . | tar -C "$INSTALL_DIR" -xf -
        else
            cp -a "${SCRIPT_DIR}/." "${INSTALL_DIR}/"
            rm -rf -- "${INSTALL_DIR}/.venv" "${INSTALL_DIR}/venv"
        fi
        # Ensure origin points to official repository if .git exists, else initialize git remote
        if [[ -d "${INSTALL_DIR}/.git" ]]; then
            safe_git remote set-url origin "$REPO_URL" 2>/dev/null || true
        else
            log_info "Attaching official repository remote..."
            TMP_WORK_DIR="$(mktemp -d)"
            if git clone --depth 1 "$REPO_URL" "${TMP_WORK_DIR}/repo" >/dev/null 2>&1; then
                cp -a "${TMP_WORK_DIR}/repo/.git" "${INSTALL_DIR}/.git"
            fi
            rm -rf -- "$TMP_WORK_DIR"
            TMP_WORK_DIR=""
        fi
    else
        mkdir -p "$(dirname "$INSTALL_DIR")"
        TMP_WORK_DIR="$(mktemp -d)"
        log_info "Cloning official repository: ${REPO_URL}"
        if ! git clone "$REPO_URL" "${TMP_WORK_DIR}/music-bot"; then
            log_err "Failed to clone repository from ${REPO_URL}."
            rm -rf -- "$TMP_WORK_DIR"
            TMP_WORK_DIR=""
            INSTALL_IN_PROGRESS=0
            pause_prompt
            return 1
        fi
        mkdir -p "$INSTALL_DIR"
        CREATED_INSTALL_DIR=1
        cp -a "${TMP_WORK_DIR}/music-bot/." "${INSTALL_DIR}/"
        rm -rf -- "$TMP_WORK_DIR"
        TMP_WORK_DIR=""
    fi

    ENTRY_FILE="$(detect_entry_file "$INSTALL_DIR")"
    DEP_FILE="$(detect_dep_file "$INSTALL_DIR")"
    log_info "Detected Entry File: ${ENTRY_FILE}"
    log_info "Detected Dependencies File: ${DEP_FILE}"

    install_python_dependencies || { INSTALL_IN_PROGRESS=0; pause_prompt; return 1; }
    save_state

    # Check if preserved backup .env exists from a prior uninstall
    if [[ ! -f "${INSTALL_DIR}/.env" && -f "${BACKUP_ROOT}/preserved.env" ]]; then
        if confirm_prompt "Found preserved .env from previous uninstall (${BACKUP_ROOT}/preserved.env). Restore it? [Y/n]: " "N"; then
            cp "${BACKUP_ROOT}/preserved.env" "${INSTALL_DIR}/.env"
            chmod 600 "${INSTALL_DIR}/.env"
            log_ok "Restored preserved .env configuration."
        fi
    fi

    prompt_bot_configuration || { INSTALL_IN_PROGRESS=0; pause_prompt; return 1; }
    setup_service_configuration
    run_install_diagnostics_and_summary

    log_step "Starting Music Bot"
    stop_bot_process
    start_bot_process || { INSTALL_IN_PROGRESS=0; pause_prompt; return 1; }

    INSTALL_IN_PROGRESS=0
    CREATED_INSTALL_DIR=0
    audit_log "INFO" "Completed fresh installation at ${INSTALL_DIR}."

    printf '\n'
    log_ok "Music Bot installation complete and verified!"
    log_info "Installation Directory: ${INSTALL_DIR}"
    log_info "Manage anytime with: sudo ${INSTALL_DIR}/install.sh"
    pause_prompt
}

# ------------------------------------------------------------------------------
# MENU OPTION [2]: RESTART MUSIC BOT
# ------------------------------------------------------------------------------
action_restart() {
    clear_screen
    printf '%s╔══════════════════════════════════════════════╗%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║              RESTART MUSIC BOT               ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s╚══════════════════════════════════════════════╝%s\n\n' "$C_CYAN" "$C_RESET"

    if ! is_installed; then
        log_err "Music Bot is not installed yet. Run [1] Install Music Bot first."
        pause_prompt
        return 1
    fi

    log_step "Stopping running Music Bot processes"
    stop_bot_process
    log_ok "Stopped existing bot processes cleanly."

    log_step "Starting Music Bot"
    if start_bot_process; then
        audit_log "INFO" "Restarted Music Bot successfully."
        printf '\n'
        show_status_box
    else
        audit_log "ERROR" "Failed to restart Music Bot."
    fi
    pause_prompt
}

# ------------------------------------------------------------------------------
# MENU OPTION [3]: UNINSTALL MUSIC BOT
# ------------------------------------------------------------------------------
action_uninstall() {
    clear_screen
    if ! is_installed && [[ ! -f "$SERVICE_FILE" && ! -f "$STATE_FILE" ]]; then
        log_warn "No Music Bot installation detected on this system."
        pause_prompt
        return 0
    fi

    printf '%sWARNING: You are about to uninstall Music Bot.%s\n\n' "$C_RED" "$C_RESET"
    printf 'This will remove:\n'
    printf -- '- Bot service\n'
    printf -- '- Bot source files\n'
    printf -- '- Python virtual environment\n'
    printf -- '- Installation-related files\n\n'
    printf 'Your configuration and database can be preserved.\n\n'

    if ! confirm_prompt "Are you sure? [y/N]: "; then
        log_info "Uninstallation cancelled."
        pause_prompt
        return 0
    fi

    local delete_env=0
    local delete_db=0
    local delete_backups=0

    if [[ -f "${INSTALL_DIR}/.env" ]]; then
        if confirm_prompt "Do you ALSO want to permanently DELETE your .env configuration? [y/N]: "; then
            delete_env=1
        fi
    fi

    # Detect database/user data files (excluding .venv and .git)
    local db_files=()
    if [[ -d "$INSTALL_DIR" ]]; then
        while IFS= read -r -d '' f; do
            db_files+=("$f")
        done < <(find "$INSTALL_DIR" -maxdepth 3 -not -path '*/.venv/*' -not -path '*/.git/*' \( -name "*.db" -o -name "*.sqlite" -o -name "*.sqlite3" -o -name "cookies.txt" \) -print0 2>/dev/null)
    fi
    if (( ${#db_files[@]} > 0 )); then
        if confirm_prompt "Found database/data files. Do you want to permanently DELETE them? [y/N]: "; then
            delete_db=1
        fi
    fi

    if [[ -d "$BACKUP_ROOT" ]]; then
        if confirm_prompt "Found backups in ${BACKUP_ROOT}. Do you want to DELETE backups too? [y/N]: "; then
            delete_backups=1
        fi
    fi

    log_step "Stopping service and disabling automatic startup"
    stop_bot_process
    if [[ "$HAS_SYSTEMD" -eq 1 && -f "$SERVICE_FILE" ]]; then
        systemctl disable "$SERVICE_NAME" >/dev/null 2>&1 || true
        rm -f -- "$SERVICE_FILE"
        systemctl daemon-reload >/dev/null 2>&1 || true
        log_ok "Removed systemd service unit."
    fi

    if command -v crontab >/dev/null 2>&1; then
        local existing_cron
        existing_cron="$(crontab -l 2>/dev/null || true)"
        if printf '%s\n' "$existing_cron" | grep -qF "musicbot-autostart-${SERVICE_NAME}"; then
            printf '%s\n' "$existing_cron" | grep -vF "musicbot-autostart-${SERVICE_NAME}" | crontab - 2>/dev/null || true
            log_ok "Removed @reboot cron entry."
        fi
    fi

    # Preserve .env and database files unless explicitly confirmed for deletion
    local preserved_paths=()
    if [[ $delete_env -eq 0 && -f "${INSTALL_DIR}/.env" ]]; then
        mkdir -p "$BACKUP_ROOT"
        chmod 700 "$BACKUP_ROOT"
        cp "${INSTALL_DIR}/.env" "${BACKUP_ROOT}/preserved.env"
        chmod 600 "${BACKUP_ROOT}/preserved.env"
        preserved_paths+=("${BACKUP_ROOT}/preserved.env")
    fi

    if [[ $delete_db -eq 0 && ${#db_files[@]} -gt 0 ]]; then
        local db_preserve_dir="${BACKUP_ROOT}/preserved-data-$(date +%Y%m%d_%H%M%S)"
        mkdir -p "$db_preserve_dir"
        chmod 700 "$db_preserve_dir"
        local df
        for df in "${db_files[@]}"; do
            cp -a "$df" "$db_preserve_dir/" 2>/dev/null || true
        done
        preserved_paths+=("$db_preserve_dir")
    fi

    if [[ -d "$INSTALL_DIR" ]]; then
        log_step "Removing bot files and virtual environment (${INSTALL_DIR})"
        if [[ "$PWD" == "$INSTALL_DIR"* ]]; then
            cd /tmp || cd /
        fi
        rm -rf -- "$INSTALL_DIR"
        log_ok "Removed ${INSTALL_DIR}."
    fi

    audit_log "INFO" "Music Bot uninstalled (env_deleted=${delete_env}, db_deleted=${delete_db})."
    rm -rf -- "$STATE_DIR" "$RUN_DIR" "$LOG_DIR"
    if [[ $delete_backups -eq 1 && -d "$BACKUP_ROOT" ]]; then
        rm -rf -- "$BACKUP_ROOT"
        log_ok "Removed backup directory ${BACKUP_ROOT}."
    fi

    if id -u "$DEFAULT_BOT_USER" >/dev/null 2>&1 && command -v userdel >/dev/null 2>&1; then
        userdel "$DEFAULT_BOT_USER" 2>/dev/null || true
    fi

    log_ok "Music Bot has been uninstalled cleanly."
    if (( ${#preserved_paths[@]} > 0 )); then
        log_info "Preserved configuration/data saved at:"
        local p
        for p in "${preserved_paths[@]}"; do
            printf '  - %s\n' "$p"
        done
    fi
    pause_prompt
}

# ------------------------------------------------------------------------------
# MENU OPTION [4]: UPDATE MUSIC BOT
# ------------------------------------------------------------------------------
action_update() {
    clear_screen
    printf '%s╔══════════════════════════════════════════════╗%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║               UPDATE MUSIC BOT               ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s╚══════════════════════════════════════════════╝%s\n\n' "$C_CYAN" "$C_RESET"

    if ! is_installed; then
        log_err "Music Bot is not installed yet. Run [1] Install Music Bot first."
        pause_prompt
        return 1
    fi

    check_internet || {
        log_err "Cannot check for updates without internet connectivity."
        pause_prompt
        return 1
    }

    if [[ ! -d "${INSTALL_DIR}/.git" ]]; then
        log_err "${INSTALL_DIR} is not a Git repository. Automatic git update cannot proceed safely."
        log_info "Back up ${INSTALL_DIR}/.env and reinstall to enable Git updates."
        pause_prompt
        return 1
    fi

    local ts backup_dir old_commit new_commit branch stashed=0
    ts="$(date +%Y%m%d_%H%M%S)"
    backup_dir="${BACKUP_ROOT}/update-${ts}"
    mkdir -p "$backup_dir"
    chmod 700 "$backup_dir"

    log_step "Backing up configuration and data to ${backup_dir}"
    if [[ -f "${INSTALL_DIR}/.env" ]]; then
        cp "${INSTALL_DIR}/.env" "${backup_dir}/.env"
        chmod 600 "${backup_dir}/.env"
        log_ok "Backed up .env"
    fi
    while IFS= read -r -d '' dbf; do
        cp -a "$dbf" "${backup_dir}/" 2>/dev/null || true
    done < <(find "$INSTALL_DIR" -maxdepth 3 -not -path '*/.venv/*' -not -path '*/.git/*' \( -name "*.db" -o -name "*.sqlite" -o -name "*.sqlite3" \) -print0 2>/dev/null)

    old_commit="$(safe_git rev-parse --short HEAD 2>/dev/null || echo 'unknown')"
    branch="$(safe_git rev-parse --abbrev-ref HEAD 2>/dev/null || echo 'main')"
    [[ "$branch" == "HEAD" || -z "$branch" ]] && branch="main"
    log_info "Installed Commit: ${old_commit} (branch: ${branch})"

    # Check for tracked local modifications safely
    local local_mods
    local_mods="$(safe_git status --porcelain --untracked-files=no 2>/dev/null || true)"
    if [[ -n "$local_mods" ]]; then
        log_warn "Local modifications detected in tracked files:"
        printf '%s\n' "$local_mods"
        # Save diff backup as well
        safe_git diff > "${backup_dir}/local_changes.patch" 2>/dev/null || true
        if safe_git stash push -m "musicbot-auto-update-${ts}" >/dev/null 2>&1; then
            stashed=1
            log_info "Safely stashed local modifications before updating."
        else
            log_err "Could not stash local modifications safely. Aborting update."
            pause_prompt
            return 1
        fi
    fi

    log_step "Fetching latest changes from GitHub"
    if ! safe_git fetch --tags origin; then
        log_err "Failed fetching updates from origin."
        if [[ $stashed -eq 1 ]]; then
            safe_git stash pop >/dev/null 2>&1 || true
        fi
        pause_prompt
        return 1
    fi

    local remote_commit
    remote_commit="$(safe_git rev-parse --short "origin/${branch}" 2>/dev/null || echo 'unknown')"
    if [[ "$old_commit" == "$remote_commit" && "$old_commit" != "unknown" ]]; then
        log_ok "Music Bot is already up to date (commit ${old_commit})."
        if [[ $stashed -eq 1 ]]; then
            safe_git stash pop >/dev/null 2>&1 || log_warn "Check 'git -C ${INSTALL_DIR} stash list' to review stashed changes."
        fi
        pause_prompt
        return 0
    fi

    local was_running=0
    if is_bot_running; then
        was_running=1
        log_info "Stopping running bot prior to applying update..."
        stop_bot_process
    fi

    log_step "Applying repository update (${old_commit} -> ${remote_commit})"
    if ! safe_git pull --ff-only origin "$branch"; then
        log_err "Fast-forward pull failed (diverged history or conflict)."
        log_warn "Rollback instructions:"
        printf '  1. Restore previous commit: git -C "%s" checkout "%s"\n' "$INSTALL_DIR" "$old_commit"
        printf '  2. Restore backup .env:    cp "%s/.env" "%s/.env"\n' "$backup_dir" "$INSTALL_DIR"
        if [[ $stashed -eq 1 ]]; then
            printf '  3. Restore local changes:  git -C "%s" stash pop\n' "$INSTALL_DIR"
        fi
        audit_log "ERROR" "Update failed during git pull (${old_commit} -> ${remote_commit})."
        pause_prompt
        return 1
    fi

    if [[ $stashed -eq 1 ]]; then
        if ! safe_git stash pop; then
            log_warn "Merge conflict when re-applying local modifications!"
            log_warn "Your patch backup is saved at: ${backup_dir}/local_changes.patch"
            log_warn "Rollback command: git -C \"${INSTALL_DIR}\" merge --abort; git -C \"${INSTALL_DIR}\" checkout \"${old_commit}\""
            audit_log "WARN" "Update applied with stash pop conflict; manual review advised."
            pause_prompt
            return 1
        fi
        log_ok "Re-applied local modifications cleanly."
    fi

    # Verify .env remained preserved
    if [[ ! -f "${INSTALL_DIR}/.env" && -f "${backup_dir}/.env" ]]; then
        cp "${backup_dir}/.env" "${INSTALL_DIR}/.env"
        chmod 600 "${INSTALL_DIR}/.env"
    fi

    # Update Python dependencies cleanly
    DEP_FILE="$(detect_dep_file "$INSTALL_DIR")"
    ENTRY_FILE="$(detect_entry_file "$INSTALL_DIR")"
    save_state
    install_python_dependencies || {
        log_err "Dependency update failed! Rollback to ${old_commit} if needed: git -C \"${INSTALL_DIR}\" checkout \"${old_commit}\""
        pause_prompt
        return 1
    }

    fix_permissions
    new_commit="$(safe_git rev-parse --short HEAD 2>/dev/null || echo 'unknown')"

    log_step "Restarting Music Bot"
    if start_bot_process; then
        log_ok "Update complete! Version: ${old_commit} -> ${new_commit}"
        audit_log "INFO" "Updated Music Bot from ${old_commit} to ${new_commit}."
    else
        log_err "Bot failed to start after update!"
        log_info "Rollback instructions:"
        printf '  git -C "%s" checkout "%s"\n' "$INSTALL_DIR" "$old_commit"
        printf '  cp "%s/.env" "%s/.env"\n' "$backup_dir" "$INSTALL_DIR"
        printf '  sudo "%s/install.sh"\n' "$INSTALL_DIR"
        audit_log "ERROR" "Bot failed to start after update (${old_commit} -> ${new_commit})."
    fi
    pause_prompt
    if [[ "$SCRIPT_PATH" == "${INSTALL_DIR}/install.sh" ]] && safe_git diff --name-only "$old_commit" "$new_commit" 2>/dev/null | grep -qx "install.sh"; then
        log_info "Reloading updated install.sh..."
        exec bash "$SCRIPT_PATH"
    fi
}

# ------------------------------------------------------------------------------
# MENU OPTION [5]: CHECK BOT STATUS
# ------------------------------------------------------------------------------
show_status_box() {
    load_state >/dev/null 2>&1 || true

    local status_str="NOT INSTALLED"
    local service_str="Not Configured"
    local pid_str="N/A"
    local uptime_str="N/A"
    local install_str="Not Installed"
    local py_str="Not Installed"
    local ffmpeg_str="Missing"
    local spotify_str="Not Configured"

    if is_installed; then
        install_str="$INSTALL_DIR"
        local venv_py
        venv_py="$(get_python_exec)"
        if [[ -n "$venv_py" ]]; then
            py_str="$("$venv_py" --version 2>&1 | awk '{print $2}')"
        fi

        if command -v ffmpeg >/dev/null 2>&1; then
            ffmpeg_str="Installed ($(command -v ffmpeg))"
        fi

        if [[ -f "${INSTALL_DIR}/.env" ]]; then
            local sp_id sp_sec
            sp_id="$(env_get "SPOTIFY_CLIENT_ID" "${INSTALL_DIR}/.env")"
            sp_sec="$(env_get "SPOTIFY_CLIENT_SECRET" "${INSTALL_DIR}/.env")"
            if [[ -n "$sp_id" && -n "$sp_sec" ]]; then
                spotify_str="Configured"
            elif [[ -n "$sp_id" || -n "$sp_sec" ]]; then
                spotify_str="Incomplete"
            else
                spotify_str="Not Configured"
            fi
        fi

        if [[ "$HAS_SYSTEMD" -eq 1 && -f "$SERVICE_FILE" ]]; then
            systemctl is-active "$SERVICE_NAME" 2>/dev/null || true
            local svc_active
            svc_active="$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || true)"
            case "$svc_active" in
                active) service_str="Active" ;;
                failed) service_str="Failed" ;;
                *) service_str="Inactive" ;;
            esac
        elif [[ -f "${INSTALL_DIR}/.watchdog.pid" ]]; then
            service_str="Active (Background Daemon)"
        else
            service_str="Inactive (Non-Systemd)"
        fi

        local pid
        pid="$(get_bot_pid 2>/dev/null || true)"
        if [[ -n "$pid" ]]; then
            status_str="RUNNING"
            pid_str="$pid"
            uptime_str="$(ps -o etime= -p "$pid" 2>/dev/null | sed 's/^[[:space:]]*//' || echo 'Unknown')"
        else
            if [[ "$service_str" == "Failed" ]]; then
                status_str="FAILED"
            else
                status_str="STOPPED"
            fi
        fi
    else
        local sys_py
        sys_py="$(get_system_python)"
        [[ -n "$sys_py" ]] && py_str="$("$sys_py" --version 2>&1 | awk '{print $2}') (system)"
        command -v ffmpeg >/dev/null 2>&1 && ffmpeg_str="Installed ($(command -v ffmpeg))"
    fi

    local status_colored="$status_str"
    if [[ "$status_str" == "RUNNING" ]]; then
        status_colored="${C_GREEN}${status_str}${C_RESET}"
    elif [[ "$status_str" == "STOPPED" ]]; then
        status_colored="${C_YELLOW}${status_str}${C_RESET}"
    else
        status_colored="${C_RED}${status_str}${C_RESET}"
    fi

    printf '%s╔══════════════════════════════════════════════╗%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║                BOT STATUS                    ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s╠══════════════════════════════════════════════╣%s\n\n' "$C_CYAN" "$C_RESET"
    printf 'Bot Name       : Discord Music Bot\n'
    printf 'Developer      : Gamer Aditya\n'
    printf 'Status         : %s\n' "$status_colored"
    printf 'Service        : %s\n' "$service_str"
    printf 'Process ID     : %s\n' "$pid_str"
    printf 'Uptime         : %s\n' "$uptime_str"
    printf 'Installation   : %s\n' "$install_str"
    printf 'Python Version : %s\n' "$py_str"
    printf 'FFmpeg         : %s\n' "$ffmpeg_str"
    printf 'Spotify        : %s\n\n' "$spotify_str"
    printf '%s╚══════════════════════════════════════════════╝%s\n' "$C_CYAN" "$C_RESET"
}

action_status() {
    clear_screen
    show_status_box
    pause_prompt
}

# ------------------------------------------------------------------------------
# MENU OPTION [6]: VIEW BOT LOGS
# ------------------------------------------------------------------------------
redact_log_stream() {
    sed -E 's/(DISCORD_TOKEN|SPOTIFY_CLIENT_SECRET|Authorization)[[:space:]]*[:=][[:space:]]*[^[:space:]]+/\1=[REDACTED]/gi'
}

action_logs() {
    load_state >/dev/null 2>&1 || true
    while true; do
        clear_screen
        printf '%s╔══════════════════════════════════════════════╗%s\n' "$C_CYAN" "$C_RESET"
        printf '%s║                  BOT LOGS                    ║%s\n' "$C_CYAN" "$C_RESET"
        printf '%s╠══════════════════════════════════════════════╣%s\n\n' "$C_CYAN" "$C_RESET"
        printf '  [1] Recent Logs (last 100 lines)\n'
        printf '  [2] Live Logs (real-time stream)\n'
        printf '  [3] Error Logs\n'
        printf '  [4] Startup Logs\n'
        printf '  [5] Restart & Update Logs\n'
        printf '  [0] Back to Main Menu\n\n'
        local choice=""
        printf 'Select an option: '
        read -r choice || true

        case "$choice" in
            1)
                clear_screen
                log_step "Recent Bot Logs"
                if [[ "$HAS_SYSTEMD" -eq 1 && -f "$SERVICE_FILE" ]]; then
                    journalctl -u "$SERVICE_NAME" -n 100 --no-pager 2>/dev/null | redact_log_stream || log_warn "No journal logs found."
                elif [[ -f "${INSTALL_DIR}/logs/bot.log" ]]; then
                    tail -n 100 "${INSTALL_DIR}/logs/bot.log" | redact_log_stream
                elif [[ -f "$BOT_LOG_FILE" ]]; then
                    tail -n 100 "$BOT_LOG_FILE" | redact_log_stream
                else
                    log_warn "No bot log files found yet."
                fi
                pause_prompt
                ;;
            2)
                clear_screen
                log_step "Live Bot Logs (Press Ctrl+C to return)"
                # Run inside subshell with default SIGINT so Ctrl+C stops tail/journalctl, not install.sh
                if [[ "$HAS_SYSTEMD" -eq 1 && -f "$SERVICE_FILE" ]]; then
                    (trap - INT; journalctl -u "$SERVICE_NAME" -f --no-pager 2>/dev/null | redact_log_stream) || true
                elif [[ -f "$BOT_LOG_FILE" ]]; then
                    (trap - INT; tail -n 40 -f "$BOT_LOG_FILE" | redact_log_stream) || true
                else
                    log_warn "No bot log file found at ${BOT_LOG_FILE}."
                    pause_prompt
                fi
                ;;
            3)
                clear_screen
                log_step "Error Logs"
                if [[ "$HAS_SYSTEMD" -eq 1 && -f "$SERVICE_FILE" ]]; then
                    journalctl -u "$SERVICE_NAME" -n 200 --no-pager 2>/dev/null | grep -iE '\[ERROR\]|\[CRITICAL\]|Exception|Traceback|Failed' | tail -n 80 | redact_log_stream || log_info "No recent errors found."
                elif [[ -f "$BOT_LOG_FILE" ]]; then
                    grep -iE '\[ERROR\]|\[CRITICAL\]|Exception|Traceback|Failed' "$BOT_LOG_FILE" | tail -n 80 | redact_log_stream || log_info "No recent errors found."
                else
                    log_warn "No logs available."
                fi
                pause_prompt
                ;;
            4)
                clear_screen
                log_step "Startup Logs"
                if [[ "$HAS_SYSTEMD" -eq 1 && -f "$SERVICE_FILE" ]]; then
                    journalctl -u "$SERVICE_NAME" -n 150 --no-pager 2>/dev/null | grep -E 'Gamer Aditya|DISCORD MUSIC BOT|Music Bot is starting|Configuration:|Spotify Integration:|Command Prefix:|Footer:|Discord Connection:|Music Bot is ready|Authenticated as:|System FFmpeg' | tail -n 60 | redact_log_stream || log_info "No startup entries found."
                elif [[ -f "$BOT_LOG_FILE" ]]; then
                    grep -E 'Gamer Aditya|DISCORD MUSIC BOT|Music Bot is starting|Configuration:|Spotify Integration:|Command Prefix:|Footer:|Discord Connection:|Music Bot is ready|Authenticated as:|System FFmpeg' "$BOT_LOG_FILE" | tail -n 60 | redact_log_stream || log_info "No startup entries found."
                else
                    log_warn "No logs available."
                fi
                pause_prompt
                ;;
            5)
                clear_screen
                log_step "Restart & Update Manager Logs"
                if [[ -f "$MANAGER_LOG_FILE" ]]; then
                    tail -n 100 "$MANAGER_LOG_FILE" | redact_log_stream
                else
                    log_info "No manager action logs recorded yet."
                fi
                pause_prompt
                ;;
            0)
                return 0
                ;;
            *)
                log_warn "Invalid option."
                sleep 1
                ;;
        esac
    done
}

# ------------------------------------------------------------------------------
# MENU OPTION [7]: EDIT BOT CONFIGURATION
# ------------------------------------------------------------------------------
edit_configuration_menu() {
    local skip_restart_prompt="${1:-}"
    load_state >/dev/null 2>&1 || true

    if [[ ! -d "$INSTALL_DIR" ]]; then
        log_err "Music Bot is not installed yet. Run [1] Install Music Bot first."
        pause_prompt
        return 1
    fi

    local env_file="${INSTALL_DIR}/.env"
    if [[ ! -f "$env_file" ]]; then
        if [[ -f "${INSTALL_DIR}/.env.example" ]]; then
            cp "${INSTALL_DIR}/.env.example" "$env_file"
            chmod 600 "$env_file"
        else
            touch "$env_file"
            chmod 600 "$env_file"
        fi
    fi

    local modified=0
    while true; do
        clear_screen
        local cur_token cur_footer cur_sp_id cur_sp_sec
        cur_token="$(env_get "DISCORD_TOKEN" "$env_file")"
        cur_footer="$(env_get "FOOTER_TEXT" "$env_file")"
        cur_sp_id="$(env_get "SPOTIFY_CLIENT_ID" "$env_file")"
        cur_sp_sec="$(env_get "SPOTIFY_CLIENT_SECRET" "$env_file")"

        local token_disp="[Not Set]"
        validate_discord_token "$cur_token" && token_disp="[SET - Hidden]"
        local sp_id_disp="[Not Set]"
        [[ -n "$cur_sp_id" ]] && sp_id_disp="$cur_sp_id"
        local sp_sec_disp="[Not Set]"
        [[ -n "$cur_sp_sec" ]] && sp_sec_disp="[SET - Hidden]"

        printf '%s╔══════════════════════════════════════════════╗%s\n' "$C_CYAN" "$C_RESET"
        printf '%s║           CONFIGURATION MANAGER              ║%s\n' "$C_CYAN" "$C_RESET"
        printf '%s╠══════════════════════════════════════════════╣%s\n\n' "$C_CYAN" "$C_RESET"
        printf '  [1] Change Discord Bot Token     (%s)\n' "$token_disp"
        printf '  [2] Change Embed Footer Text     (%s)\n' "${cur_footer:-[Blank - Clean]}"
        printf '  [3] Change Spotify Client ID     (%s)\n' "$sp_id_disp"
        printf '  [4] Change Spotify Client Secret (%s)\n' "$sp_sec_disp"
        printf '  [0] Back to Main Menu\n\n'

        local opt=""
        printf 'Select an option: '
        read -r opt || true

        case "$opt" in
            1)
                local new_token=""
                printf '\nEnter new Discord Bot Token:\n> [Hidden Input] '
                read_secret_input new_token
                new_token="$(printf '%s' "$new_token" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
                if validate_discord_token "$new_token"; then
                    env_set "DISCORD_TOKEN" "$new_token" "$env_file"
                    log_ok "Discord Bot Token updated."
                    audit_log "INFO" "Updated DISCORD_TOKEN in .env (value hidden)."
                    modified=1
                else
                    log_err "Invalid Discord Bot Token. Change not saved."
                fi
                pause_prompt
                ;;
            2)
                local new_footer=""
                printf '\nEnter Embed Footer Text (leave blank for clean Discord messages):\n> '
                IFS= read -r new_footer || true
                new_footer="$(printf '%s' "$new_footer" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
                env_set "FOOTER_TEXT" "$new_footer" "$env_file"
                log_ok "Footer Text updated."
                audit_log "INFO" "Updated FOOTER_TEXT in .env."
                modified=1
                pause_prompt
                ;;
            3)
                local new_sp_id=""
                printf '\nEnter new Spotify Client ID (leave blank to clear):\n> '
                IFS= read -r new_sp_id || true
                new_sp_id="$(printf '%s' "$new_sp_id" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
                env_set "SPOTIFY_CLIENT_ID" "$new_sp_id" "$env_file"
                log_ok "Spotify Client ID updated."
                audit_log "INFO" "Updated SPOTIFY_CLIENT_ID in .env."
                modified=1
                pause_prompt
                ;;
            4)
                local new_sp_sec=""
                printf '\nEnter new Spotify Client Secret (leave blank to clear):\n> [Hidden Input] '
                read_secret_input new_sp_sec
                new_sp_sec="$(printf '%s' "$new_sp_sec" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
                env_set "SPOTIFY_CLIENT_SECRET" "$new_sp_sec" "$env_file"
                log_ok "Spotify Client Secret updated."
                audit_log "INFO" "Updated SPOTIFY_CLIENT_SECRET in .env (value hidden)."
                modified=1
                pause_prompt
                ;;
            0)
                if [[ $modified -eq 1 && "$skip_restart_prompt" != "no_restart_prompt" ]] && is_installed; then
                    validate_env_file "$env_file" || true
                    if confirm_prompt "\nConfiguration changed. Restart Music Bot now to apply changes? [Y/n]: " "N"; then
                        stop_bot_process
                        start_bot_process
                        pause_prompt
                    fi
                fi
                return 0
                ;;
            *)
                log_warn "Invalid option."
                sleep 1
                ;;
        esac
    done
}

# ------------------------------------------------------------------------------
# MENU OPTION [8]: HEALTH CHECK & REPAIR
# ------------------------------------------------------------------------------
action_diagnose_repair() {
    load_state >/dev/null 2>&1 || true
    local target_dir="$INSTALL_DIR"
    [[ -d "$target_dir" ]] || target_dir="$SCRIPT_DIR"
    local py_exec
    py_exec="$(get_python_exec)"

    while true; do
        clear_screen
        printf '%s╔══════════════════════════════════════════════╗%s\n' "$C_CYAN" "$C_RESET"
        printf '%s║           HEALTH CHECK & REPAIR              ║%s\n' "$C_CYAN" "$C_RESET"
        printf '%s╠══════════════════════════════════════════════╣%s\n\n' "$C_CYAN" "$C_RESET"
        printf '  [1] Quick Runtime & Voice Library Check\n'
        printf '  [2] Reinstall All Requirements (--break-system-packages --ignore-installed)\n'
        printf '  [3] Update yt-dlp & davey\n'
        printf '  [4] Fix File Permissions\n'
        printf '  [0] Back to Main Menu\n\n'
        local dopt=""
        printf 'Select an option: '
        read -r dopt || true

        case "$dopt" in
            1)
                clear_screen
                log_step "Checking Python, FFmpeg, Opus & Discord Packages"
                if [[ -n "$py_exec" && -f "${target_dir}/bot.py" ]]; then
                    (cd "$target_dir" && "$py_exec" - <<'PYEOF'
import sys, bot
print("Python   :", sys.version.split()[0])
print("FFmpeg   :", bot.find_ffmpeg() or "MISSING")
print("Opus     :", "OK" if bot.ensure_opus_loaded() else "MISSING")
print("Cookies  :", bot.discover_effective_cookies_path() or "Auto-Fallback")
import discord, nacl, davey, yt_dlp, aiohttp
print("discord  :", discord.__version__)
print("davey    :", getattr(davey, "__version__", "installed"))
print("PyNaCl   :", getattr(nacl, "__version__", "installed"))
print("yt-dlp   :", yt_dlp.version.__version__)
PYEOF
                    ) || log_err "Runtime check encountered an error."
                else
                    log_err "bot.py not found in ${target_dir}."
                fi
                pause_prompt
                ;;
            2)
                clear_screen
                DEP_FILE="$(detect_dep_file "$target_dir")"
                INSTALL_DIR="$target_dir"
                install_python_dependencies
                pause_prompt
                ;;
            3)
                clear_screen
                log_step "Updating yt-dlp and davey"
                if pip install --upgrade yt-dlp "davey>=0.2.1" --break-system-packages --ignore-installed 2>/dev/null || \
                   python3 -m pip install --upgrade yt-dlp "davey>=0.2.1" --break-system-packages --ignore-installed 2>/dev/null || \
                   python3 -m pip install --upgrade yt-dlp "davey>=0.2.1" --ignore-installed; then
                    log_ok "yt-dlp and davey updated."
                else
                    log_err "Failed updating yt-dlp/davey."
                fi
                pause_prompt
                ;;
            4)
                clear_screen
                fix_permissions
                log_ok "Permissions updated."
                pause_prompt
                ;;
            0)
                return 0
                ;;
            *)
                log_warn "Invalid option."
                sleep 1
                ;;
        esac
    done
}

# ------------------------------------------------------------------------------
# MAIN MENU UI
# ------------------------------------------------------------------------------
clear_screen() {
    if [[ -t 1 ]] && command -v clear >/dev/null 2>&1; then
        clear || true
    else
        printf '\n'
    fi
}

show_main_menu() {
    clear_screen
    printf '%s╔══════════════════════════════════════════════╗%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║                                              ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║             MUSIC BOT MANAGER                ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║              Made by Gamer Aditya            ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║                                              ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s╠══════════════════════════════════════════════╣%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║                                              ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║   [1] Install Music Bot                      ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║   [2] Restart Music Bot                      ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║   [3] Uninstall Music Bot                    ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║   [4] Update Music Bot                       ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║   [5] Check Bot Status                       ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║   [6] View Bot Logs                          ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║   [7] Edit Bot Configuration                 ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║   [8] Diagnostics & Auto-Repair              ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║   [0] Exit                                   ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s║                                              ║%s\n' "$C_CYAN" "$C_RESET"
    printf '%s╚══════════════════════════════════════════════╝%s\n\n' "$C_CYAN" "$C_RESET"
    printf 'Select an option: '
}

main() {
    detect_system

    # Internal non-systemd daemon / autostart & CLI diagnostic/repair flags
    case "${1:-}" in
        --daemon)
            run_daemon_loop
            exit 0
            ;;
        --autostart)
            load_state >/dev/null 2>&1 || true
            start_bot_process
            exit $?
            ;;
    esac

    ensure_root "$@"
    load_state >/dev/null 2>&1 || true

    while true; do
        show_main_menu
        local option=""
        read -r option || exit 0
        option="${option//[[:space:]]/}"
        case "$option" in
            1) action_install ;;
            2) action_restart ;;
            3) action_uninstall ;;
            4) action_update ;;
            5) action_status ;;
            6) action_logs ;;
            7) edit_configuration_menu ;;
            8) action_diagnose_repair ;;
            0)
                printf '\n%sGoodbye! — Gamer Aditya%s\n' "$C_GREEN" "$C_RESET"
                exit 0
                ;;
            *)
                log_warn "Invalid selection '${option}'. Choose 0-8."
                sleep 1
                ;;
        esac
    done
}

main "$@"
