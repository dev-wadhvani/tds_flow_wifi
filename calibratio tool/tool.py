"""
Flow + TDS Calibration Tool
FINAL Corrected Stable Version
"""

import socket
import threading
import csv
from datetime import datetime
import numpy as np

from kivy.app import App
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput
from kivy.uix.scrollview import ScrollView
from kivy.clock import Clock
from kivy.core.window import Window
from kivy_garden.graph import Graph, MeshLinePlot

Window.size = (1300, 850)
UDP_PORT = 3333


class CalibrationApp(BoxLayout):

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.orientation = "horizontal"

        # ================= DATA =================
        self.sample_count = 0

        self.freq_x = []
        self.raw_y = []
        self.filt_y = []

        self.flow_x = []
        self.flow_y = []

        self.capture_active = False
        self.capture_flow = []
        self.capture_raw = []
        self.capture_filt = []
        self.pending_tds = None

        self.session_active = False
        self.session_paused = False
        self.csv_rows = []
        self.filename = None

        self.running = True
        self.last_udp_time = 0
        self.udp_connected = False

        self.build_ui()

        threading.Thread(target=self.read_udp, daemon=True).start()
        Clock.schedule_interval(self.update_graphs, 0.1)
        Clock.schedule_interval(self.check_udp, 0.5)

    # =====================================================
    # UI
    # =====================================================

    def build_ui(self):

        left = BoxLayout(
            orientation="vertical",
            size_hint=(0.65, 1),
            spacing=10,
            padding=10
        )

        # -------- Frequency Graph --------
        self.freq_graph = Graph(
            xlabel="Time",
            ylabel="Frequency (Hz)",
            xmin=0, xmax=100,
            ymin=0, ymax=2000,
            x_grid=True,
            y_grid=True,
            size_hint=(1, 0.5)
        )

        self.raw_plot = MeshLinePlot(color=[1, 0, 0, 1])
        self.filt_plot = MeshLinePlot(color=[0, 1, 0, 1])

        self.freq_graph.add_plot(self.raw_plot)
        self.freq_graph.add_plot(self.filt_plot)

        left.add_widget(self.freq_graph)

        # -------- Flow Graph --------
        self.flow_graph = Graph(
            xlabel="Time",
            ylabel="Flow (L/min)",
            xmin=0, xmax=100,
            ymin=0, ymax=1,
            x_grid=True,
            y_grid=True,
            size_hint=(1, 0.5)
        )

        self.flow_plot = MeshLinePlot(color=[0, 0.6, 1, 1])
        self.flow_graph.add_plot(self.flow_plot)

        left.add_widget(self.flow_graph)

        # ================= RIGHT PANEL =================
        right = BoxLayout(
            orientation="vertical",
            size_hint=(0.35, 1),
            spacing=10,
            padding=10
        )

        self.status = Label(
            text="Waiting for UDP...",
            size_hint=(1, 0.07)
        )
        right.add_widget(self.status)

        self.flow_label = Label(text="Flow: 0.000 L/min", size_hint=(1, 0.07))
        self.raw_label = Label(text="Raw: 0.00 Hz", color=(1, 0, 0, 1), size_hint=(1, 0.07))
        self.filt_label = Label(text="Filtered: 0.00 Hz", color=(0, 1, 0, 1), size_hint=(1, 0.07))

        right.add_widget(self.flow_label)
        right.add_widget(self.raw_label)
        right.add_widget(self.filt_label)

        input_box = BoxLayout(size_hint=(1, 0.08), spacing=5)
        input_box.add_widget(Label(text="User TDS (ppm):", size_hint=(0.5, 1)))

        self.tds_input = TextInput(
            multiline=False,
            input_filter="float",
            size_hint=(0.5, 1)
        )
        input_box.add_widget(self.tds_input)
        right.add_widget(input_box)

        btn_height = 0.075

        self.start_btn = Button(text="Start Calibration", size_hint=(1, btn_height))
        self.start_btn.bind(on_press=self.start_session)
        right.add_widget(self.start_btn)

        self.pause_btn = Button(text="Pause", size_hint=(1, btn_height), disabled=True)
        self.pause_btn.bind(on_press=self.pause_session)
        right.add_widget(self.pause_btn)

        self.add_btn = Button(text="Add TDS (20 Samples)", size_hint=(1, btn_height), disabled=True)
        self.add_btn.bind(on_press=self.add_tds_point)
        right.add_widget(self.add_btn)

        self.stop_btn = Button(text="Stop & Generate CSV", size_hint=(1, btn_height), disabled=True)
        self.stop_btn.bind(on_press=self.stop_session)
        right.add_widget(self.stop_btn)

        scroll = ScrollView(size_hint=(1, 0.35))
        self.log = Label(size_hint_y=None, markup=True)
        self.log.bind(texture_size=self.log.setter("size"))
        scroll.add_widget(self.log)
        right.add_widget(scroll)

        self.add_widget(left)
        self.add_widget(right)

    # =====================================================
    # UDP
    # =====================================================

    def read_udp(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("0.0.0.0", UDP_PORT))

        while self.running:
            try:
                data, _ = sock.recvfrom(1024)
                line = data.decode().strip()
                self.last_udp_time = Clock.get_time()
                Clock.schedule_once(lambda dt, l=line: self.process_line(l))
            except:
                pass

    def check_udp(self, dt):
        now = Clock.get_time()

        if self.last_udp_time == 0:
            self.status.text = "Waiting for UDP..."
            self.udp_connected = False

        elif now - self.last_udp_time < 6:
            if not self.udp_connected:
                self.status.text = "UDP Connected"
                self.udp_connected = True

        else:
            if self.udp_connected:
                self.status.text = "UDP Disconnected"
                self.udp_connected = False

    # =====================================================
    # DATA
    # =====================================================

    def process_line(self, line):
        try:
            flow, raw, filt = map(float, line.split(",")[:3])
        except:
            return

        self.sample_count += 1

        self.flow_label.text = f"Flow: {flow:.3f} L/min"
        self.raw_label.text = f"Raw: {raw:.2f} Hz"
        self.filt_label.text = f"Filtered: {filt:.2f} Hz"

        self.freq_x.append(self.sample_count)
        self.raw_y.append(raw)
        self.filt_y.append(filt)

        self.flow_x.append(self.sample_count)
        self.flow_y.append(flow)

        # Keep last 150 samples
        if len(self.freq_x) > 150:
            self.freq_x.pop(0)
            self.raw_y.pop(0)
            self.filt_y.pop(0)

        if len(self.flow_x) > 150:
            self.flow_x.pop(0)
            self.flow_y.pop(0)

        if self.capture_active:
            self.capture_flow.append(flow)
            self.capture_raw.append(raw)
            self.capture_filt.append(filt)

            if len(self.capture_raw) >= 20:
                self.finish_capture()

    # =====================================================
    # GRAPH UPDATE
    # =====================================================

    def update_graphs(self, dt):

        self.raw_plot.points = list(zip(self.freq_x, self.raw_y))
        self.filt_plot.points = list(zip(self.freq_x, self.filt_y))
        self.flow_plot.points = list(zip(self.flow_x, self.flow_y))

        # ----- Frequency Auto Scaling -----
        if len(self.raw_y) > 5:
            values = self.raw_y + self.filt_y
            min_v = min(values)
            max_v = max(values)
            margin = (max_v - min_v) * 0.1 or 100

            self.freq_graph.ymin = max(0, min_v - margin)
            self.freq_graph.ymax = max_v + margin

        if len(self.freq_x) > 1:
            self.freq_graph.xmin = self.freq_x[0]
            self.freq_graph.xmax = self.freq_x[-1]

        # ----- Flow Graph Shift Only -----
        if len(self.flow_x) > 1:
            self.flow_graph.xmin = self.flow_x[0]
            self.flow_graph.xmax = self.flow_x[-1]

    # =====================================================
    # SESSION LOGIC
    # =====================================================

    def start_session(self, *_):
        self.filename = datetime.now().strftime("calibration_%Y%m%d_%H%M%S.csv")
        self.csv_rows = []
        self.session_active = True
        self.pause_btn.disabled = False
        self.add_btn.disabled = False
        self.stop_btn.disabled = False
        self.start_btn.disabled = True
        self.add_log("[color=00ffff]Session Started[/color]")

    def pause_session(self, *_):
        if self.capture_active:
            return
        self.session_paused = not self.session_paused
        self.pause_btn.text = "Resume" if self.session_paused else "Pause"

    def add_tds_point(self, *_):
        if not self.session_active or self.session_paused:
            return

        try:
            self.pending_tds = float(self.tds_input.text)
        except:
            self.add_log("[color=ff0000]Invalid TDS[/color]")
            return

        self.capture_flow = []
        self.capture_raw = []
        self.capture_filt = []
        self.capture_active = True

        self.pause_btn.disabled = True
        self.stop_btn.disabled = True
        self.add_btn.disabled = True

        self.add_log("[color=ffaa00]Capturing 20 samples...[/color]")

    def finish_capture(self):

        avg_flow = np.mean(self.capture_flow)
        avg_raw = np.mean(self.capture_raw)
        avg_filt = np.mean(self.capture_filt)

        self.csv_rows.append([avg_flow, avg_raw, avg_filt, self.pending_tds])

        self.capture_active = False
        self.pause_btn.disabled = False
        self.stop_btn.disabled = False
        self.add_btn.disabled = False
        self.tds_input.text = ""

        self.add_log("[color=00ff00]Point Saved[/color]")

    def stop_session(self, *_):

        if not self.csv_rows:
            self.add_log("[color=ff0000]No data[/color]")
            return

        with open(self.filename, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["Flow Rate", "Raw Frequency", "Filtered Frequency", "User TDS"])
            writer.writerows(self.csv_rows)

        self.add_log(f"[color=00ff00]CSV Saved: {self.filename}[/color]")

        self.session_active = False
        self.start_btn.disabled = False
        self.pause_btn.disabled = True
        self.add_btn.disabled = True
        self.stop_btn.disabled = True

    def add_log(self, msg):
        lines = self.log.text.split("\n")
        lines.append(msg)
        self.log.text = "\n".join(lines[-80:])


class CalibrationToolApp(App):
    def build(self):
        return CalibrationApp()


if __name__ == "__main__":
    CalibrationToolApp().run()
