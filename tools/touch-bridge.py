#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
touch-bridge.py — мост: Touch IO PCB (RS-232) → виртуальный тачскрин Linux.

Зачем: плата AHM20PCB007 (AT89C52) отдаёт координаты в COM-порт, а Linux
ждать этого не умеет. Мост читает порт и создаёт обычное устройство ввода
через /dev/uinput, после чего Chromium видит тач как штатный тачскрин.

Установка:
    pip install pyserial evdev

Запуск:
    sudo python3 touch-bridge.py --port /dev/ttyUSB0 --baud 9600 \
         --screen 1366x768 --raw 4096x4096

Проверка, что устройство появилось:
    libinput list-devices | grep -A5 hammer-touch
    libinput debug-events

ВАЖНО: протокол платы нужно снять сниффером (tools/touch-sniff.py).
Если формат иной — правится функция parse_frame() внизу, остальное не трогать.
"""

import argparse
import re
import select
import sys
import time

try:
    import serial
except ImportError:
    raise SystemExit("Нужен pyserial:  pip install pyserial")

try:
    from evdev import UInput, AbsInfo, ecodes as e
except ImportError:
    raise SystemExit("Нужен evdev:  pip install evdev")


# ------------------------------------------------------------------ uinput

def make_device(name, w, h, slots=2):
    """Виртуальный мультитач-экран."""
    caps = {
        e.EV_ABS: [
            (e.ABS_MT_SLOT, AbsInfo(0, 0, slots - 1, 0, 0, 0)),
            (e.ABS_MT_TRACKING_ID, AbsInfo(0, 0, 65535, 0, 0, 0)),
            (e.ABS_MT_POSITION_X, AbsInfo(0, 0, w - 1, 0, 0, 0)),
            (e.ABS_MT_POSITION_Y, AbsInfo(0, 0, h - 1, 0, 0, 0)),
            (e.ABS_X, AbsInfo(0, 0, w - 1, 0, 0, 0)),
            (e.ABS_Y, AbsInfo(0, 0, h - 1, 0, 0, 0)),
        ],
        e.EV_KEY: [e.BTN_TOUCH, e.BTN_TOOL_FINGER, e.BTN_TOOL_DOUBLETAP],
    }
    # INPUT_PROP_DIRECT — иначе libinput считает устройство планшетом/мышью
    try:
        return UInput(caps, name=name, version=0x1, input_props=[e.INPUT_PROP_DIRECT])
    except TypeError:
        # старый python-evdev без input_props
        return UInput(caps, name=name, version=0x1)


class Touch:
    """Держит состояние слотов и отправляет события."""

    def __init__(self, dev, slots=2):
        self.dev = dev
        self.slots = slots
        self.active = [False] * slots
        self.tid = [0] * slots
        self.next_tid = 1
        self.any_down = False

    def _down(self, slot, x, y):
        d = self.dev
        d.write(e.EV_ABS, e.ABS_MT_SLOT, slot)
        d.write(e.EV_ABS, e.ABS_MT_TRACKING_ID, self.tid[slot])
        d.write(e.EV_ABS, e.ABS_MT_POSITION_X, x)
        d.write(e.EV_ABS, e.ABS_MT_POSITION_Y, y)
        self.active[slot] = True

    def _move(self, slot, x, y):
        d = self.dev
        d.write(e.EV_ABS, e.ABS_MT_SLOT, slot)
        d.write(e.EV_ABS, e.ABS_MT_POSITION_X, x)
        d.write(e.EV_ABS, e.ABS_MT_POSITION_Y, y)

    def _up(self, slot):
        d = self.dev
        d.write(e.EV_ABS, e.ABS_MT_SLOT, slot)
        d.write(e.EV_ABS, e.ABS_MT_TRACKING_ID, -1)
        self.active[slot] = False

    def update(self, points):
        """points — список (x, y) в пикселях экрана, до self.slots штук."""
        for slot in range(self.slots):
            if slot < len(points):
                x, y = points[slot]
                if self.active[slot]:
                    self._move(slot, x, y)
                else:
                    self.tid[slot] = self.next_tid
                    self.next_tid = (self.next_tid % 65535) + 1
                    self._down(slot, x, y)
            elif self.active[slot]:
                self._up(slot)

        down = any(self.active)
        if down != self.any_down:
            self.dev.write(e.EV_KEY, e.BTN_TOUCH, 1 if down else 0)
            self.dev.write(e.EV_KEY, e.BTN_TOOL_FINGER, 1 if down else 0)
            self.any_down = down
        self.dev.syn()

    def release_all(self):
        if self.any_down:
            self.update([])


# ------------------------------------------------------------------ парсер

# Подставьте сюда формат, который покажет сниффер.
# По умолчанию: 2 или 4 целых числа в строке (X1,Y1[,X2,Y2]).
NUM_RE = re.compile(rb"-?\d+")


def parse_frame(line, pairs):
    """Строка байт -> список (raw_x, raw_y)."""
    nums = [int(n) for n in NUM_RE.findall(line)]
    if not nums:
        return []
    if pairs >= 2 and len(nums) >= 4:
        return [(nums[0], nums[1]), (nums[2], nums[3])]
    if len(nums) >= 2:
        return [(nums[0], nums[1])]
    return []


def drain_microtouch(buf):
    """Бинарный поток MicroTouch: кадр 0x81 + 4 байта (X и Y по 10 бит).

    Возвращает (остаток_буфера, [(x, y), ...]).
    """
    pts = []
    while True:
        i = buf.find(b"\x81")
        if i < 0:
            return b"", pts          # мусор до первого кадра выбрасываем
        buf = buf[i:]
        if len(buf) < 5:
            return buf, pts
        x = buf[1] | ((buf[2] & 0x3F) << 7)
        y = buf[3] | ((buf[4] & 0x3F) << 7)
        if x or y:
            pts.append((x, y))
        buf = buf[5:]


# ------------------------------------------------------------------ мэппинг

def map_point(p, raw_w, raw_h, w, h, rotate, invert_x, invert_y):
    rx, ry = p
    nx = rx / float(raw_w)
    ny = ry / float(raw_h)
    if invert_x:
        nx = 1.0 - nx
    if invert_y:
        ny = 1.0 - ny

    if rotate == "left":          # панель повёрнута против часовой
        nx, ny = ny, 1.0 - nx
    elif rotate == "right":
        nx, ny = 1.0 - ny, nx
    elif rotate == "invert":
        nx, ny = 1.0 - nx, 1.0 - ny

    nx = min(max(nx, 0.0), 1.0)
    ny = min(max(ny, 0.0), 1.0)
    return int(nx * (w - 1)), int(ny * (h - 1))


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True)
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--screen", default="1366x768", help="разрешение экрана")
    ap.add_argument("--raw", default="4096x4096", help="сырой диапазон координат платы")
    ap.add_argument("--rotate", default="none", choices=["none", "left", "right", "invert"])
    ap.add_argument("--invert-x", action="store_true")
    ap.add_argument("--invert-y", action="store_true")
    ap.add_argument("--pairs", type=int, default=2, help="сколько точек в кадре")
    ap.add_argument("--release-ms", type=int, default=140, help="отпускание после тишины")
    ap.add_argument("--debug", action="store_true", help="печатать сырые строки")
    args = ap.parse_args()

    w, h = [int(v) for v in args.screen.lower().split("x")]
    raw_w, raw_h = [int(v) for v in args.raw.lower().split("x")]

    ui = make_device("hammer-touch", w, h, slots=max(args.pairs, 1))
    touch = Touch(ui, slots=max(args.pairs, 1))
    print("Создан виртуальный тачскрин hammer-touch %dx%d" % (w, h))

    ser = serial.Serial(args.port, args.baud, timeout=0)
    print("Слушаю %s @ %d. Ctrl+C — выход." % (args.port, args.baud))

    buf = b""
    last_data = time.time()
    try:
        while True:
            r, _, _ = select.select([ser], [], [], 0.05)
            if r:
                chunk = ser.read(256)
                if chunk:
                    buf += chunk
                    last_data = time.time()

                    # кадры разделяем по \r или \n, иначе — по накоплению
                    while True:
                        m = re.search(rb"[\r\n]", buf)
                        if not m:
                            break
                        line, buf = buf[:m.start()], buf[m.end():]
                        line = line.strip()
                        if not line:
                            continue
                        if args.debug:
                            print("RAW:", line)
                        pts = parse_frame(line, args.pairs)
                        if pts:
                            mapped = [map_point(p, raw_w, raw_h, w, h,
                                                args.rotate, args.invert_x, args.invert_y)
                                      for p in pts]
                            touch.update(mapped)

            # если данные пропали — отпускаем касание
            if touch.any_down and (time.time() - last_data) * 1000 > args.release_ms:
                touch.release_all()

    except KeyboardInterrupt:
        pass
    finally:
        try:
            touch.release_all()
        except Exception:
            pass
        ui.close()
        ser.close()
        print("Выход.")


if __name__ == "__main__":
    main()
