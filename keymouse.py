#!/usr/bin/env python3
"""
KeyMouse for CachyOS Hyprland
Управление: RCtrl — вкл/выкл | RCtrl×2 — медленный режим
Стрелки/Numpad — движение | Insert — ЛКМ | RAlt — ПКМ | F8/F9 — скорость
Waybar: читает ~/.keymouse_status.json
IPC: сокет ~/.keymouse.sock
"""

import evdev
from evdev import UInput, ecodes as e
import threading
import time
import json
import os
import shutil
import subprocess
import socket
import sys
import signal

CFG_FILE        = os.path.expanduser("~/.keymouse.json")
STATUS_FILE     = os.path.expanduser("~/.keymouse_status.json")
SOCK_FILE       = os.path.expanduser("~/.keymouse.sock")
NOTIFICATION_TIMEOUT_MS = 2500
DOUBLE_PRESS_INTERVAL   = 0.35   # секунды между двумя нажатиями RCtrl

# ── Глобальное состояние ────────────────────────────────────────────────────
enabled          = False
running          = True
slow_mode        = False
last_ctrl_press  = 0.0
speed_index      = 8
time_looop       = 0.026
numpad_speed_index = 2

# ── Конфиг ──────────────────────────────────────────────────────────────────
def load_cfg():
    global speed_index, time_looop
    if os.path.exists(CFG_FILE):
        try:
            with open(CFG_FILE) as f:
                d = json.load(f)
                speed_index = d.get("speed_index", 8)
                time_looop  = d.get("time_looop",  0.026)
        except Exception:
            pass

def save_cfg():
    with open(CFG_FILE, "w") as f:
        json.dump({"speed_index": speed_index, "time_looop": time_looop}, f)

# ── Waybar статус ────────────────────────────────────────────────────────────
def update_status():
    """Пишет JSON-файл, который читает waybar custom/keymouse."""
    spd = 1 if slow_mode else speed_index
    text    = f"🖱 {'ON' if enabled else 'OFF'} {spd}"
    tooltip = (
        f"KeyMouse {'включён' if enabled else 'выключен'}\n"
        f"Скорость: {spd}{'  [медленно]' if slow_mode else ''}\n"
        f"RCtrl — вкл/выкл | RCtrl×2 — медленный режим"
    )
    cls = "on" if enabled else "off"
    try:
        with open(STATUS_FILE, "w") as f:
            json.dump({"text": text, "tooltip": tooltip, "class": cls}, f)
    except Exception:
        pass

# ── Уведомления (dunst / libnotify) ─────────────────────────────────────────
def show_notification(message):
    if shutil.which("notify-send"):
        subprocess.Popen(
            ["notify-send", "-t", str(NOTIFICATION_TIMEOUT_MS),
             "-a", "KeyMouse", "KeyMouse", message],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    else:
        print(f"[KeyMouse] {message}")

# ── Клавиатура ───────────────────────────────────────────────────────────────
def find_keyboard():
    devices = [evdev.InputDevice(p) for p in evdev.list_devices()]
    for d in devices:
        name_l = d.name.lower()
        if "keyboard" in name_l and "virtual" not in name_l:
            caps = d.capabilities().get(e.EV_KEY, [])
            if e.KEY_RIGHTCTRL in caps and e.KEY_UP in caps:
                return d
    return None

kbd = find_keyboard()
if not kbd:
    print("Клавиатура не найдена!")
    sys.exit(1)

def is_numlock_on():
    return e.LED_NUML in kbd.leds()

# ── Виртуальные устройства ───────────────────────────────────────────────────
cap_mouse = {
    e.EV_REL: [e.REL_X, e.REL_Y],
    e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT],
}
ui     = UInput(cap_mouse, name="keymouse-ptr")
ui_kbd = UInput.from_device(kbd, name="keymouse-kbd")

# ── Зажатые клавиши ──────────────────────────────────────────────────────────
MOVE_KEYS = {
    e.KEY_UP, e.KEY_DOWN, e.KEY_LEFT, e.KEY_RIGHT,
    e.KEY_KP8, e.KEY_KP2, e.KEY_KP4, e.KEY_KP6,
    e.KEY_KP7, e.KEY_KP9, e.KEY_KP1, e.KEY_KP3,
}
keys_held = {k: False for k in MOVE_KEYS}

# ── Петля движения ───────────────────────────────────────────────────────────
def move_loop():
    while running:
        if enabled:
            dx, dy = 0, 0
            spd  = 1 if slow_mode else speed_index
            nspd = 1 if slow_mode else numpad_speed_index

            if keys_held[e.KEY_UP]:    dy -= spd
            if keys_held[e.KEY_DOWN]:  dy += spd
            if keys_held[e.KEY_LEFT]:  dx -= spd
            if keys_held[e.KEY_RIGHT]: dx += spd

            if keys_held[e.KEY_KP8]: dy -= nspd
            if keys_held[e.KEY_KP2]: dy += nspd
            if keys_held[e.KEY_KP4]: dx -= nspd
            if keys_held[e.KEY_KP6]: dx += nspd
            if keys_held[e.KEY_KP7]: dx -= nspd; dy -= nspd
            if keys_held[e.KEY_KP9]: dx += nspd; dy -= nspd
            if keys_held[e.KEY_KP1]: dx -= nspd; dy += nspd
            if keys_held[e.KEY_KP3]: dx += nspd; dy += nspd

            if dx or dy:
                ui.write(e.EV_REL, e.REL_X, dx)
                ui.write(e.EV_REL, e.REL_Y, dy)
                ui.syn()
        time.sleep(time_looop)

# ── Двойной клик ─────────────────────────────────────────────────────────────
def send_double_click():
    for _ in range(2):
        ui.write(e.EV_KEY, e.BTN_LEFT, 1); ui.syn()
        ui.write(e.EV_KEY, e.BTN_LEFT, 0); ui.syn()
        time.sleep(0.08)

# ── Петля клавиатуры ──────────────────────────────────────────────────────────
def kbd_loop():
    global enabled, slow_mode, last_ctrl_press, speed_index

    kbd.grab()
    try:
        for event in kbd.read_loop():
            if not running:
                break
            if event.type != e.EV_KEY:
                continue
            code, val = event.code, event.value

            # ── LShift → стрелка вверх (только в режиме мыши) ──
            if code == e.KEY_LEFTSHIFT:
                if enabled:
                    ui_kbd.write(e.EV_KEY, e.KEY_UP, val)
                    ui_kbd.syn()
                else:
                    ui_kbd.write(e.EV_KEY, code, val)
                    ui_kbd.syn()
                continue

            # ── LCtrl → стрелка вниз ──
            if code == e.KEY_LEFTCTRL:
                if enabled:
                    ui_kbd.write(e.EV_KEY, e.KEY_DOWN, val)
                    ui_kbd.syn()
                else:
                    ui_kbd.write(e.EV_KEY, code, val)
                    ui_kbd.syn()
                continue

            # ── LAlt → стрелка вправо ──
            if code == e.KEY_LEFTALT:
                if enabled:
                    ui_kbd.write(e.EV_KEY, e.KEY_RIGHT, val)
                    ui_kbd.syn()
                else:
                    ui_kbd.write(e.EV_KEY, code, val)
                    ui_kbd.syn()
                continue

            # ── RCtrl: одиночное — вкл/выкл, двойное — медленный режим ──
            if code == e.KEY_RIGHTCTRL and val == 1:
                now = time.monotonic()
                if now - last_ctrl_press <= DOUBLE_PRESS_INTERVAL:
                    slow_mode = not slow_mode
                    show_notification(f"Медленный режим: {'ВКЛ' if slow_mode else 'ВЫКЛ'}")
                    last_ctrl_press = 0.0
                else:
                    enabled = not enabled
                    show_notification(f"Режим мыши: {'ВКЛ' if enabled else 'ВЫКЛ'}")
                    last_ctrl_press = now
                update_status()
                continue

            # ── Пробрасываем все нажатия в обычном режиме ──
            if not enabled:
                ui_kbd.write(e.EV_KEY, code, val)
                ui_kbd.syn()
                continue

            # ── Движение ──
            if code in keys_held:
                keys_held[code] = (val != 0)
                continue

            # ── Клики ──
            if code == e.KEY_INSERT:
                ui.write(e.EV_KEY, e.BTN_LEFT,  1 if val == 1 else 0); ui.syn()
                continue

            if code == e.KEY_RIGHTALT:
                ui.write(e.EV_KEY, e.BTN_RIGHT, 1 if val == 1 else 0); ui.syn()
                continue

            if code == e.KEY_KP0 and not is_numlock_on():
                ui.write(e.EV_KEY, e.BTN_LEFT,  1 if val == 1 else 0); ui.syn()
                continue

            if code == e.KEY_KPDOT and not is_numlock_on():
                ui.write(e.EV_KEY, e.BTN_RIGHT, 1 if val == 1 else 0); ui.syn()
                continue

            if code == e.KEY_KPPLUS and not is_numlock_on() and val == 1:
                send_double_click(); continue

            if code == e.KEY_PAGEDOWN and val == 1:
                send_double_click(); continue

            # ── Скорость ──
            if code == e.KEY_F8 and val == 1:
                speed_index = max(1, speed_index - 1)
                show_notification(f"Скорость: {speed_index}")
                save_cfg(); update_status()
                continue

            if code == e.KEY_F9 and val == 1:
                speed_index += 1
                show_notification(f"Скорость: {speed_index}")
                save_cfg(); update_status()
                continue

            # ── Остальное пробрасываем ──
            ui_kbd.write(e.EV_KEY, code, val)
            ui_kbd.syn()

    except (KeyboardInterrupt, OSError):
        pass
    finally:
        kbd.ungrab()
        ui.close()
        ui_kbd.close()

# ── Unix-сокет IPC ────────────────────────────────────────────────────────────
def ipc_server():
    """
    Принимает команды через Unix-сокет ~/.keymouse.sock
    Пример: echo toggle | socat - UNIX-CONNECT:~/.keymouse.sock
    Команды: toggle | slow | speed+ | speed- | status | quit
    """
    global enabled, slow_mode, speed_index, running
    if os.path.exists(SOCK_FILE):
        os.unlink(SOCK_FILE)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK_FILE)
    srv.listen(5)
    srv.settimeout(1.0)
    while running:
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            continue
        try:
            cmd = conn.recv(64).decode().strip()
            if cmd == "toggle":
                enabled = not enabled
                show_notification(f"Режим мыши: {'ВКЛ' if enabled else 'ВЫКЛ'}")
                update_status()
            elif cmd == "slow":
                slow_mode = not slow_mode
                show_notification(f"Медленный режим: {'ВКЛ' if slow_mode else 'ВЫКЛ'}")
                update_status()
            elif cmd == "speed+":
                speed_index += 1
                show_notification(f"Скорость: {speed_index}")
                save_cfg(); update_status()
            elif cmd == "speed-":
                speed_index = max(1, speed_index - 1)
                show_notification(f"Скорость: {speed_index}")
                save_cfg(); update_status()
            elif cmd == "status":
                spd = 1 if slow_mode else speed_index
                conn.sendall(
                    json.dumps({"enabled": enabled, "slow": slow_mode,
                                "speed": spd}).encode()
                )
            elif cmd == "quit":
                running = False
            conn.close()
        except Exception:
            pass
    srv.close()
    if os.path.exists(SOCK_FILE):
        os.unlink(SOCK_FILE)

# ── Сигналы ──────────────────────────────────────────────────────────────────
def handle_signal(sig, _frame):
    global running
    running = False

signal.signal(signal.SIGTERM, handle_signal)
signal.signal(signal.SIGINT,  handle_signal)

# ── Запуск ────────────────────────────────────────────────────────────────────
load_cfg()
update_status()

threading.Thread(target=move_loop,   daemon=True).start()
threading.Thread(target=ipc_server,  daemon=True).start()
threading.Thread(target=kbd_loop,    daemon=True).start()

print(f"[KeyMouse] Устройство: {kbd.name}")
print(f"[KeyMouse] Сокет IPC: {SOCK_FILE}")
print("[KeyMouse] RCtrl — вкл/выкл | RCtrl×2 — медленный режим")
print("[KeyMouse] Стрелки — движение | Insert — ЛКМ | RAlt — ПКМ | F8/F9 — скорость")

try:
    while running:
        time.sleep(0.5)
except KeyboardInterrupt:
    running = False
