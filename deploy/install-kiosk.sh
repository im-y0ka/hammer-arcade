#!/usr/bin/env bash
#
# install-kiosk.sh — превращает минимальный Debian 12 в тач-автомат Hammer Arcade.
#
# Запуск (от root, на свежеустановленной системе):
#     sudo bash deploy/install-kiosk.sh
#
# Что делает:
#   1. ставит X, openbox, chromium (без рабочего стола и лишнего)
#   2. создаёт пользователя arcade
#   3. копирует игру в /opt/hammer-arcade
#   4. настраивает автологин в tty1 и автозапуск киоска
#   5. отключает гашение экрана и курсор
#
# Требуется Debian 12 (bookworm) amd64. На Ubuntu не проверялось:
# там chromium ставится как snap и автозапуск ломается.
#
set -euo pipefail

APP_DIR="/opt/hammer-arcade"
USER_NAME="arcade"
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"

# Поворот панели: "left" или "right" — если экран стоит вертикально.
# Пусто — без поворота. Пример:  sudo ROTATE=left bash deploy/install-kiosk.sh
ROTATE="${ROTATE:-}"

# Порт USB-RS232 адаптера для тача (AHM20PCB007, DB9). Пусто — без моста.
# Мост включается отдельно, после того как сниффер покажет протокол.
TOUCH_PORT="${TOUCH_PORT:-}"
TOUCH_BAUD="${TOUCH_BAUD:-9600}"
TOUCH_RAW="${TOUCH_RAW:-4096x4096}"
TOUCH_SCREEN="${TOUCH_SCREEN:-1366x768}"

if [ "$(id -u)" -ne 0 ]; then
  echo "Запустите от root:  sudo bash $0" >&2
  exit 1
fi

if [ ! -f "$SRC_DIR/hammer-arcade.html" ]; then
  echo "Не найден hammer-arcade.html рядом со скриптом ($SRC_DIR)" >&2
  exit 1
fi

echo "== 1/6  Пакеты =="
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  xserver-xorg xinit x11-xserver-utils x11-utils openbox unclutter \
  chromium fonts-dejavu-core ca-certificates \
  python3 python3-serial python3-evdev

echo "== 2/6  Пользователь $USER_NAME =="
# uinput нужен мосту тача (виртуальный тачскрин)
echo uinput > /etc/modules-load.d/uinput.conf
modprobe uinput 2>/dev/null || true

if ! id -u "$USER_NAME" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "$USER_NAME"
fi
for g in video audio input render; do
  getent group "$g" >/dev/null && usermod -aG "$g" "$USER_NAME" || true
done

echo "== 3/6  Файлы игры =="
mkdir -p "$APP_DIR"
install -m 0644 "$SRC_DIR/hammer-arcade.html" "$APP_DIR/hammer-arcade.html"
# спрайты игры (жуки, крот, бомба) лежат в img/ рядом с html
if [ -d "$SRC_DIR/img" ]; then
  mkdir -p "$APP_DIR/img"
  cp -f "$SRC_DIR"/img/*.png "$APP_DIR/img/" 2>/dev/null || true
  chmod 0644 "$APP_DIR"/img/*.png 2>/dev/null || true
fi
for f in touch-bridge.py touch-sniff.py; do
  if [ -f "$SRC_DIR/tools/$f" ]; then
    install -m 0755 "$SRC_DIR/tools/$f" "$APP_DIR/$f"
  fi
done
chown -R root:root "$APP_DIR"

echo "== 4/6  Конфиг X (тач + отключение заставок) =="
mkdir -p /etc/X11/xorg.conf.d
cat > /etc/X11/xorg.conf.d/20-touch.conf <<'EOF'
# Тач-панель как обычное устройство ввода через libinput.
# Если сенсор нестандартный (RS-232, старый контроллер) — правьте здесь.
Section "InputClass"
    Identifier   "touchscreen"
    MatchIsTouchscreen "on"
    Driver       "libinput"
EndSection
EOF

echo "== 5/6  Автозапуск киоска =="
cat > "/home/$USER_NAME/.xinitrc" <<'EOF'
#!/bin/sh
# Гасим хранитель экрана и DPMS: автомат не должен «засыпать» во время игры.
xset s off
xset -dpms
xset s noblank

# Убираем курсор мыши, он на тач-экране не нужен.
unclutter -idle 0.3 -root &

# Ставим родное (предпочтительное) разрешение панели.
# Если картинка не на весь экран — впишите режим вручную, например:
#   xrandr --output "$OUT" --mode 1024x768     (42" PDP обычно 1024x768)
OUT="$(xrandr 2>/dev/null | awk '/ connected/{print $1; exit}')"
if [ -n "$OUT" ]; then
  xrandr --output "$OUT" --auto 2>/dev/null || true
fi

# Свой профиль, чтобы не тащить настройки из домашней папки.
# Флаги подобраны под 2 ГБ ОЗУ и встроенную GMA 3000.
exec chromium \
  --kiosk \
  --noerrdialogs \
  --disable-infobars \
  --disable-session-crashed-bubble \
  --no-first-run \
  --no-default-browser-check \
  --disable-translate \
  --overscroll-history-navigation=0 \
  --disable-pinch \
  --touch-events=enabled \
  --force-device-scale-factor=1 \
  --disable-gpu \
  --disable-dev-shm-usage \
  --renderer-process-limit=2 \
  --disable-background-networking \
  --disable-extensions \
  --disable-sync \
  --no-pings \
  --password-store=basic \
  --user-data-dir="$HOME/.chromium-kiosk" \
  "file:///opt/hammer-arcade/hammer-arcade.html"
EOF

if [ -n "$ROTATE" ]; then
  # поворот панели: left / right / normal
  sed -i "s|--auto 2>/dev/null|--rotate $ROTATE --auto 2>/dev/null|" "/home/$USER_NAME/.xinitrc"
fi

cat > "/home/$USER_NAME/.bash_profile" <<'EOF'
# Автостарт X на первой консоли (после автологина systemd).
if [ -z "$DISPLAY" ] && [ "$(tty)" = "/dev/tty1" ]; then
  exec startx -- -nocursor
fi
EOF

chown "$USER_NAME:$USER_NAME" "/home/$USER_NAME/.xinitrc" "/home/$USER_NAME/.bash_profile"
chmod +x "/home/$USER_NAME/.xinitrc"

# Автологин arcade в tty1
mkdir -p /etc/systemd/system/getty@tty1.service.d
cat > /etc/systemd/system/getty@tty1.service.d/autologin.conf <<EOF
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin $USER_NAME --noclear %I \$TERM
Type=simple
EOF
systemctl daemon-reload
systemctl enable getty@tty1.service

# ---- мост тача RS-232 -> uinput (по умолчанию выключен) ----
if [ -n "$ROTATE" ] && [ "$ROTATE" != "normal" ]; then
  case "$TOUCH_SCREEN" in
    1366x768) TOUCH_SCREEN="768x1366" ;;
    1024x768) TOUCH_SCREEN="768x1024" ;;
  esac
fi

if [ -f "$APP_DIR/touch-bridge.py" ]; then
  cat > /etc/systemd/system/hammer-touch.service <<EOF
[Unit]
Description=Hammer touch bridge (RS-232 -> uinput)
After=systemd-udevd.service

[Service]
Type=simple
ExecStart=/usr/bin/python3 $APP_DIR/touch-bridge.py --port $TOUCH_PORT --baud $TOUCH_BAUD --screen $TOUCH_SCREEN --raw $TOUCH_RAW --rotate ${ROTATE:-none}
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  if [ -n "$TOUCH_PORT" ]; then
    systemctl enable --now hammer-touch.service
  fi
fi

echo "== 6/6  Готово =="
cat <<EOF

Установлено. Перезагрузите аппарат:  reboot

Проверка после загрузки:
  * должен сразу открыться экран выбора игры на весь экран;
  * касание должно работать как удар молотком.

Если что-то не так:
  Ctrl+Alt+F2          — консоль (логин $USER_NAME)
  xrandr               — список разрешений и имя выхода
  lsusb                — виден ли USB-адаптер тача
  dmesg | grep tty     — какой порт получил адаптер (ttyUSB0…)
  ~/.local/share/xorg/Xorg.0.log  — лог X

Тач (плата AHM20PCB007, DB9) подключается так:
  1. USB-RS232 адаптер (FT232RL/CH340) в свободный USB;
  2. sudo python3 $APP_DIR/touch-sniff.py --port /dev/ttyUSB0 --auto
     (касаться экрана — определить скорость и формат кадров);
  3. вписать порт в сервис и включить его:
       sudo systemctl edit --full hammer-touch
       sudo systemctl enable --now hammer-touch
     Поворот: добавьте --rotate left|right для вертикальной панели.

Игра лежит здесь: $APP_DIR/hammer-arcade.html
Заменить на новую версию: sudo cp hammer-arcade.html $APP_DIR/ && sudo cp -f img/*.png $APP_DIR/img/ && sudo reboot
EOF
