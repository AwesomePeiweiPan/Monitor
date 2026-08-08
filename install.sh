#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
APP_DIR="${HOME}/.local/share/desktop-hardware-monitor"
CONFIG_DIR="${HOME}/.config/desktop-hardware-monitor"
USER_SERVICE_DIR="${HOME}/.config/systemd/user"
APPLICATION_DIR="${HOME}/.local/share/applications"
ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
DESKTOP_ID="io.github.AwesomePeiweiPan.Monitor"
USER_SERVICE="desktop-hardware-monitor.service"
LEGACY_USER_SERVICE="desktop-temperature-widget.service"
FAN_SERVICE="desktop-hardware-monitor-fan.service"
START_APP=true
INSTALL_FAN=true
INSTALL_DEPS=true

usage() {
    cat <<'EOF'
用法：./install.sh [选项]

  --no-start    只安装文件，不启用或启动小组件
  --no-fan      不安装可选的 HP OMEN 风扇控制服务
  --skip-deps   跳过系统依赖检查与安装
  -h, --help    显示帮助
EOF
}

while (($#)); do
    case "$1" in
        --no-start) START_APP=false ;;
        --no-fan) INSTALL_FAN=false ;;
        --skip-deps) INSTALL_DEPS=false ;;
        -h|--help) usage; exit 0 ;;
        *) printf '未知选项：%s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

if [[ $(uname -s) != Linux ]]; then
    printf '此程序目前仅支持 Linux。\n' >&2
    exit 1
fi

install_dependencies() {
    local missing=()
    local package
    if ! command -v apt-get >/dev/null 2>&1 || ! command -v dpkg >/dev/null 2>&1; then
        printf '未检测到 apt；请手动安装 Python 3、PyGObject/GTK 3 和 iproute2。\n'
        return
    fi
    for package in python3 python3-gi gir1.2-gtk-3.0 gir1.2-secret-1 iproute2 openssh-client; do
        if ! dpkg -s "$package" >/dev/null 2>&1; then
            missing+=("$package")
        fi
    done
    if ((${#missing[@]})); then
        printf '需要安装系统依赖：%s\n' "${missing[*]}"
        sudo apt-get update
        sudo apt-get install -y "${missing[@]}"
    fi
}

if "$INSTALL_DEPS"; then
    install_dependencies
fi

mkdir -p "$APP_DIR" "$CONFIG_DIR" "$USER_SERVICE_DIR" \
    "$APPLICATION_DIR" "$ICON_DIR"

install -m 0755 "$PROJECT_DIR/src/monitor.py" "$APP_DIR/monitor.py"
install -m 0644 "$PROJECT_DIR/assets/${DESKTOP_ID}.svg" \
    "$ICON_DIR/${DESKTOP_ID}.svg"
install -m 0644 "$PROJECT_DIR/systemd/$USER_SERVICE" \
    "$USER_SERVICE_DIR/$USER_SERVICE"

desktop_temp=$(mktemp)
trap 'rm -f "$desktop_temp" "${fan_env_temp:-}"' EXIT
sed "s|@APP_DIR@|${APP_DIR}|g" \
    "$PROJECT_DIR/packaging/${DESKTOP_ID}.desktop.in" >"$desktop_temp"
install -m 0644 "$desktop_temp" "$APPLICATION_DIR/${DESKTOP_ID}.desktop"

desktop_directory="${HOME}/Desktop"
if [[ -d "${HOME}/桌面" && ! -d "$desktop_directory" ]]; then
    desktop_directory="${HOME}/桌面"
fi
if [[ -d "$desktop_directory" ]]; then
    install -m 0755 "$desktop_temp" "$desktop_directory/硬件监控.desktop"
    gio set "$desktop_directory/硬件监控.desktop" metadata::trusted true \
        >/dev/null 2>&1 || true
fi

old_settings="${HOME}/.config/desktop-temperature-widget/settings.json"
if [[ ! -e "$CONFIG_DIR/settings.json" && -f "$old_settings" ]]; then
    install -m 0600 "$old_settings" "$CONFIG_DIR/settings.json"
    printf '已迁移旧版设置。\n'
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPLICATION_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "${HOME}/.local/share/icons/hicolor" \
        >/dev/null 2>&1 || true
fi

systemctl --user daemon-reload
if "$START_APP"; then
    systemctl --user disable --now "$LEGACY_USER_SERVICE" \
        >/dev/null 2>&1 || true
    systemctl --user enable "$USER_SERVICE"
    systemctl --user restart "$USER_SERVICE"
fi

fan_installed=false
if "$INSTALL_FAN" && compgen -G \
    '/sys/devices/platform/hp-wmi/hwmon/hwmon*/pwm1_enable' >/dev/null; then
    monitor_user=$(id -un)
    if [[ ! $monitor_user =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ ]]; then
        printf '当前用户名无法安全写入风扇服务配置，已跳过风扇控制。\n' >&2
    else
        fan_env_temp=$(mktemp)
        printf 'MONITOR_USER=%s\n' "$monitor_user" >"$fan_env_temp"
        sudo install -d -m 0755 /usr/local/libexec
        sudo install -m 0755 "$PROJECT_DIR/src/fan_controller.py" \
            /usr/local/libexec/desktop-hardware-monitor-fan.py
        sudo install -m 0644 "$PROJECT_DIR/systemd/$FAN_SERVICE" \
            "/etc/systemd/system/$FAN_SERVICE"
        sudo install -m 0644 "$fan_env_temp" \
            /etc/default/desktop-hardware-monitor
        sudo systemctl daemon-reload
        if "$START_APP"; then
            sudo systemctl enable --now "$FAN_SERVICE"
        fi
        fan_installed=true
    fi
fi

printf '\n桌面硬件监控安装完成。\n'
if "$START_APP"; then
    printf '小组件已启动并设置为登录后自动启动。\n'
else
    printf '未自动启动；可运行：systemctl --user enable --now %s\n' "$USER_SERVICE"
fi
if "$fan_installed"; then
    printf '已启用兼容的 HP OMEN 风扇模式控制。\n'
elif "$INSTALL_FAN"; then
    printf '未发现兼容的 HP OMEN 风扇接口，已跳过风扇控制。\n'
fi
printf '可从应用菜单打开“桌面硬件监控”设置。\n'
