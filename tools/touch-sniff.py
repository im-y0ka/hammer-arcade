#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
touch-sniff.py — снять протокол с Touch IO PCB (AT89C52, DB9/RS-232).

Нужен USB-RS232 адаптер (FT232RL / CH340) и pyserial:
    pip install pyserial

Примеры:
    python touch-sniff.py --port COM5 --auto
    python touch-sniff.py --port /dev/ttyUSB0 --baud 9600 --seconds 20
    python touch-sniff.py --port /dev/ttyUSB0 --baud 9600 --test
    python touch-sniff.py --port /dev/ttyUSB0 --baud 9600 --send 81 --poll 0.2

Что делать:
  1. Подключить адаптер к DB9 платы (2-RX, 3-TX, 5-GND).
  2. Запустить с --auto — инструмент переберёт скорости и покажет, где есть данные.
  3. Запустить с найденной скоростью на 20–30 секунд и КАСАТЬСЯ ЭКРАНА
     в разные места: по одному пальцу, двумя одновременно.
  4. Прислать вывод (или файл sniff-*.log) — по нему допилим парсер.

Формат вывода: время, HEX, ASCII, и попытка распознать координаты.
"""

import argparse
import binascii
import math
import sys
import time

try:
    import serial
except ImportError:
    raise SystemExit("Нужен pyserial:  pip install pyserial")


BAUDS = [9600, 19200, 38400, 57600, 115200, 4800, 2400, 1200]

# ---------------------------------------------------------------- парсеры


def parse_microtouch(buf):
    """MicroTouch/3M: 5 байт, 0x81 + X(10 бит) + Y(10 бит)."""
    for i in range(len(buf) - 4):
        if buf[i] == 0x81:
            x = buf[i + 1] | ((buf[i + 2] & 0x3F) << 7)
            y = buf[i + 3] | ((buf[i + 4] & 0x3F) << 7)
            if x or y:
                return (x, y)
    return None


def parse_ascii(text):
    """Ищем в строке 2 или 4 числа. Возвращает список пар (x, y)."""
    import re
    nums = re.findall(r"-?\d+", text)
    if len(nums) >= 4:
        return [(int(nums[0]), int(nums[1])), (int(nums[2]), int(nums[3]))]
    if len(nums) == 2:
        return [(int(nums[0]), int(nums[1]))]
    return None


def printable_ratio(data):
    if not data:
        return 0.0
    ok = sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13))
    return ok / len(data)


# ---------------------------------------------------------------- работа


def autodetect(port, seconds_per_baud=1.2):
    """Перебирает скорости и возвращает ту, где больше всего осмысленных данных."""
    best = None
    print("Автопоиск скорости… (касайтесь экрана)")
    for baud in BAUDS:
        try:
            ser = serial.Serial(port, baud, timeout=0.2)
        except Exception as e:
            print("  %6d: порт недоступен (%s)" % (baud, e))
            continue
        time.sleep(0.15)
        ser.reset_input_buffer()
        deadline = time.time() + seconds_per_baud
        data = b""
        while time.time() < deadline:
            chunk = ser.read(256)
            if chunk:
                data += chunk
        ser.close()

        score = printable_ratio(data) * 0.5 + min(len(data) / 200.0, 1.0) * 0.5
        flag = ""
        if data:
            flag = "%d байт, текст %.0f%%" % (len(data), printable_ratio(data) * 100)
        print("  %6d: %s" % (baud, flag or "тишина"))
        if data and (best is None or score > best[1]):
            best = (baud, score, data)

    if not best:
        print("\nДанных нет ни на одной скорости. Проверьте кабель, питание платы")
        print("и то, что выбран именно порт адаптера (а не другого устройства).")
        return None
    print("\nПохоже на скорость %d. Пример данных: %s"
          % (best[0], binascii.hexlify(best[2][:40]).decode()))
    return best[0]


def sniff(port, baud, seconds, log_path, send=b"", poll=0.0):
    ser = serial.Serial(port, baud, timeout=0.05)
    ser.reset_input_buffer()
    log = open(log_path, "wb") if log_path else None

    if send:
        ser.write(send)
        print("Отправлено на плату: %s" % binascii.hexlify(send).decode())

    print("Слушаю %s @ %d. Касайтесь экрана… (Ctrl+C — стоп)" % (port, baud))
    print("ВРЕМЯ      HEX                                        ASCII")
    print("-" * 100)

    t0 = time.time()
    buf = b""
    last_print = 0.0
    last_poll = t0
    try:
        while time.time() - t0 < seconds:
            if send and poll > 0 and time.time() - last_poll >= poll:
                ser.write(send)
                last_poll = time.time()
            chunk = ser.read(64)
            if not chunk:
                continue
            buf += chunk
            if log:
                log.write(chunk)

            # печатаем не чаще 20 раз в секунду, чтобы читалось
            now = time.time()
            if now - last_print < 0.05 and len(buf) < 64:
                continue
            last_print = now

            hexs = binascii.hexlify(buf).decode()
            asc = "".join(chr(b) if 32 <= b < 127 else "." for b in buf)
            pts = parse_ascii(asc) or parse_microtouch(buf)
            mark = ""
            if pts:
                mark = "   -> " + "  ".join("(%d, %d)" % p for p in pts)
            print("%8.3f  %-42s %-22s%s" % (now - t0, hexs[:42], asc[:22], mark))

            # держим окно разумным: 5-байтовые пакеты могут «плыть»
            if len(buf) > 64:
                buf = buf[-64:]
    except KeyboardInterrupt:
        pass
    finally:
        if log:
            log.close()
            print("\nСырые данные сохранены: %s" % log_path)
        ser.close()


def test_mode(port, baud, seconds, send=b"", poll=0.0):
    """Показывает только последние распознанные координаты крупно."""
    ser = serial.Serial(port, baud, timeout=0.05)
    ser.reset_input_buffer()
    if send:
        ser.write(send)
    print("Тест. Касайтесь экрана — смотрите числа (Ctrl+C — стоп)")
    t0 = time.time()
    buf = b""
    last_poll = t0
    try:
        while time.time() - t0 < seconds:
            if send and poll > 0 and time.time() - last_poll >= poll:
                ser.write(send)
                last_poll = time.time()
            chunk = ser.read(64)
            if not chunk:
                continue
            buf = (buf + chunk)[-64:]
            asc = "".join(chr(b) if 32 <= b < 127 else "" for b in buf)
            pts = parse_ascii(asc) or parse_microtouch(buf)
            if pts:
                sys.stdout.write("\r" + "  |  ".join("X=%4d Y=%4d" % p for p in pts) + "    ")
                sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    finally:
        print()
        ser.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True, help="COM5 / /dev/ttyUSB0")
    ap.add_argument("--baud", type=int, default=0, help="скорость; 0 = автопоиск")
    ap.add_argument("--auto", action="store_true", help="автопоиск скорости")
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--test", action="store_true", help="только координаты крупно")
    ap.add_argument("--log", default="", help="куда писать сырые байты")
    ap.add_argument("--send", default="", help="байты для отправки плате, HEX: 81 или 8101")
    ap.add_argument("--poll", type=float, default=0.0, help="повторять --send каждые N секунд")
    args = ap.parse_args()

    send = b""
    if args.send:
        try:
            send = binascii.unhexlify(args.send.replace(" ", "").replace("0x", ""))
        except Exception:
            raise SystemExit("--send: нужен HEX без пробелов, например 81 или 81 01")

    baud = args.baud
    if args.auto or not baud:
        baud = autodetect(args.port)
        if not baud:
            return
        if not args.test:
            print()

    log_path = args.log or "sniff-%d.log" % int(time.time())
    if args.test:
        test_mode(args.port, baud, args.seconds, send, args.poll)
    else:
        sniff(args.port, baud, args.seconds, log_path, send, args.poll)


if __name__ == "__main__":
    main()
