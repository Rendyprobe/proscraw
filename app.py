from threading import Thread, Event
import os

from flask import Flask, jsonify, render_template_string, request

from proscraw.config import DEFAULT_START_URL
from proscraw.sniffer import SniffRunner

# Pastikan ffmpeg di PATH (lokal, tanpa set global)
FFMPEG_BIN = r"C:\Tools\ffmpeg-8.0.1-essentials_build\bin"
if os.path.isdir(FFMPEG_BIN):
    os.environ["PATH"] = FFMPEG_BIN + os.pathsep + os.environ.get("PATH", "")

app = Flask(__name__)

runner_state = {"running": False, "stop_event": None, "thread": None}

HTML = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Proscraw Control</title>
  <style>
    body { font-family: Arial, sans-serif; margin: 24px; max-width: 720px; }
    label { display: block; margin-top: 12px; }
    input[type=text], input[type=number] { width: 100%; padding: 8px; }
    button { margin-top: 16px; padding: 10px 16px; }
    .status { margin-top: 12px; font-weight: bold; }
    .mode-box { margin-top: 12px; padding: 10px; border: 1px solid #ccc; border-radius: 6px; }
    .hidden { display: none; }
  </style>
</head>
<body>
  <h2>Proscraw</h2>
  <div>Mode Sniffing saja. Bisa menempel ke Aloha via DevTools (isi Remote WS) atau pakai Chromium lokal jika dikosongkan.</div>

  <label>Start URL
    <input id="start_url" type="text" value="{{ start_default }}">
  </label>
  <div class="mode-box">
    <label>Remote WS/HTTP DevTools (isi jika ingin menempel ke Aloha; kosongkan untuk Chromium lokal)
      <input id="remote_ws_url" type="text" placeholder="http://127.0.0.1:9222 atau ws://127.0.0.1:9222/devtools/browser/<id>">
    </label>
    <label>
      <input id="headless_sniff" type="checkbox"> Headless (untuk Chromium lokal; diabaikan jika menempel ke Aloha)
    </label>
  </div>

  <button onclick="start()">Start</button>
  <button onclick="stop()" style="margin-left: 8px;">Stop</button>
  <div class="status" id="status"></div>

  <script>
    async function start() {
      const payload = {
        start_url: document.getElementById('start_url').value,
        headless_sniff: document.getElementById('headless_sniff').checked,
        remote_ws_url: document.getElementById('remote_ws_url').value || null
      };
      document.getElementById('status').innerText = 'Starting...';
      const res = await fetch('/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      if (res.status === 409) {
        document.getElementById('status').innerText = 'Masih berjalan, tunggu selesai.';
        return;
      }
      const data = await res.json();
      document.getElementById('status').innerText = data.message || data.status;
    }
    async function stop() {
      document.getElementById('status').innerText = 'Stopping...';
      const res = await fetch('/stop', { method: 'POST' });
      const data = await res.json();
      document.getElementById('status').innerText = data.message || data.status;
    }
  </script>
</body>
</html>
"""


def _run_sniff(start_url: str, headless: bool, remote_ws_url: str, stop_event: Event):
    try:
        runner = SniffRunner(
            start_url=start_url,
            headless=headless,
            remote_ws_url=remote_ws_url,
            stop_event=stop_event,
        )
        runner.run()
    finally:
        runner_state["running"] = False
        runner_state["stop_event"] = None
        runner_state["thread"] = None


@app.route("/", methods=["GET"])
def index():
    return render_template_string(
        HTML,
        start_default=DEFAULT_START_URL,
    )


@app.route("/start", methods=["POST"])
def start():
    if runner_state["running"]:
        return jsonify({"status": "busy", "message": "Crawler masih berjalan"}), 409

    data = request.get_json(silent=True) or {}
    start_url = data.get("start_url") or DEFAULT_START_URL
    headless_sniff = bool(data.get("headless_sniff") or False)
    remote_ws_url = data.get("remote_ws_url") or None

    stop_event = Event()
    runner_state["running"] = True
    runner_state["stop_event"] = stop_event
    thread = Thread(
        target=_run_sniff,
        args=(start_url, headless_sniff, remote_ws_url, stop_event),
        daemon=True,
    )
    thread.start()
    runner_state["thread"] = thread
    return jsonify({"status": "started", "message": "Sniffing dimulai"})


@app.route("/status", methods=["GET"])
def status():
    return jsonify({"running": runner_state["running"]})


@app.route("/stop", methods=["POST"])
def stop():
    if runner_state["running"] and runner_state.get("stop_event"):
        runner_state["stop_event"].set()
        return jsonify({"status": "stopping", "message": "Meminta crawler berhenti"})
    return jsonify({"status": "idle", "message": "Tidak ada crawler yang berjalan"})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
