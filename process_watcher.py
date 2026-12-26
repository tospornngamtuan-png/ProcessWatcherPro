# -*- coding: utf-8 -*-
"""
Process Watcher Pro
Windows process monitor + configurable automation actions.

Requirements:
    python -m pip install psutil

Optional:
    python -m pip install pyinstaller

Features:
- Monitor a process by executable name
- Launch a chosen executable if monitored process is missing
- Editable ordered action list:
    * Delay (หน่วงเวลา)
    * Launch program (เปิดโปรแกรม)
    * Close process (ปิดโปรแกรม)
    * Send key to target window (ส่งคีย์ เช่น alt+F4)
    * Click mouse in target window (คลิกเมาส์)
    * Write text to target window (ส่งข้อความ)
- Save/load JSON profiles
- Start/stop automation
"""

import json
import os
import subprocess
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

if os.name == "nt":
    import ctypes
    from ctypes import wintypes
else:
    ctypes = None
    wintypes = None

APP_TITLE = "Process Watcher Pro"
CONFIG_DIR = Path(os.getenv("APPDATA", str(Path.home()))) / "ProcessWatcherPro"
CONFIG_DIR.mkdir(parents=True, exist_ok=True)
DEFAULT_PROFILE = CONFIG_DIR / "default_profile.json"

ACTION_TYPES = {
    "delay": "หน่วงเวลา",
    "launch": "เปิดโปรแกรม",
    "close_process": "ปิดโปรแกรม",
    "key": "ส่งคีย์ (เบื้องหลัง)",
    "click": "คลิกเมาส์ (เบื้องหลัง)",
    "text": "ส่งข้อความ (เบื้องหลัง)",
}

# Virtual-key codes used by SendMessage/PostMessage.
VK = {
    "BACKSPACE": 0x08, "TAB": 0x09, "ENTER": 0x0D, "SHIFT": 0x10,
    "CTRL": 0x11, "ALT": 0x12, "PAUSE": 0x13, "CAPSLOCK": 0x14,
    "ESC": 0x1B, "SPACE": 0x20, "PAGEUP": 0x21, "PAGEDOWN": 0x22,
    "END": 0x23, "HOME": 0x24, "LEFT": 0x25, "UP": 0x26,
    "RIGHT": 0x27, "DOWN": 0x28, "INSERT": 0x2D, "DELETE": 0x2E,
    "0": 0x30, "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34,
    "5": 0x35, "6": 0x36, "7": 0x37, "8": 0x38, "9": 0x39,
}
for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    VK[letter] = ord(letter)
for digit in range(1, 13):
    VK[f"F{digit}"] = 0x70 + digit - 1

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002


def win_api():
    if os.name != "nt":
        raise RuntimeError("ฟังก์ชันส่งคีย์เบื้องหลังใช้ได้เฉพาะ Windows")
    user32 = ctypes.windll.user32
    user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
    user32.EnumWindows.restype = ctypes.c_bool
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    return user32


def list_windows():
    user32 = win_api()
    results = []
    enum_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    @enum_type
    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        title_buf = ctypes.create_unicode_buffer(max(length + 1, 2))
        user32.GetWindowTextW(hwnd, title_buf, len(title_buf))
        title = title_buf.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        results.append({"hwnd": int(hwnd), "title": title, "pid": int(pid.value)})
        return True

    user32.EnumWindows(callback, 0)
    return results


def parse_key_sequence(value):
    """Parse e.g. F11 or ALT+F4 into a list of virtual keys."""
    parts = [p.strip().upper() for p in value.split("+") if p.strip()]
    if not parts:
        raise ValueError("กรุณาระบุคีย์ เช่น F11 หรือ ALT+F4")
    out = []
    for part in parts:
        if len(part) == 1 and part.isalpha():
            out.append(VK[part])
        elif part in VK:
            out.append(VK[part])
        else:
            raise ValueError(f"ไม่รู้จักคีย์: {part}")
    return out


def send_background_key(hwnd, key_sequence, hold_ms=70):
    """Post key down/up messages to a window without foreground activation supporting combinations like ALT+F4."""
    user32 = win_api()
    hwnd = wintypes.HWND(int(hwnd))
    keys = parse_key_sequence(key_sequence)
    
    # Press all keys in sequence (modifiers first)
    for vk in keys:
        user32.PostMessageW(hwnd, WM_KEYDOWN, vk, 1)
        time.sleep(0.01)
        
    time.sleep(max(0, hold_ms) / 1000.0)
    
    # Release all keys in reverse order
    for vk in reversed(keys):
        lparam_up = 1 | (1 << 30) | (1 << 31)
        user32.PostMessageW(hwnd, WM_KEYUP, vk, lparam_up)
        time.sleep(0.015)


def send_background_text(hwnd, text):
    user32 = win_api()
    for char in text:
        user32.PostMessageW(wintypes.HWND(int(hwnd)), WM_CHAR, ord(char), 1)
        time.sleep(0.005)


def send_background_click(hwnd, x, y, button="left"):
    user32 = win_api()
    target = wintypes.HWND(int(hwnd))
    lparam = ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)
    if button.lower() == "right":
        down, up, flags = WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON
    else:
        down, up, flags = WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON
    user32.PostMessageW(target, down, flags, lparam)
    time.sleep(0.05)
    user32.PostMessageW(target, up, 0, lparam)


class ActionDialog(tk.Toplevel):
    def __init__(self, parent, action=None):
        super().__init__(parent)
        self.title("เพิ่ม / แก้ไข Action")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.result = None
        self.action = action or {"type": "delay", "seconds": 2}
        self.type_var = tk.StringVar(value=self.action.get("type", "delay"))
        self.fields = {}

        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="ประเภท Action:").grid(row=0, column=0, sticky="w", pady=4)
        types = list(ACTION_TYPES.items())
        self.type_combo = ttk.Combobox(
            body, state="readonly", width=30,
            values=[f"{k} — {v}" for k, v in types]
        )
        current_type = self.type_var.get()
        self.type_combo.set(f"{current_type} — {ACTION_TYPES.get(current_type, current_type)}")
        self.type_combo.grid(row=0, column=1, sticky="ew", pady=4)
        self.type_combo.bind("<<ComboboxSelected>>", self._type_changed)

        self.form = ttk.Frame(body)
        self.form.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 10))
        buttons = ttk.Frame(body)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e")
        ttk.Button(buttons, text="ยกเลิก", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="บันทึก Action", command=self._save).pack(side="right")
        self._render_fields()
        self.bind("<Return>", lambda e: self._save())
        self.wait_visibility()
        self.focus_set()

    def _type_changed(self, _event=None):
        self.type_var.set(self.type_combo.get().split(" — ", 1)[0])
        self._render_fields()

    def _add_field(self, key, label, default="", row=0, choices=None):
        ttk.Label(self.form, text=label).grid(row=row, column=0, sticky="w", pady=5, padx=(0, 8))
        if choices:
            var = tk.StringVar(value=str(default))
            widget = ttk.Combobox(self.form, textvariable=var, values=choices, state="readonly", width=32)
        else:
            var = tk.StringVar(value=str(default))
            widget = ttk.Entry(self.form, textvariable=var, width=35)
        widget.grid(row=row, column=1, sticky="ew", pady=5)
        self.fields[key] = var

    def _render_fields(self):
        for child in self.form.winfo_children():
            child.destroy()
        self.fields.clear()
        a = self.action
        typ = self.type_var.get()
        
        if typ == "delay":
            self._add_field("seconds", "หน่วงเวลา (วินาที)", a.get("seconds", 2), 0)
        elif typ == "launch":
            self._add_field("path", "พาธไฟล์โปรแกรม", a.get("path", ""), 0)
            ttk.Button(self.form, text="เลือก...", command=self._pick_exe).grid(row=0, column=2, padx=5)
            self._add_field("args", "อาร์กิวเมนต์", a.get("args", ""), 1)
            self._add_field("wait_after", "รอหลังเปิด (วินาที)", a.get("wait_after", 0), 2)
        elif typ == "close_process":
            self._add_field("process_name", "ชื่อโปรเซส (.exe)", a.get("process_name", ""), 0)
            ttk.Label(self.form, text="เช่น notepad.exe หรือ HD-Player.exe").grid(row=1, column=1, sticky="w")
        elif typ == "key":
            self._add_field("key", "คีย์ / ชุดคีย์ (เช่น ALT+F4)", a.get("key", "ALT+F4"), 0)
            self._add_field("hold_ms", "เวลาค้าง (ms)", a.get("hold_ms", 70), 1)
            self._add_field("target", "หน้าต่าง (ข้อความชื่อ)", a.get("target", ""), 2)
            ttk.Label(self.form, text="เว้นชื่อหน้าต่างเพื่อใช้เป้าหมายหลักด้านบน").grid(row=3, column=1, sticky="w")
        elif typ == "click":
            self._add_field("x", "ตำแหน่ง X ในหน้าต่าง", a.get("x", 100), 0)
            self._add_field("y", "ตำแหน่ง Y ในหน้าต่าง", a.get("y", 100), 1)
            self._add_field("button", "ปุ่มเมาส์", a.get("button", "left"), 2, ["left", "right"])
            self._add_field("target", "หน้าต่าง (ข้อความชื่อ)", a.get("target", ""), 3)
        elif typ == "text":
            self._add_field("text", "ข้อความ", a.get("text", ""), 0)
            self._add_field("target", "หน้าต่าง (ข้อความชื่อ)", a.get("target", ""), 1)
            ttk.Label(self.form, text="การส่ง WM_CHAR ขึ้นกับโปรแกรมปลายทาง").grid(row=2, column=1, sticky="w")
        self.form.columnconfigure(1, weight=1)

    def _pick_exe(self):
        path = filedialog.askopenfilename(
            parent=self, title="เลือกโปรแกรม",
            filetypes=[("Windows programs", "*.exe;*.bat;*.cmd"), ("All files", "*.*")]
        )
        if path and "path" in self.fields:
            self.fields["path"].set(path)

    def _save(self):
        typ = self.type_var.get()
        result = {"type": typ}
        try:
            for key, var in self.fields.items():
                value = var.get().strip()
                if key in {"seconds", "wait_after"}:
                    value = float(value or "0")
                    if value < 0:
                        raise ValueError("เวลาไม่สามารถติดลบได้")
                elif key in {"hold_ms", "x", "y"}:
                    value = int(value or "0")
                result[key] = value
            if typ == "launch" and not result.get("path"):
                raise ValueError("กรุณาเลือกไฟล์โปรแกรม")
            if typ == "close_process" and not result.get("process_name"):
                raise ValueError("กรุณาระบุชื่อโปรเซสที่ต้องการปิด")
            if typ == "key":
                parse_key_sequence(result.get("key", ""))
            self.result = result
            self.destroy()
        except Exception as exc:
            messagebox.showerror("ข้อมูลไม่ถูกต้อง", str(exc), parent=self)


class ProcessWatcherPro:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("980x720")
        self.root.minsize(850, 620)
        self.stop_event = threading.Event()
        self.worker = None
        self.actions = []
        self.windows = []
        self.profile_path = DEFAULT_PROFILE
        self.monitor_var = tk.StringVar(value="HD-Player.exe")
        self.launch_var = tk.StringVar(value="")
        self.interval_var = tk.StringVar(value="5")
        self.target_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="พร้อมใช้งาน")
        self.auto_var = tk.BooleanVar(value=False)
        self._build_ui()
        self._load_profile(DEFAULT_PROFILE, quiet=True)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.refresh_windows()
        if self.auto_var.get():
            self.root.after(500, self.start_monitoring)

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)
        ttk.Label(main, text=APP_TITLE, font=("Segoe UI", 18, "bold")).pack(anchor="w")
        ttk.Label(main, text="ตรวจสอบโปรเซสและจัดลำดับงานอัตโนมัติ").pack(anchor="w", pady=(0, 10))

        monitor = ttk.LabelFrame(main, text="เฝ้าตรวจสอบ", padding=10)
        monitor.pack(fill="x")
        ttk.Label(monitor, text="ชื่อโปรเซส (.exe):").grid(row=0, column=0, sticky="w", padx=4, pady=4)
        ttk.Entry(monitor, textvariable=self.monitor_var, width=24).grid(row=0, column=1, sticky="ew", padx=4, pady=4)
        ttk.Label(monitor, text="ตรวจสอบทุก (วินาที):").grid(row=0, column=2, sticky="w", padx=4, pady=4)
        ttk.Spinbox(monitor, from_=2, to=3600, textvariable=self.interval_var, width=8).grid(row=0, column=3, sticky="w", padx=4, pady=4)

        ttk.Label(monitor, text="ถ้าไม่พบ ให้เปิดโปรแกรม:").grid(row=1, column=0, sticky="w", padx=4, pady=4)
        ttk.Entry(monitor, textvariable=self.launch_var).grid(row=1, column=1, columnspan=2, sticky="ew", padx=4, pady=4)
        ttk.Button(monitor, text="เลือกไฟล์...", command=self._pick_main_exe).grid(row=1, column=3, padx=4, pady=4)
        ttk.Label(monitor, text="หน้าต่างเป้าหมายสำหรับคีย์/เมาส์:").grid(row=2, column=0, sticky="w", padx=4, pady=4)
        self.window_combo = ttk.Combobox(monitor, textvariable=self.target_var, state="readonly")
        self.window_combo.grid(row=2, column=1, columnspan=2, sticky="ew", padx=4, pady=4)
        ttk.Button(monitor, text="รีเฟรชหน้าต่าง", command=self.refresh_windows).grid(row=2, column=3, padx=4, pady=4)
        ttk.Checkbutton(monitor, text="เริ่มตรวจสอบอัตโนมัติเมื่อเปิดโปรแกรม", variable=self.auto_var).grid(row=3, column=0, columnspan=3, sticky="w", padx=4, pady=4)
        monitor.columnconfigure(1, weight=1)
        monitor.columnconfigure(2, weight=1)

        action_frame = ttk.LabelFrame(main, text="รายการ Action (ทำตามลำดับจากบนลงล่าง)", padding=8)
        action_frame.pack(fill="both", expand=True, pady=(10, 0))
        cols = ("number", "type", "detail")
        self.tree = ttk.Treeview(action_frame, columns=cols, show="headings", height=11, selectmode="browse")
        self.tree.heading("number", text="#")
        self.tree.heading("type", text="ประเภท")
        self.tree.heading("detail", text="รายละเอียด")
        self.tree.column("number", width=45, anchor="center", stretch=False)
        self.tree.column("type", width=180, stretch=False)
        self.tree.column("detail", width=620)
        yscroll = ttk.Scrollbar(action_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")

        action_buttons = ttk.Frame(main)
        action_buttons.pack(fill="x", pady=8)
        ttk.Button(action_buttons, text="＋ เพิ่ม Action", command=self.add_action).pack(side="left")
        ttk.Button(action_buttons, text="แก้ไข", command=self.edit_action).pack(side="left", padx=5)
        ttk.Button(action_buttons, text="ลบ", command=self.delete_action).pack(side="left")
        ttk.Button(action_buttons, text="↑ เลื่อนขึ้น", command=lambda: self.move_action(-1)).pack(side="left", padx=(12, 3))
        ttk.Button(action_buttons, text="↓ เลื่อนลง", command=lambda: self.move_action(1)).pack(side="left")
        ttk.Button(action_buttons, text="ทดสอบ Action ที่เลือก", command=self.test_selected_action).pack(side="right")

        runbar = ttk.Frame(main)
        runbar.pack(fill="x", pady=(0, 8))
        self.start_btn = ttk.Button(runbar, text="▶ เริ่มเฝ้าตรวจสอบ", command=self.start_monitoring)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(runbar, text="■ หยุด", command=self.stop_monitoring, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        ttk.Button(runbar, text="บันทึกโปรไฟล์", command=self.save_profile).pack(side="left", padx=(12, 4))
        ttk.Button(runbar, text="เปิดโปรไฟล์", command=self.open_profile).pack(side="left")
        ttk.Button(runbar, text="บันทึกเป็น...", command=self.save_profile_as).pack(side="left", padx=4)

        status = ttk.LabelFrame(main, text="สถานะ / บันทึก", padding=8)
        status.pack(fill="both")
        ttk.Label(status, textvariable=self.status_var, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        self.log = tk.Text(status, height=5, wrap="word", state="disabled", font=("Consolas", 9))
        self.log.pack(fill="both", expand=True, pady=(5, 0))
        self._log("พร้อมใช้งาน — รองรับการกดปุ่มคอมโบ (เช่น ALT+F4) และปิดโปรแกรม")

    def _log(self, message):
        stamp = time.strftime("%H:%M:%S")
        self.log.configure(state="normal")
        self.log.insert("end", f"[{stamp}] {message}\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _pick_main_exe(self):
        path = filedialog.askopenfilename(
            title="เลือกโปรแกรมที่จะเปิด",
            filetypes=[("Windows programs", "*.exe;*.bat;*.cmd"), ("All files", "*.*")]
        )
        if path:
            self.launch_var.set(path)

    def refresh_windows(self):
        try:
            self.windows = list_windows()
            labels = [f'{w["title"]}  [PID {w["pid"]}, HWND {w["hwnd"]}]' for w in self.windows]
            self.window_combo.configure(values=labels)
            old = self.target_var.get()
            if old in labels:
                self.target_var.set(old)
            elif labels:
                choice = next((s for s in labels if "bluestacks" in s.lower()), labels[0])
                self.target_var.set(choice)
            else:
                self.target_var.set("")
            self._log(f"พบหน้าต่างที่มองเห็นได้ {len(labels)} หน้าต่าง")
        except Exception as exc:
            self._log(f"อ่านรายการหน้าต่างไม่สำเร็จ: {exc}")

    def _selected_hwnd(self, override_title=""):
        target = override_title.strip() or self.target_var.get().strip()
        if not target:
            raise ValueError("กรุณาเลือกหน้าต่างเป้าหมาย หรือรีเฟรชรายการหน้าต่างก่อน")
        if override_title:
            candidates = [w for w in self.windows if override_title.lower() in w["title"].lower()]
        else:
            candidates = [w for w in self.windows if f'{w["title"]}  [PID {w["pid"]}, HWND {w["hwnd"]}]' == target]
        if not candidates:
            self.refresh_windows()
            if override_title:
                candidates = [w for w in self.windows if override_title.lower() in w["title"].lower()]
            else:
                candidates = [w for w in self.windows if f'{w["title"]}  [PID {w["pid"]}, HWND {w["hwnd"]}]' == target]
        if not candidates:
            raise ValueError(f"ไม่พบหน้าต่างเป้าหมาย: {target}")
        return candidates[0]["hwnd"]

    def _render_actions(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        for i, action in enumerate(self.actions, start=1):
            typ = action.get("type", "delay")
            self.tree.insert("", "end", iid=str(i - 1), values=(i, ACTION_TYPES.get(typ, typ), self._action_detail(action)))

    @staticmethod
    def _action_detail(a):
        typ = a.get("type")
        if typ == "delay":
            return f'รอ {a.get("seconds", 0)} วินาที'
        if typ == "launch":
            return f'เปิด {a.get("path", "")} | args={a.get("args", "")} | รอ {a.get("wait_after", 0)} วินาที'
        if typ == "close_process":
            return f'ปิดโปรแกรม {a.get("process_name", "")}'
        if typ == "key":
            target = a.get("target") or "หน้าต่างหลัก"
            return f'ส่งคีย์ {a.get("key", "")} ไปยัง {target}'
        if typ == "click":
            target = a.get("target") or "หน้าต่างหลัก"
            return f'คลิก {a.get("button", "left")} ที่ X={a.get("x", 0)}, Y={a.get("y", 0)} ไปยัง {target}'
        if typ == "text":
            target = a.get("target") or "หน้าต่างหลัก"
            return f'ส่งข้อความ "{a.get("text", "")}" ไปยัง {target}'
        return str(a)

    def _selected_index(self):
        selected = self.tree.selection()
        return int(selected[0]) if selected else None

    def add_action(self):
        dialog = ActionDialog(self.root)
        self.root.wait_window(dialog)
        if dialog.result:
            self.actions.append(dialog.result)
            self._render_actions()

    def edit_action(self):
        index = self._selected_index()
        if index is None:
            messagebox.showinfo("เลือก Action", "กรุณาเลือกรายการที่ต้องการแก้ไข")
            return
        dialog = ActionDialog(self.root, dict(self.actions[index]))
        self.root.wait_window(dialog)
        if dialog.result:
            self.actions[index] = dialog.result
            self._render_actions()
            self.tree.selection_set(str(index))

    def delete_action(self):
        index = self._selected_index()
        if index is None:
            messagebox.showinfo("เลือก Action", "กรุณาเลือกรายการที่ต้องการลบ")
            return
        del self.actions[index]
        self._render_actions()

    def move_action(self, delta):
        index = self._selected_index()
        if index is None:
            return
        new_index = index + delta
        if 0 <= new_index < len(self.actions):
            self.actions[index], self.actions[new_index] = self.actions[new_index], self.actions[index]
            self._render_actions()
            self.tree.selection_set(str(new_index))

    def _execute_action(self, action, stop_event=None):
        typ = action.get("type")
        if typ == "delay":
            duration = float(action.get("seconds", 0))
            end = time.monotonic() + duration
            while time.monotonic() < end:
                if stop_event and stop_event.is_set():
                    return
                time.sleep(min(0.1, max(0, end - time.monotonic())))
            self._log(f"หน่วงเวลา {duration:g} วินาที")
        elif typ == "launch":
            path = action.get("path", "").strip()
            if not path or not os.path.isfile(path):
                raise FileNotFoundError(f"ไม่พบไฟล์โปรแกรม: {path}")
            import shlex
            args_text = action.get("args", "")
            args = shlex.split(args_text, posix=False) if args_text else []
            subprocess.Popen([path, *args], cwd=os.path.dirname(path) or None)
            self._log(f"เปิดโปรแกรม: {path}")
            wait_after = float(action.get("wait_after", 0))
            if wait_after:
                self._execute_action({"type": "delay", "seconds": wait_after}, stop_event)
        elif typ == "close_process":
            if psutil is None:
                raise RuntimeError("ต้องติดตั้ง psutil เพื่อใช้งานฟังก์ชันปิดโปรแกรม")
            target_proc = action.get("process_name", "").strip().lower()
            if not target_proc:
                raise ValueError("ไม่ได้ระบุชื่อโปรเซสที่จะปิด")
            killed_count = 0
            for proc in psutil.process_iter(["name"]):
                try:
                    if (proc.info.get("name") or "").lower() == target_proc:
                        proc.terminate()
                        killed_count += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue
            self._log(f"สั่งปิดโปรแกรม {target_proc} สำเร็จ ({killed_count} โปรเซส)")
        elif typ == "key":
            hwnd = self._selected_hwnd(action.get("target", ""))
            send_background_key(hwnd, action.get("key", "ALT+F4"), int(action.get("hold_ms", 70)))
            self._log(f'ส่งคีย์ {action.get("key")} ไปยัง HWND {hwnd} (เบื้องหลัง)')
        elif typ == "click":
            hwnd = self._selected_hwnd(action.get("target", ""))
            send_background_click(hwnd, int(action.get("x", 0)), int(action.get("y", 0)), action.get("button", "left"))
            self._log(f'คลิก {action.get("button", "left")} ที่ ({action.get("x", 0)}, {action.get("y", 0)}) ไปยัง HWND {hwnd}')
        elif typ == "text":
            hwnd = self._selected_hwnd(action.get("target", ""))
            send_background_text(hwnd, action.get("text", ""))
            self._log(f'ส่งข้อความไปยัง HWND {hwnd}')
        else:
            raise ValueError(f"ประเภท Action ไม่รองรับ: {typ}")

    def test_selected_action(self):
        index = self._selected_index()
        if index is None:
            messagebox.showinfo("เลือก Action", "กรุณาเลือกรายการที่ต้องการทดสอบ")
            return
        if not messagebox.askyesno("ยืนยัน", "เรียกใช้ Action ที่เลือกทันทีหรือไม่?"):
            return
        try:
            self._execute_action(self.actions[index])
            self.status_var.set("ทดสอบ Action เสร็จแล้ว")
        except Exception as exc:
            self._log(f"ทดสอบไม่สำเร็จ: {exc}")
            messagebox.showerror("Action ล้มเหลว", str(exc))

    def _process_running(self, name):
        if psutil is None:
            raise RuntimeError("ไม่พบ psutil ให้ติดตั้งด้วย python -m pip install psutil")
        wanted = name.strip().lower()
        if not wanted:
            raise ValueError("กรุณาระบุชื่อโปรเซส เช่น HD-Player.exe")
        for proc in psutil.process_iter(["name"]):
            try:
                if (proc.info.get("name") or "").lower() == wanted:
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        return False

    def start_monitoring(self):
        if psutil is None:
            messagebox.showerror("ต้องติดตั้ง psutil", "เปิด CMD แล้วรัน:\npython -m pip install psutil")
            return
        try:
            interval = float(self.interval_var.get())
            if interval < 2:
                raise ValueError("ช่วงเวลาตรวจสอบต้องไม่น้อยกว่า 2 วินาที")
            if not self.monitor_var.get().strip():
                raise ValueError("กรุณากรอกชื่อโปรเซสที่ต้องตรวจสอบ")
            if not self.launch_var.get().strip() or not os.path.isfile(self.launch_var.get().strip().strip('"')):
                raise ValueError("กรุณาเลือกไฟล์โปรแกรมที่จะเปิดเมื่อไม่พบโปรเซส")
        except Exception as exc:
            messagebox.showwarning("ตรวจสอบการตั้งค่า", str(exc))
            return
        if self.worker and self.worker.is_alive():
            return
        self.save_profile(quiet=True)
        self.stop_event.clear()
        self.worker = threading.Thread(target=self._monitor_loop, daemon=True)
        self.worker.start()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status_var.set("กำลังเฝ้าตรวจสอบ...")
        self._log("เริ่มเฝ้าตรวจสอบ")

    def _monitor_loop(self):
        missing_previous = False
        last_launch = 0.0
        while not self.stop_event.is_set():
            try:
                name = self.monitor_var.get().strip()
                found = self._process_running(name)
                if found:
                    self.root.after(0, lambda n=name: self.status_var.set(f"พบโปรเซส: {n}"))
                    if missing_previous:
                        self.root.after(0, lambda n=name: self._log(f"โปรเซสกลับมาทำงาน: {n}"))
                    missing_previous = False
                else:
                    self.root.after(0, lambda n=name: self.status_var.set(f"ไม่พบโปรเซส: {n}"))
                    if not missing_previous:
                        self.root.after(0, lambda n=name: self._log(f"ไม่พบโปรเซส: {n}"))
                    missing_previous = True
                    if time.monotonic() - last_launch >= 20:
                        try:
                            launch_path = self.launch_var.get().strip().strip('"')
                            if not launch_path or not os.path.isfile(launch_path):
                                raise FileNotFoundError(f"ไม่พบไฟล์โปรแกรม: {launch_path}")
                            subprocess.Popen([launch_path], cwd=os.path.dirname(launch_path) or None)
                            last_launch = time.monotonic()
                            self.root.after(0, lambda p=launch_path: self._log(f"สั่งเปิดโปรแกรม: {p}"))
                            for action in list(self.actions):
                                if self.stop_event.is_set():
                                    break
                                try:
                                    self._execute_action(action, self.stop_event)
                                except Exception as exc:
                                    self.root.after(0, lambda e=str(exc): self._log(f"Action ผิดพลาด: {e}"))
                                    break
                        except Exception as exc:
                            self.root.after(0, lambda e=str(exc): self._log(f"เปิดโปรแกรมไม่สำเร็จ: {e}"))
                try:
                    delay = max(2.0, float(self.interval_var.get()))
                except ValueError:
                    delay = 5.0
                self.stop_event.wait(delay)
            except Exception as exc:
                self.root.after(0, lambda e=str(exc): self._log(f"ข้อผิดพลาดตรวจสอบ: {e}"))
                self.stop_event.wait(3)
        self.root.after(0, self._monitor_stopped_ui)

    def _monitor_stopped_ui(self):
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.status_var.set("หยุดการตรวจสอบแล้ว")
        self._log("หยุดเฝ้าตรวจสอบ")

    def stop_monitoring(self):
        self.stop_event.set()
        self.status_var.set("กำลังหยุด...")

    def _profile_data(self):
        return {
            "monitor_process": self.monitor_var.get().strip(),
            "launch_path": self.launch_var.get().strip(),
            "interval_seconds": self.interval_var.get().strip(),
            "target_window": self.target_var.get().strip(),
            "auto_start": self.auto_var.get(),
            "actions": self.actions,
        }

    def save_profile(self, quiet=False):
        if not quiet and not self.profile_path:
            return self.save_profile_as()
        try:
            self.profile_path.write_text(json.dumps(self._profile_data(), ensure_ascii=False, indent=2), encoding="utf-8")
            if not quiet:
                self._log(f"บันทึกโปรไฟล์: {self.profile_path}")
                messagebox.showinfo("บันทึกแล้ว", f"บันทึกโปรไฟล์แล้ว\n{self.profile_path}")
            return True
        except Exception as exc:
            if not quiet:
                messagebox.showerror("บันทึกไม่สำเร็จ", str(exc))
            return False

    def save_profile_as(self):
        path = filedialog.asksaveasfilename(
            title="บันทึกโปรไฟล์",
            defaultextension=".json",
            initialfile="profile.json",
            filetypes=[("JSON profile", "*.json")]
        )
        if path:
            self.profile_path = Path(path)
            self.save_profile()
            
    def open_profile(self):
        path = filedialog.askopenfilename(
            title="เปิดโปรไฟล์",
            filetypes=[("JSON profile", "*.json"), ("All files", "*.*")]
        )
        if path:
            self._load_profile(Path(path))

    def _load_profile(self, path, quiet=False):
        try:
            if not path.exists():
                return
            data = json.loads(path.read_text(encoding="utf-8"))
            self.monitor_var.set(data.get("monitor_process", "HD-Player.exe"))
            self.launch_var.set(data.get("launch_path", ""))
            self.interval_var.set(str(data.get("interval_seconds", 5)))
            self.target_var.set(data.get("target_window", ""))
            self.auto_var.set(bool(data.get("auto_start", False)))
            self.actions = data.get("actions", [])
            self.profile_path = path
            if hasattr(self, "tree"):
                self._render_actions()
            if not quiet:
                self._log(f"เปิดโปรไฟล์: {path}")
        except Exception as exc:
            if not quiet:
                messagebox.showerror("เปิดโปรไฟล์ไม่สำเร็จ", str(exc))

    def _close(self):
        self.stop_event.set()
        self.save_profile(quiet=True)
        self.root.after(150, self.root.destroy)


def main():
    if os.name != "nt":
        print("โปรแกรมนี้ออกแบบสำหรับ Windows")
        return
    root = tk.Tk()
    try:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
    except tk.TclError:
        pass
    ProcessWatcherPro(root)
    root.mainloop()


if __name__ == "__main__":
    main()