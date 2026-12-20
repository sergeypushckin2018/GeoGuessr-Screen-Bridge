import ctypes
import io
import re
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import keyboard
import mss
import pyautogui
import pyperclip
import tkintermapview
import win32api
import win32clipboard
import win32con
from PIL import Image

COORD_PATTERN = re.compile(r"(-?\d{1,2}\.\d{3,})\s*,\s*(-?\d{1,3}\.\d{3,})")


def enable_per_monitor_dpi_awareness() -> None:
    """Корректно учитывает разный масштаб (DPI) на нескольких мониторах в Windows."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def get_virtual_screen_rect() -> tuple[int, int, int, int]:
    """Возвращает (left, top, width, height) всего виртуального рабочего стола."""
    left = win32api.GetSystemMetrics(win32con.SM_XVIRTUALSCREEN)
    top = win32api.GetSystemMetrics(win32con.SM_YVIRTUALSCREEN)
    width = win32api.GetSystemMetrics(win32con.SM_CXVIRTUALSCREEN)
    height = win32api.GetSystemMetrics(win32con.SM_CYVIRTUALSCREEN)
    return left, top, width, height


def copy_image_to_clipboard_windows(img: Image.Image) -> None:
    """Копирует PIL-изображение в буфер обмена Windows (CF_DIB)."""
    output = io.BytesIO()
    img.convert("RGB").save(output, "BMP")
    data = output.getvalue()[14:]
    output.close()

    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32clipboard.CF_DIB, data)
    finally:
        win32clipboard.CloseClipboard()


def paste_shortcut() -> None:
    """Надёжный Ctrl+V через WinAPI (не зависит от раскладки клавиатуры)."""
    win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
    win32api.keybd_event(ord("V"), 0, 0, 0)
    time.sleep(0.05)
    win32api.keybd_event(ord("V"), 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)


def press_enter_winapi() -> None:
    """Нажатие Enter через WinAPI."""
    win32api.keybd_event(win32con.VK_RETURN, 0, 0, 0)
    time.sleep(0.05)
    win32api.keybd_event(win32con.VK_RETURN, 0, win32con.KEYEVENTF_KEYUP, 0)


class RegionSelector(tk.Toplevel):
    """Прозрачный оверлей на все мониторы для выделения прямоугольной области."""

    def __init__(self, master, callback):
        super().__init__(master)
        self.callback = callback
        self.start_gx = None
        self.start_gy = None
        self.rect = None

        self.vx, self.vy, self.vw, self.vh = get_virtual_screen_rect()

        self.overrideredirect(True)
        self.geometry(f"{self.vw}x{self.vh}+{self.vx}+{self.vy}")
        self.attributes("-alpha", 0.25)
        self.attributes("-topmost", True)
        self.configure(bg="black")

        self.canvas = tk.Canvas(
            self,
            width=self.vw,
            height=self.vh,
            cursor="cross",
            bg="black",
            highlightthickness=0,
        )
        self.canvas.pack(fill=tk.BOTH, expand=True)

        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.bind("<Escape>", lambda e: self.cancel())

    def _to_canvas(self, gx: int, gy: int) -> tuple[int, int]:
        return gx - self.vx, gy - self.vy

    def on_press(self, event):
        self.start_gx, self.start_gy = pyautogui.position()
        cx, cy = self._to_canvas(self.start_gx, self.start_gy)
        self.rect = self.canvas.create_rectangle(
            cx, cy, cx, cy, outline="red", width=2
        )

    def on_drag(self, event):
        if self.start_gx is None:
            return
        cur_gx, cur_gy = pyautogui.position()
        x1, y1 = self._to_canvas(self.start_gx, self.start_gy)
        x2, y2 = self._to_canvas(cur_gx, cur_gy)
        self.canvas.coords(self.rect, x1, y1, x2, y2)

    def on_release(self, event):
        if self.start_gx is None:
            return
        end_gx, end_gy = pyautogui.position()
        x1, x2 = sorted([self.start_gx, end_gx])
        y1, y2 = sorted([self.start_gy, end_gy])
        self.destroy()
        if (x2 - x1) > 10 and (y2 - y1) > 10:
            self.callback((x1, y1, x2, y2))
        else:
            self.callback(None)

    def cancel(self):
        self.destroy()
        self.callback(None)


class ScreenGeoApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("GeoGuessr Screen Bridge (Multi-Monitor)")
        self.geometry("1020x740")

        self.capture_region = None  # глобальные (x1, y1, x2, y2)
        self.chat_region = None     # глобальные (x1, y1, x2, y2)
        self.marker = None
        self._busy = False
        self.round_num = 0
        self.refine_step = 0

        self._build_ui()
        self._register_hotkeys()

    def _build_ui(self):
        controls = ttk.Frame(self, padding=8)
        controls.pack(fill=tk.X)

        ttk.Button(controls, text="1. Область экрана", command=self.select_capture_region).pack(side=tk.LEFT, padx=3)
        ttk.Button(controls, text="2. Поле чата", command=self.select_chat_region).pack(side=tk.LEFT, padx=3)
        ttk.Button(controls, text="3. Новый раунд (F9)", command=self.start_new_round).pack(side=tk.LEFT, padx=3)
        ttk.Button(controls, text="4. Уточнить раунд (F11)", command=self.refine_current_round).pack(side=tk.LEFT, padx=3)
        ttk.Button(controls, text="Карта из буфера (F10)", command=self.update_map_from_clipboard).pack(side=tk.LEFT, padx=3)

        info_bar = ttk.Frame(self, padding=(8, 0, 8, 4))
        info_bar.pack(fill=tk.X)
        self.round_var = tk.StringVar(value="Раунд: не начат")
        ttk.Label(info_bar, textvariable=self.round_var, font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT)

        ttk.Button(info_bar, text="Только в буфер", command=self.capture_only_to_clipboard).pack(side=tk.RIGHT, padx=3)
        ttk.Button(info_bar, text="Сбросить счётчик", command=self.reset_rounds).pack(side=tk.RIGHT, padx=3)

        options = ttk.Frame(self, padding=(8, 0, 8, 6))
        options.pack(fill=tk.X)
        self.auto_enter_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(options, text="Нажимать Enter автоматически", variable=self.auto_enter_var).pack(side=tk.LEFT)

        ttk.Label(options, text="Пауза после вставки фото (сек):").pack(side=tk.LEFT, padx=(16, 4))
        self.wait_var = tk.DoubleVar(value=1.5)
        ttk.Spinbox(options, from_=0.2, to=10.0, increment=0.2, textvariable=self.wait_var, width=5).pack(side=tk.LEFT)

        prompt_frame = ttk.Frame(self, padding=(8, 0, 8, 4))
        prompt_frame.pack(fill=tk.X)
        ttk.Label(prompt_frame, text="Промпт нового раунда:").pack(side=tk.LEFT)
        self.new_round_prompt_var = tk.StringVar(
            value=(
                "Определи местоположение по визуальным уликам (знаки, язык, разметка, столбики, "
                "архитектура, номера авто). В конце укажи координаты строго в формате LAT, LON "
                "(например: 52.5200, 13.4050)."
            )
        )
        ttk.Entry(prompt_frame, textvariable=self.new_round_prompt_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        refine_frame = ttk.Frame(self, padding=(8, 0, 8, 6))
        refine_frame.pack(fill=tk.X)
        ttk.Label(refine_frame, text="Промпт уточнения:").pack(side=tk.LEFT)
        self.refine_prompt_var = tk.StringVar(
            value=(
                "Я передвинулся в рамках ЭТОГО ЖЕ раунда. Уточни локацию с учётом новых улик "
                "и дай обновлённые координаты строго в формате LAT, LON."
            )
        )
        ttk.Entry(refine_frame, textvariable=self.refine_prompt_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        self.status_var = tk.StringVar(value="Выберите область экрана и поле чата на любом мониторе.")
        ttk.Label(self, textvariable=self.status_var, padding=(8, 0, 8, 4)).pack(fill=tk.X)

        self.map_widget = tkintermapview.TkinterMapView(self, width=980, height=520, corner_radius=0)
        self.map_widget.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        self.map_widget.set_position(48.8566, 2.3522)
        self.map_widget.set_zoom(4)

    def _register_hotkeys(self):
        def _worker():
            try:
                keyboard.add_hotkey("F9", lambda: self.after(0, self.start_new_round))
                keyboard.add_hotkey("F10", lambda: self.after(0, self.update_map_from_clipboard))
                keyboard.add_hotkey("F11", lambda: self.after(0, self.refine_current_round))
                keyboard.wait()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _update_round_label(self):
        if self.round_num <= 0:
            self.round_var.set("Раунд: не начат")
        else:
            self.round_var.set(f"Раунд #{self.round_num} (уточнений: {self.refine_step})")

    def reset_rounds(self):
        self.round_num = 0
        self.refine_step = 0
        self._update_round_label()
        self.status_var.set("Счётчик раундов сброшен.")

    def select_capture_region(self):
        self.withdraw()
        self.after(150, lambda: RegionSelector(self, self._set_capture_region))

    def _set_capture_region(self, region):
        self.deiconify()
        if region:
            self.capture_region = region
            self.status_var.set(f"Область скриншота: {region}")

    def select_chat_region(self):
        self.withdraw()
        self.after(150, lambda: RegionSelector(self, self._set_chat_region))

    def _set_chat_region(self, region):
        self.deiconify()
        if region:
            self.chat_region = region
            self.status_var.set(f"Область поля чата: {region}")

    def _grab_capture_image(self) -> Image.Image:
        x1, y1, x2, y2 = self.capture_region
        w, h = x2 - x1, y2 - y1
        if w <= 0 or h <= 0:
            raise ValueError("Некорректная область захвата.")
        with mss.mss() as sct:
            raw = sct.grab({"left": x1, "top": y1, "width": w, "height": h})
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    def capture_only_to_clipboard(self):
        if not self.capture_region:
            messagebox.showwarning("Не выбрана область", "Сначала выберите область экрана.")
            return
        try:
            img = self._grab_capture_image()
            copy_image_to_clipboard_windows(img)
            self.status_var.set(f"Скриншот ({img.width}x{img.height}) скопирован в буфер обмена.")
        except Exception as exc:
            self.status_var.set(f"Ошибка захвата: {exc}")

    def start_new_round(self):
        self.round_num += 1
        self.refine_step = 0
        self._update_round_label()

        prompt = (
            f"[НОВЫЙ РАУНД #{self.round_num} — ИЗОЛИРОВАННЫЙ ЗАПРОС]\n"
            f"ВАЖНО: Полностью игнорируй все предыдущие раунды, локации, страны и координаты из этого чата. "
            f"Это совершенно новое место.\n"
            f"{self.new_round_prompt_var.get().strip()}"
        )
        self._send_capture_with_prompt(prompt, mode_label=f"Раунд #{self.round_num}")

    def refine_current_round(self):
        if self.round_num <= 0:
            messagebox.showwarning("Нет активного раунда", "Сначала нажмите «3. Новый раунд (F9)».")
            return

        self.refine_step += 1
        self._update_round_label()

        prompt = (
            f"[УТОЧНЕНИЕ РАУНДА #{self.round_num}, кадр #{self.refine_step}]\n"
            f"Не начинай новый раунд: это продолжение текущего Раунда #{self.round_num} после перемещения. "
            f"{self.refine_prompt_var.get().strip()}"
        )
        self._send_capture_with_prompt(prompt, mode_label=f"Уточнение R#{self.round_num} #{self.refine_step}")

    def _send_capture_with_prompt(self, prompt: str, mode_label: str):
        if self._busy:
            return
        if not self.capture_region or not self.chat_region:
            messagebox.showwarning("Не выбраны области", "Сначала выберите область экрана и поле ввода чата.")
            return

        self._busy = True
        try:
            self.status_var.set(f"[{mode_label}] 1/5: снимаю область...")
            self.update_idletasks()
            img = self._grab_capture_image()

            self.status_var.set(f"[{mode_label}] 2/5: кладу картинку в буфер...")
            self.update_idletasks()
            copy_image_to_clipboard_windows(img)
            time.sleep(0.15)

            cx = (self.chat_region[0] + self.chat_region[2]) // 2
            cy = (self.chat_region[1] + self.chat_region[3]) // 2

            self.status_var.set(f"[{mode_label}] 3/5: кликаю в чат ({cx}, {cy}) и вставляю кадр...")
            self.update_idletasks()
            pyautogui.moveTo(cx, cy, duration=0.1)
            pyautogui.click(cx, cy)
            time.sleep(0.25)
            paste_shortcut()

            pause = max(0.2, float(self.wait_var.get()))
            self.status_var.set(f"[{mode_label}] 4/5: жду превью ({pause:.1f}с) и вставляю промпт...")
            self.update_idletasks()
            time.sleep(pause)

            pyperclip.copy(prompt)
            time.sleep(0.15)
            paste_shortcut()
            time.sleep(0.25)

            if self.auto_enter_var.get():
                self.status_var.set(f"[{mode_label}] 5/5: нажимаю Enter...")
                self.update_idletasks()
                press_enter_winapi()
                self.status_var.set(f"[{mode_label}] Отправлено. Скопируйте ответ и нажмите F10.")
            else:
                self.status_var.set(f"[{mode_label}] Вставлено (Enter отключён). Отправьте вручную.")
        except Exception as exc:
            self.status_var.set(f"Ошибка отправки: {exc}")
        finally:
            self._busy = False

    def update_map_from_clipboard(self):
        text = pyperclip.paste()
        match = COORD_PATTERN.search(text)
        if not match:
            self.status_var.set("В буфере обмена не найдены координаты формата LAT, LON.")
            return

        lat, lon = float(match.group(1)), float(match.group(2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            self.status_var.set(f"Некорректные координаты: {lat}, {lon}")
            return

        if self.marker:
            self.marker.delete()
        self.map_widget.set_position(lat, lon)
        self.map_widget.set_zoom(8)
        label = f"R#{max(1, self.round_num)}: {lat:.4f}, {lon:.4f}"
        self.marker = self.map_widget.set_marker(lat, lon, text=label)
        self.status_var.set(f"Показано на карте ({label}).")


if __name__ == "__main__":
    enable_per_monitor_dpi_awareness()
    app = ScreenGeoApp()
    app.mainloop()