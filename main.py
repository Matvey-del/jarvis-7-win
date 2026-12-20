
import sys, os, json, threading, queue, subprocess, webbrowser, urllib.request, urllib.error, re, glob, ctypes
from datetime import datetime
from PyQt5.QtCore import Qt, QTimer, pyqtSignal, QObject
from PyQt5.QtGui import QFont, QColor, QPainter, QPen, QBrush
from PyQt5.QtWidgets import QApplication, QMainWindow, QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout, QTextEdit, QFrame

try:
    import sounddevice as sd
    from vosk import Model, KaldiRecognizer
    import json as jsonlib
    VOICE_AVAILABLE = True
except Exception:
    VOICE_AVAILABLE = False

try:
    import pyttsx3
    TTS_AVAILABLE = True
except Exception:
    TTS_AVAILABLE = False

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "config.json")

DEFAULT_CONFIG = {
    "ai_enabled": True,
    "api_key": "",
    "api_url": "https://api.openai.com/v1/chat/completions",
    "model": "gpt-4o-mini",
    "wake_word": "джарвис",
    "vosk_model_path": "model",
    "sample_rate": 16000
}

def load_config():
    cfg = DEFAULT_CONFIG.copy()
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:
            pass
    return cfg


def _norm_name(value):
    value = os.path.splitext(os.path.basename(value))[0].lower()
    value = re.sub(r'[^a-zа-яё0-9]+', '', value)
    return value

def find_installed_app(app_name):
    """Find an application by display name using Start Menu shortcuts and common install locations."""
    wanted = _norm_name(app_name)
    if not wanted:
        return None

    # Start Menu shortcuts are the most reliable way to find user-installed desktop apps.
    roots = [
        os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        os.path.join(os.environ.get("USERPROFILE", ""), "Desktop"),
        os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "Desktop")
    ]
    candidates = []
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for current, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d.lower() not in ("cache", "temp")]
            for name in names:
                if name.lower().endswith((".lnk", ".url", ".exe")):
                    stem = _norm_name(name)
                    if wanted in stem or stem in wanted:
                        candidates.append(os.path.join(current, name))
    if candidates:
        # Prefer the closest name match.
        candidates.sort(key=lambda p: (0 if _norm_name(p) == wanted else 1, len(p)))
        return candidates[0]

    # Common Yandex Browser install locations (per-user and per-machine).
    if "яндекс" in app_name.lower() or "yandex" in app_name.lower():
        local = os.environ.get("LOCALAPPDATA", "")
        program_files = [os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                         os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")]
        paths = [
            os.path.join(local, "Yandex", "YandexBrowser", "Application", "browser.exe")
        ]
        for pf in program_files:
            paths.append(os.path.join(pf, "Yandex", "YandexBrowser", "Application", "browser.exe"))
        for path in paths:
            if os.path.isfile(path):
                return path

    # Search common application directories one level below vendor folders.
    search_roots = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", "")
    ]
    for root in search_roots:
        if not root or not os.path.isdir(root):
            continue
        for current, dirs, names in os.walk(root):
            depth = current[len(root):].count(os.sep)
            if depth >= 4:
                dirs[:] = []
            for name in names:
                if name.lower().endswith(".exe") and wanted in _norm_name(name):
                    return os.path.join(current, name)
    return None

def launch_installed_app(app_name):
    target = find_installed_app(app_name)
    if not target:
        return False, "Не нашёл приложение «%s». Попробуйте название из меню Пуск." % app_name
    try:
        if target.lower().endswith(".url"):
            os.startfile(target)
        elif target.lower().endswith(".lnk"):
            os.startfile(target)
        else:
            subprocess.Popen([target], shell=False)
        return True, "Запускаю %s." % app_name
    except Exception as exc:
        return False, "Не удалось запустить %s: %s" % (app_name, exc)

def minimize_other_windows():
    """Minimize visible top-level windows without terminating their processes."""
    try:
        user32 = ctypes.windll.user32
        current_pid = os.getpid()
        SW_MINIMIZE = 6
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def callback(hwnd, lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != current_pid:
                user32.ShowWindow(hwnd, SW_MINIMIZE)
            return True
        user32.EnumWindows(callback_type(callback), 0)
        return True
    except Exception:
        return False

class VoiceWorker(QObject):
    recognized = pyqtSignal(str)
    status = pyqtSignal(str)

    def __init__(self, config):
        super().__init__()
        self.config = config
        self.running = False
        self.enabled = False
        self.thread = None
        self.q = queue.Queue()

    def start(self):
        if not VOICE_AVAILABLE:
            self.status.emit("Голосовой модуль не установлен")
            return
        model_path = os.path.join(ROOT, self.config.get("vosk_model_path", "model"))
        if not os.path.isdir(model_path):
            self.status.emit("Не найдена модель Vosk: папка model")
            return
        self.running = True
        self.enabled = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False

    def toggle(self):
        self.enabled = not self.enabled
        self.status.emit("Микрофон активен" if self.enabled else "Микрофон на паузе")

    def _loop(self):
        try:
            model = Model(os.path.join(ROOT, self.config.get("vosk_model_path", "model")))
            rec = KaldiRecognizer(model, int(self.config.get("sample_rate", 16000)))
            def callback(indata, frames, time_info, status):
                if self.running:
                    self.q.put(bytes(indata))
            with sd.RawInputStream(samplerate=int(self.config.get("sample_rate",16000)),
                                   blocksize=8000, dtype="int16", channels=1, callback=callback):
                self.status.emit("Слушаю. Скажите «Джарвис» или нажмите F9")
                while self.running:
                    try:
                        data = self.q.get(timeout=0.25)
                    except queue.Empty:
                        continue
                    if not self.enabled:
                        continue
                    if rec.AcceptWaveform(data):
                        result = jsonlib.loads(rec.Result()).get("text", "").strip().lower()
                        if result:
                            self.recognized.emit(result)
        except Exception as e:
            self.status.emit("Ошибка микрофона: " + str(e))

class Orb(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(260, 260)
        self.phase = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.animate)
        self.timer.start(35)

    def animate(self):
        self.phase = (self.phase + 1) % 360
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = min(self.width(), self.height()) * 0.39
        cx, cy = self.width()/2, self.height()/2
        for i in range(4):
            p.setPen(QPen(QColor(0, 170, 255, 150-i*25), 2 if i == 0 else 1))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(int(cx-r-i*13), int(cy-r-i*13), int((r+i*13)*2), int((r+i*13)*2))
        p.setPen(QPen(QColor(75, 210, 255, 180), 2))
        p.drawArc(int(cx-r), int(cy-r), int(2*r), int(2*r), self.phase*16, 105*16)
        p.drawArc(int(cx-r), int(cy-r), int(2*r), int(2*r), (self.phase+180)*16, 75*16)
        p.setPen(QPen(QColor(80, 210, 255, 220), 1))
        p.setBrush(QBrush(QColor(0, 100, 170, 35)))
        p.drawEllipse(int(cx-r*0.56), int(cy-r*0.56), int(r*1.12), int(r*1.12))
        p.setFont(QFont("Segoe UI", 18, QFont.Light))
        p.setPen(QColor(160, 235, 255))
        p.drawText(self.rect(), Qt.AlignCenter, "J.A.R.V.I.S.")


class PresenceAnimation(QWidget):
    """Brief Iron-Man-style HUD pulse shown when JARVIS answers 'I'm here'."""
    def __init__(self, parent=None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(340, 340)
        self.phase = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(25)
        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.timeout.connect(self.close)

    def show_pulse(self):
        if self.parent():
            center = self.parent().geometry().center()
            self.move(center.x()-self.width()//2, center.y()-self.height()//2)
        self.phase = 0
        self.show()
        self.raise_()
        self.hide_timer.start(2600)

    def _tick(self):
        self.phase = (self.phase + 4) % 360
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx, cy = self.width()/2, self.height()/2
        pulse = 105 + (self.phase % 90) * 0.30
        for radius, alpha, width in [(pulse, 180, 2), (pulse-18, 110, 1), (70, 180, 2)]:
            p.setPen(QPen(QColor(35, 190, 255, alpha), width))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(int(cx-radius), int(cy-radius), int(radius*2), int(radius*2))
        p.setPen(QPen(QColor(110, 225, 255, 220), 2))
        p.drawArc(int(cx-105), int(cy-105), 210, 210, self.phase*16, 95*16)
        p.drawArc(int(cx-105), int(cy-105), 210, 210, (self.phase+180)*16, 70*16)
        p.setPen(QColor(170, 240, 255))
        p.setFont(QFont("Segoe UI", 17, QFont.Bold))
        p.drawText(self.rect(), Qt.AlignCenter, "J.A.R.V.I.S.\nONLINE")

class JarvisWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.setWindowTitle("J.A.R.V.I.S. — Personal Assistant")
        self.resize(900, 650)
        self.setMinimumSize(760, 560)
        self.setStyleSheet("""
            QMainWindow, QWidget { background: #050d18; color: #bceeff; }
            QLabel { color: #8edfff; }
            QTextEdit { background: rgba(3,18,32,220); border: 1px solid #12618a; border-radius: 8px; color: #d7f6ff; padding: 8px; }
            QPushButton { background: rgba(0,115,170,65); border: 1px solid #168bc0; border-radius: 7px; color: #c9f4ff; padding: 9px 16px; }
            QPushButton:hover { background: rgba(0,155,220,100); }
        """)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        top = QHBoxLayout()
        title = QLabel("STARK INDUSTRIES  /  PERSONAL AI")
        title.setFont(QFont("Segoe UI", 10, QFont.Bold))
        self.clock = QLabel()
        self.clock.setAlignment(Qt.AlignRight)
        top.addWidget(title); top.addStretch(); top.addWidget(self.clock)
        layout.addLayout(top)
        center = QHBoxLayout()
        self.orb = Orb()
        center.addWidget(self.orb, 1)
        right = QVBoxLayout()
        self.state = QLabel("SYSTEM ONLINE")
        self.state.setFont(QFont("Segoe UI", 13, QFont.Bold))
        self.state.setAlignment(Qt.AlignCenter)
        right.addWidget(self.state)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("История общения с JARVIS…")
        right.addWidget(self.log, 1)
        center.addLayout(right, 2)
        layout.addLayout(center, 1)
        buttons = QHBoxLayout()
        self.listen_btn = QPushButton("Микрофон: ВКЛ (F9)")
        self.listen_btn.clicked.connect(self.toggle_voice)
        self.text_btn = QPushButton("Текстовый запрос")
        self.text_btn.clicked.connect(self.ask_text)
        self.settings_btn = QPushButton("Открыть config.json")
        self.settings_btn.clicked.connect(self.open_config)
        buttons.addWidget(self.listen_btn); buttons.addWidget(self.text_btn); buttons.addWidget(self.settings_btn)
        layout.addLayout(buttons)
        self.presence = PresenceAnimation(self)
        self.voice = VoiceWorker(self.cfg)
        self.voice.recognized.connect(self.on_speech)
        self.voice.status.connect(self.set_status)
        self.voice.start()
        self.timer = QTimer(self); self.timer.timeout.connect(self.update_clock); self.timer.start(1000)
        self.update_clock()
        self.say("Система запущена. К вашим услугам.")
        self.add_line("JARVIS", "Система готова. Скажите «Джарвис» или нажмите F9.")

    def update_clock(self):
        self.clock.setText(datetime.now().strftime("%d.%m.%Y  |  %H:%M:%S"))

    def set_status(self, s):
        self.state.setText(s.upper())
        self.listen_btn.setText("Микрофон: " + ("ВКЛ" if self.voice.enabled else "ВЫКЛ") + " (F9)")

    def add_line(self, who, msg):
        self.log.append('<span style="color:#39caff"><b>%s</b></span><br>%s<br>' % (who, msg.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")))

    def toggle_voice(self):
        self.voice.toggle()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_F9:
            self.toggle_voice()
        else:
            super().keyPressEvent(event)

    def on_speech(self, text):
        wake = self.cfg.get("wake_word", "джарвис").lower()
        if wake in text:
            command = text.replace(wake, "").strip(" ,.!?")
            if command:
                self.handle_command(command)
            else:
                self.awaiting_command = True
                self.add_line("JARVIS", "Я здесь. Слушаю вас.")
                self.say("Я здесь. Слушаю вас.")
        elif getattr(self, "awaiting_command", False):
            self.awaiting_command = False
            self.handle_command(text)

    def ask_text(self):
        from PyQt5.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(self, "JARVIS", "Что нужно сделать?")
        if ok and text.strip():
            self.handle_command(text.strip())

    def open_config(self):
        if not os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, "w", encoding="utf-8") as f: json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=4)
        os.startfile(CONFIG_PATH)

    def handle_command(self, command):
        self.add_line("ВЫ", command)
        low = command.lower().strip()

        # Presence command: "Джарвис, ты тут?"
        if any(phrase in low for phrase in ("ты тут", "ты здесь", "ты на месте", "ты работаешь")):
            minimize_other_windows()
            self.showNormal()
            self.raise_()
            self.activateWindow()
            self.presence.show_pulse()
            answer = "Всегда к вашим услугам."
        elif low in ("открой браузер", "запусти браузер"):
            webbrowser.open("https://www.google.com")
            answer = "Открываю браузер."
        elif "открой блокнот" in low:
            subprocess.Popen(["notepad.exe"])
            answer = "Открываю блокнот."
        elif "калькулятор" in low:
            subprocess.Popen(["calc.exe"])
            answer = "Запускаю калькулятор."
        elif "время" in low:
            answer = "Сейчас " + datetime.now().strftime("%H:%M")
        elif "выключи компьютер" in low:
            answer = "Подтвердите выключение командой «подтверждаю выключение»."
            self.shutdown_armed = True
        elif "подтверждаю выключение" in low and getattr(self, "shutdown_armed", False):
            answer = "Выключаю компьютер."
            self.say(answer)
            os.system("shutdown /s /t 10")
            return
        else:
            # Offline application launch: "включи Яндекс Браузер", "открой Discord".
            match = re.match(r"^(?:включи|запусти|открой|стартуй)\s+(.+)$", low)
            if match:
                app_name = match.group(1).strip(" .,!?")
                ok, answer = launch_installed_app(app_name)
                if not ok:
                    answer += " Интернет и ИИ для запуска не нужны."
            else:
                answer = self.ask_ai(command)

        self.add_line("JARVIS", answer)
        self.say(answer)

    def ask_ai(self, prompt):
        if not self.cfg.get("ai_enabled", True):
            return "Онлайн-ИИ отключён. Добавьте API-ключ в config.json."
        key = self.cfg.get("api_key", "").strip()
        if not key:
            return "Для подключения онлайн-ИИ добавьте API-ключ в config.json и перезапустите JARVIS."
        payload = {
            "model": self.cfg.get("model", "gpt-4o-mini"),
            "messages": [
                {"role":"system","content":"Ты JARVIS — вежливый, спокойный русскоязычный голосовой помощник. Отвечай кратко и полезно. Не утверждай, что выполнил действия на компьютере, если программа этого не делала."},
                {"role":"user","content":prompt}
            ],
            "temperature":0.6
        }
        req = urllib.request.Request(self.cfg.get("api_url"), data=json.dumps(payload).encode("utf-8"),
             headers={"Content-Type":"application/json","Authorization":"Bearer "+key}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=35) as response:
                data = json.loads(response.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"].strip()
        except urllib.error.HTTPError as e:
            return "Ошибка онлайн-ИИ: HTTP %s. Проверьте ключ и настройки API." % e.code
        except Exception as e:
            return "Не удалось связаться с онлайн-ИИ: " + str(e)

    def say(self, text):
        if not TTS_AVAILABLE:
            return
        def run():
            try:
                engine = pyttsx3.init("sapi5")
                engine.setProperty("rate", 165)
                voices = engine.getProperty("voices")
                for v in voices:
                    if "male" in (v.name or "").lower() or "david" in (v.name or "").lower():
                        engine.setProperty("voice", v.id); break
                engine.say(text)
                engine.runAndWait()
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def closeEvent(self, event):
        self.voice.stop()
        event.accept()

if __name__ == "__main__":
    app = QApplication(sys.argv)
    w = JarvisWindow()
    w.show()
    sys.exit(app.exec_())
