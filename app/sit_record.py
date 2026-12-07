"""Rekam otomatis untuk system identification (mode hardware).

Setpoint diubah sesuai jadwal, dihitung dari awal rekaman, lalu rekaman
dihentikan sendiri. Format jadwal: "detik:setpoint, ..., detik:stop".
"""

from PySide6 import QtCore, QtWidgets

DEFAULT_SCHEDULE = ("0:0, 8:5, 16:-5, 25:3, 33:-3, 42:6, 50:0, 58:-6, "
                    "67:4, 75:-4, 84:2, 92:0, 100:stop")
PID_READY_S = 3.0       # jeda minimum sejak TURN ON (melewati soft-start)


def parse_schedule(text, limit):
    """Kembalikan (daftar (detik, setpoint), detik_stop). ValueError jika salah."""
    steps, end = [], None
    for item in filter(None, (p.strip() for p in text.split(","))):
        if end is not None:
            raise ValueError("'stop' harus di urutan terakhir.")
        waktu, sep, nilai = item.partition(":")
        try:
            t = float(waktu)
            sp = None if nilai.strip().lower() == "stop" else float(nilai)
        except ValueError:
            raise ValueError(f"Bagian '{item}' tidak terbaca. Contoh: 8:5") from None
        if not sep or not 0 <= t <= 600:
            raise ValueError(f"Bagian '{item}' salah (detik 0 sampai 600).")
        last = steps[-1][0] if steps else None
        if last is not None and t <= last:
            raise ValueError("Detik harus naik.")
        if sp is None:
            end = t
            continue
        # bacaRigCSV.m membulatkan setpoint, jadi harus bilangan bulat
        if sp != int(sp) or abs(sp) > limit:
            raise ValueError(f"Setpoint harus bulat, maksimum ±{limit:.0f}°.")
        steps.append((t, sp))
    if not steps or steps[0][0] != 0:
        raise ValueError("Jadwal harus mulai dari detik 0.")
    if end is None or end <= steps[-1][0]:
        raise ValueError("Akhiri jadwal dengan 'detik:stop'.")
    return steps, end


class SitRecorder(QtCore.QObject):
    def __init__(self, win, sp_limit):
        super().__init__(win)
        self.win = win
        self.sp_limit = sp_limit
        self.active = False
        self._steps, self._end, self._next, self._path = [], 0.0, 0, None

        self.edit = QtWidgets.QLineEdit(DEFAULT_SCHEDULE)
        self.edit.setToolTip("Jadwal setpoint: detik:derajat, diakhiri detik:stop")
        self.button = QtWidgets.QPushButton("Rekam otomatis")
        self.button.clicked.connect(self._toggle)
        self.status = QtWidgets.QLabel("Jadwal otomatis belum dijalankan")
        self.status.setObjectName("EventLabel")
        self.status.setWordWrap(True)

        self.timer = QtCore.QTimer(self)
        self.timer.setTimerType(QtCore.Qt.PreciseTimer)
        self.timer.timeout.connect(self._tick)

    def _toggle(self):
        if self.active:
            self.cancel("Dibatalkan pengguna")
        else:
            self.start()

    def start(self):
        win, hw = self.win, self.win.hw
        try:
            self._steps, self._end = parse_schedule(self.edit.text(), self.sp_limit)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if not (win.pid_run and hw.pid_active and hw.receiving
                and win.pid_on_seconds() >= PID_READY_S):
            self.status.setText("TURN ON dulu, tunggu batang tenang, lalu coba lagi.")
            return
        if hw.recording:
            self.status.setText("Hentikan rekaman yang sedang berjalan dulu.")
            return
        # setpoint awal dikirim sebelum rekaman, supaya data mulai dari nilai itu
        self._apply(self._steps[0][1])
        self._next = 1
        try:
            self._path = hw.start_recording(win.ed_label.text() or "SIT")
        except OSError as exc:
            self.status.setText(f"Gagal mulai merekam: {exc}")
            return
        self.active = True
        self._lock(True)
        self.button.setText("Batalkan")
        self.timer.start(10)

    def _tick(self):
        hw = self.win.hw
        if not (hw.recording and hw.rec_path == self._path):
            self.cancel("Rekaman berhenti sebelum jadwal selesai")
            return
        if not (hw.receiving and hw.pid_active):
            self.cancel("PID mati atau data putus")
            return
        t = hw.rec_duration
        if t >= self._end:
            self._finish("Selesai")
            return
        if self._next < len(self._steps) and t >= self._steps[self._next][0]:
            self._apply(self._steps[self._next][1])
            self._next += 1
        self.status.setText(f"Otomatis: {t:4.1f} / {self._end:.0f} s  ·  "
                            f"setpoint {self._steps[self._next - 1][1]:+.0f}°")

    def _apply(self, sp):
        win = self.win
        win.sp.set_value_silent(sp)       # tanpa sinyal "diubah manual"
        win.on_sp(sp)
        win.hw.send_pid(True)             # langsung kirim, tidak menunggu heartbeat

    def cancel(self, reason):
        if not self.active:
            return
        if self.win.pid_run:
            self._apply(0.0)
        self._finish(f"{reason}. Ulangi rekaman ini")

    def _finish(self, message):
        self.timer.stop()
        self.active = False
        hw = self.win.hw
        if hw.recording and hw.rec_path == self._path:
            self.win._toggle_record()     # stop + tampilkan nama file
        self._lock(False)
        self.button.setText("Rekam otomatis")
        self.status.setText(f"{message}.")

    def _lock(self, locked):
        """Cegah setpoint/gain/trim berubah selama jadwal berjalan."""
        win = self.win
        for w in (self.edit, win.trim, win.btn_trim_from_i, win.btn_pid_lock):
            w.setEnabled(not locked)
        win.sp.setEnabled(not locked and win.pid_run)
        if locked:
            for w in (win.kp, win.ti, win.td, win.cb_preset):
                w.setEnabled(False)
        else:
            for w in (win.kp, win.ti, win.td, win.cb_preset):
                w.setEnabled(True)
            win._apply_pid_lock()         # kembalikan ke status gembok
