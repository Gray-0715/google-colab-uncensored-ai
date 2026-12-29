"""Obsidian hardware-console Windows launcher for one Muse Colab runtime."""

from __future__ import annotations

import ctypes
import os
import threading
from pathlib import Path
from queue import Empty, Queue
from subprocess import SubprocessError

import customtkinter as ctk
from PIL import Image, ImageTk

from muse_colab import APP_DIR, NOTEBOOK_URL, Lifecycle, open_t3, read_json, validate_settings, write_json

BG = "#0B0B0E"
PANEL = "#131318"
PANEL_HOVER = "#1C1C24"
HAIRLINE = "#23232E"
SILVER = "#F3F2F7"
SILVER_MID = "#B8B5C4"
SILVER_DIM = "#7D7A8A"
CRIMSON = "#C82342"
CRIMSON_HOVER = "#DF2E4F"
CRIMSON_RING = "#3B131E"
ONLINE = "#34D399"
AMBER = "#F5B041"
FONT = "Segoe UI"

ICON_ICO = Path(__file__).with_name("colab_gpu.ico")
ICON_PNG = Path(__file__).with_name("colab_gpu_icon.png")
CONFIG = APP_DIR / "launcher.json"
APP_USER_MODEL_ID = "MuseColab.CloudGPU.1"

WINDOW_WIDTH = 420
WINDOW_HEIGHT = 478
SETTINGS_HEIGHT = 136
PAIRING_HEIGHT = 50


def _set_win32_taskbar_icon(window: ctk.CTk, ico_path: Path) -> list[int]:
    """Apply both big (taskbar/Alt-Tab) and small (titlebar) Win32 icons."""
    if os.name != "nt" or not ico_path.is_file():
        return []
    user32 = ctypes.windll.user32
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    WM_SETICON = 0x0080
    ICON_SMALL = 0
    ICON_BIG = 1

    window.update_idletasks()
    hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
    handles: list[int] = []
    for size, slot in ((48, ICON_BIG), (16, ICON_SMALL)):
        hicon = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, size, size, LR_LOADFROMFILE)
        if hicon:
            user32.SendMessageW(hwnd, WM_SETICON, slot, hicon)
            handles.append(hicon)
    return handles


class Launcher(ctk.CTk):
    def __init__(self):
        super().__init__(fg_color=BG)
        self.title("Muse Colab")
        self.resizable(False, False)
        self.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self._tk_icons: list[ImageTk.PhotoImage] = []
        self._win32_icons: list[int] = []
        self._apply_icons()
        self.after(120, self._apply_icons)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self.updates = Queue()
        self.lifecycle = Lifecycle(self.updates.put)
        self.worker = None
        self.pending = None
        self.app_state = "Offline"
        self.is_retry = False
        self.exit_requested = False
        self.settings_visible = False
        self.pairing_visible = False
        self.quota_worker = None
        self.quota_refresh_pending = False
        self.settings = {"notebook_url": NOTEBOOK_URL}
        config_error = ""
        if CONFIG.is_file():
            try:
                self.settings = validate_settings(read_json(CONFIG).get("notebook_url", ""))
            except (TypeError, OSError, ValueError):
                config_error = "Saved settings could not be read. Defaults are ready to use."
        self.build()
        self.apply_update({"state": "Offline", "detail": config_error})
        self.refresh_quota()
        if self.lifecycle.journal.exists():
            self.begin(self.lifecycle.startup_recover, "Starting Colab", "Checking the previous Colab runtime…")
        self.after(80, self.check_updates)

    def _apply_icons(self):
        try:
            if ICON_ICO.is_file():
                self.iconbitmap(str(ICON_ICO))
                self._win32_icons = _set_win32_taskbar_icon(self, ICON_ICO)
            if ICON_PNG.is_file() and not self._tk_icons:
                img = Image.open(ICON_PNG).convert("RGBA")
                for sz in (64, 32, 16):
                    self._tk_icons.append(ImageTk.PhotoImage(img.resize((sz, sz), Image.LANCZOS)))
                self.iconphoto(True, *self._tk_icons)
        except Exception:
            pass

    def build(self):
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=26, pady=(22, 20))

        # Header bar: brand icon + title on left, quiet refresh + settings icons on right
        header = ctk.CTkFrame(body, fg_color="transparent")
        header.pack(fill="x")

        brand = ctk.CTkFrame(header, fg_color="transparent")
        brand.pack(side="left")
        if ICON_PNG.is_file():
            logo = ctk.CTkImage(light_image=Image.open(ICON_PNG), dark_image=Image.open(ICON_PNG), size=(28, 28))
            ctk.CTkLabel(brand, text="", image=logo).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(brand, text="Muse Colab", text_color=SILVER,
                     font=(FONT, 20, "bold")).pack(side="left")

        actions = ctk.CTkFrame(header, fg_color="transparent")
        actions.pack(side="right")
        self.refresh_button = ctk.CTkButton(
            actions, text="↻", width=34, height=32, command=self.refresh_quota,
            fg_color=PANEL, hover_color=PANEL_HOVER, border_width=1, border_color=HAIRLINE,
            text_color=SILVER_MID, font=(FONT, 15), corner_radius=9,
        )
        self.refresh_button.pack(side="left", padx=(0, 8))
        self.settings_button = ctk.CTkButton(
            actions, text="⚙", width=34, height=32, command=self.toggle_settings,
            fg_color=PANEL, hover_color=PANEL_HOVER, border_width=1, border_color=HAIRLINE,
            text_color=SILVER_MID, font=(FONT, 15), corner_radius=9,
        )
        self.settings_button.pack(side="left")

        # Recessed 2-column telemetry strip
        telemetry = ctk.CTkFrame(body, fg_color=PANEL, border_color=HAIRLINE,
                                 border_width=1, corner_radius=12)
        telemetry.pack(fill="x", pady=(16, 0))
        telemetry.grid_columnconfigure(0, weight=1, uniform="stat")
        telemetry.grid_columnconfigure(2, weight=1, uniform="stat")

        left_stat = ctk.CTkFrame(telemetry, fg_color="transparent")
        left_stat.grid(row=0, column=0, padx=16, pady=11, sticky="w")
        ctk.CTkLabel(left_stat, text="Compute units", text_color=SILVER_DIM,
                     font=(FONT, 11)).pack(anchor="w")
        self.cu_value = ctk.CTkLabel(left_stat, text="—", text_color=SILVER,
                                     font=(FONT, 16, "bold"))
        self.cu_value.pack(anchor="w", pady=(1, 0))

        ctk.CTkFrame(telemetry, fg_color=HAIRLINE, width=1, height=32).grid(row=0, column=1, pady=10)

        right_stat = ctk.CTkFrame(telemetry, fg_color="transparent")
        right_stat.grid(row=0, column=2, padx=16, pady=11, sticky="w")
        ctk.CTkLabel(right_stat, text="Active runtimes", text_color=SILVER_DIM,
                     font=(FONT, 11)).pack(anchor="w")
        self.sessions_value = ctk.CTkLabel(right_stat, text="—", text_color=SILVER,
                                           font=(FONT, 16, "bold"))
        self.sessions_value.pack(anchor="w", pady=(1, 0))

        # Hero power core: razor-sharp circular crimson switch directly on obsidian canvas
        power_wrap = ctk.CTkFrame(body, fg_color="transparent")
        power_wrap.pack(pady=(22, 16))
        self.toggle_button = ctk.CTkButton(
            power_wrap, text="⏻\nON", width=128, height=128, corner_radius=64,
            command=self.toggle, fg_color=CRIMSON, hover_color=CRIMSON_HOVER,
            border_width=2, border_color="#E94A68", bg_color=BG,
            text_color=SILVER, font=(FONT, 20, "bold"),
        )
        self.toggle_button.pack()

        # Live status readout (centered, quiet hierarchy)
        status_row = ctk.CTkFrame(body, fg_color="transparent")
        status_row.pack()
        self.dot = ctk.CTkLabel(status_row, text="●", text_color=SILVER_DIM,
                                font=(FONT, 12), width=14)
        self.dot.pack(side="left", padx=(0, 6))
        self.state_label = ctk.CTkLabel(status_row, text="Offline", text_color=SILVER,
                                        font=(FONT, 15, "bold"))
        self.state_label.pack(side="left")

        self.details = ctk.CTkLabel(
            body, text="Ready to launch Colab runtime", text_color=SILVER_DIM,
            justify="center", wraplength=356, height=34, font=(FONT, 12),
        )
        self.details.pack(fill="x", pady=(3, 12))

        # Optional pairing fallback row (shown only while waiting for Colab)
        self.pairing = ctk.CTkFrame(body, fg_color="transparent")
        self.pairing_entry = ctk.CTkEntry(
            self.pairing, placeholder_text="Paste tunnel URL (optional fallback)",
            fg_color=PANEL, border_color=HAIRLINE, text_color=SILVER,
            height=34, corner_radius=9, show="•",
        )
        self.pairing_entry.pack(side="left", fill="x", expand=True)
        self.pairing_entry.bind("<Return>", lambda _: self.submit_pairing())
        ctk.CTkButton(
            self.pairing, text="Use", width=56, height=34, command=self.submit_pairing,
            fg_color=PANEL, hover_color=PANEL_HOVER, border_width=1, border_color=HAIRLINE,
            text_color=SILVER, corner_radius=9,
        ).pack(side="right", padx=(8, 0))

        # Primary client CTA + quiet backup link
        self.chat_button = ctk.CTkButton(
            body, text="Open T3 Code", height=42, command=self.open_client,
            fg_color=PANEL, hover_color=PANEL_HOVER, border_width=1, border_color=HAIRLINE,
            text_color=SILVER, text_color_disabled=SILVER_DIM,
            font=(FONT, 14, "bold"), corner_radius=10, state="disabled",
        )
        self.chat_button.pack(fill="x")

        self.harness_button = ctk.CTkButton(
            body, text="DeepSeek Harness backup", height=24,
            command=lambda: self.lifecycle.request_harness(),
            fg_color="transparent", hover_color=PANEL,
            text_color=SILVER_DIM, text_color_disabled="#4A4856",
            font=(FONT, 11), corner_radius=6, state="disabled",
        )
        self.harness_button.pack(pady=(6, 0))

        # Collapsible Settings drawer
        self.drawer = ctk.CTkFrame(body, fg_color=PANEL, border_color=HAIRLINE,
                                   border_width=1, corner_radius=12)
        self.url_field = self.setting_entry("Colab notebook URL", self.settings["notebook_url"])
        save_row = ctk.CTkFrame(self.drawer, fg_color="transparent")
        save_row.pack(fill="x", padx=14, pady=(10, 12))
        ctk.CTkButton(
            save_row, text="Save", width=68, height=30, corner_radius=8,
            fg_color=CRIMSON, hover_color=CRIMSON_HOVER, text_color=SILVER,
            font=(FONT, 12, "bold"), command=self.save_settings,
        ).pack(side="right")
        self.settings_note = ctk.CTkLabel(
            save_row, text="", width=240, wraplength=235,
            anchor="w", justify="left", text_color=SILVER_DIM, font=(FONT, 11),
        )
        self.settings_note.pack(side="left")

    def setting_entry(self, label: str, value: str):
        ctk.CTkLabel(self.drawer, text=label, anchor="w", text_color=SILVER_DIM,
                     font=(FONT, 11)).pack(fill="x", padx=14, pady=(10, 3))
        entry = ctk.CTkEntry(self.drawer, fg_color=BG, border_color=HAIRLINE,
                             text_color=SILVER, height=30, corner_radius=8)
        entry.insert(0, value)
        entry.pack(fill="x", padx=14)
        return entry

    def toggle_settings(self):
        self.settings_visible = not self.settings_visible
        if self.settings_visible:
            self.drawer.pack(fill="x", pady=(12, 0))
            self.settings_button.configure(fg_color=PANEL_HOVER, text_color=SILVER)
        else:
            self.drawer.pack_forget()
            self.settings_button.configure(fg_color=PANEL, text_color=SILVER_MID)
        self.resize_panel()

    def resize_panel(self):
        height = WINDOW_HEIGHT + (SETTINGS_HEIGHT if self.settings_visible else 0)
        if self.pairing_visible:
            height += PAIRING_HEIGHT
        self.geometry(f"{WINDOW_WIDTH}x{height}")

    def save_settings(self):
        try:
            values = validate_settings(self.url_field.get())
            write_json(CONFIG, values)
        except (ValueError, OSError) as error:
            self.settings_note.configure(text=Lifecycle.safe_error(error), text_color="#FF8EA1")
            return
        self.settings = values
        self.settings_note.configure(text="Saved for the next ON.", text_color=SILVER_DIM)

    def begin(self, action, state, detail):
        self.apply_update({"state": state, "detail": detail})
        self.worker = threading.Thread(target=action, daemon=False)
        self.worker.start()

    def toggle(self):
        if self.app_state == "Offline":
            self.lifecycle = Lifecycle(self.updates.put)
            settings = self.settings.copy()
            self.begin(lambda: self.lifecycle.start(settings), "Starting Colab", "Checking local prerequisites…")
        elif self.is_retry:
            self.lifecycle.request_stop()
            self.begin(self.lifecycle.stop, "Shutting Down", "Checking the Colab assignment…")
        elif self.app_state != "Shutting Down":
            self.lifecycle.request_stop()
            self.apply_update({"state": "Shutting Down", "detail": "Closing this session…"})

    def open_client(self):
        try:
            open_t3()
        except (OSError, RuntimeError) as error:
            self.details.configure(text=Lifecycle.safe_error(error))

    def submit_pairing(self):
        try:
            self.lifecycle.submit_pairing(self.pairing_entry.get())
        except ValueError as error:
            self.details.configure(text=Lifecycle.safe_error(error))
        else:
            self.pairing_entry.delete(0, "end")
            self.details.configure(text="Checking the tunnel…")

    def refresh_quota(self):
        if self.quota_worker and self.quota_worker.is_alive():
            self.quota_refresh_pending = True
            return
        self.refresh_button.configure(state="disabled")

        def fetch():
            try:
                balance, count = self.lifecycle.cli.quota()
                payload = {"cu": f"{balance:,.2f} CU", "sessions": str(count)}
            except (OSError, RuntimeError, SubprocessError):
                payload = {"cu": "Unavailable", "sessions": "—"}
            self.updates.put({"quota": payload})

        self.quota_worker = threading.Thread(target=fetch, daemon=True)
        self.quota_worker.start()

    def check_updates(self):
        try:
            while True:
                update = self.updates.get_nowait()
                if "quota" in update:
                    q = update["quota"]
                    self.cu_value.configure(text=q["cu"])
                    self.sessions_value.configure(text=q["sessions"])
                    self.refresh_button.configure(state="normal")
                    if self.quota_refresh_pending:
                        self.quota_refresh_pending = False
                        self.after(100, self.refresh_quota)
                    continue
                if "backup_error" in update:
                    self.details.configure(text=update["backup_error"])
                    continue
                if self.lifecycle.cancel.is_set() and update["state"] not in ("Offline", "Shutting Down"):
                    continue
                self.pending = update
        except Empty:
            pass
        if self.pending:
            finishing = self.pending["state"] == "Offline" or self.pending.get("retry")
            if not finishing or not (self.worker and self.worker.is_alive()):
                self.apply_update(self.pending)
                self.pending = None
        if self.exit_requested and self.app_state == "Offline":
            self.destroy()
            return
        if self.exit_requested and self.is_retry:
            self.exit_requested = False
        self.after(80, self.check_updates)

    def apply_update(self, update):
        self.app_state = update["state"]
        self.is_retry = update.get("retry", False)
        detail = update["detail"] or ("Ready to launch Colab runtime" if self.app_state == "Offline" else "")
        fallback = bool(update.get("fallback"))
        online = self.app_state == "Online" and not update.get("reconnecting")
        busy = self.app_state == "Shutting Down" and not self.is_retry

        self.state_label.configure(text=self.app_state)
        self.details.configure(text=detail, text_color=AMBER if fallback else SILVER_DIM)

        if fallback:
            dot_color = AMBER
        elif online:
            dot_color = ONLINE
        elif self.app_state == "Offline" and not update["detail"]:
            dot_color = SILVER_DIM
        else:
            dot_color = CRIMSON_HOVER
        self.dot.configure(text_color=dot_color)

        if self.app_state == "Offline":
            self.toggle_button.configure(
                text="⏻\nON", fg_color=CRIMSON, hover_color=CRIMSON_HOVER,
                border_width=2, border_color="#E94A68", state="normal",
            )
        else:
            ring_border = ONLINE if online else (AMBER if fallback else CRIMSON)
            self.toggle_button.configure(
                text="⏻\nOFF", fg_color="#1D1419" if not busy else PANEL,
                hover_color="#321822", border_width=2,
                border_color=ring_border if not busy else HAIRLINE,
                state="disabled" if busy else "normal",
            )

        self.chat_button.configure(
            state="normal" if online else "disabled",
            fg_color=PANEL_HOVER if online else PANEL,
            border_color=SILVER_DIM if online else HAIRLINE,
        )
        self.harness_button.configure(state="normal" if online else "disabled")

        pairing_visible = self.app_state == "Waiting for Colab"
        if pairing_visible != self.pairing_visible:
            self.pairing_visible = pairing_visible
            if pairing_visible:
                self.pairing.pack(before=self.chat_button, fill="x", pady=(0, 12))
            else:
                self.pairing_entry.delete(0, "end")
                self.pairing.pack_forget()
            self.resize_panel()
        if update.get("refresh"):
            self.refresh_quota()

    def on_close(self):
        if self.app_state == "Offline":
            self.destroy()
            return
        self.exit_requested = True
        if self.is_retry:
            self.begin(self.lifecycle.stop, "Shutting Down", "Checking the Colab assignment…")
        elif self.app_state != "Shutting Down":
            self.lifecycle.request_stop(hard=False)
            self.apply_update({"state": "Shutting Down", "detail": "Closing the Muse session…"})


def main():
    mutex = None
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        except Exception:
            pass
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
        mutex = kernel.CreateMutexW(None, False, "Local\\MuseColabLauncher")
        if ctypes.get_last_error() == 183:
            kernel.CloseHandle(mutex)
            return
        if not mutex:
            raise OSError("The launcher couldn't reserve its Windows instance lock.")
    try:
        ctk.set_appearance_mode("dark")
        Launcher().mainloop()
    finally:
        if mutex:
            kernel.CloseHandle(mutex)


if __name__ == "__main__":
    main()
