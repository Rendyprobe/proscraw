# Proscraw
Fokus: unduh video otomatis. Mode utama: Sniffing (bisa pakai Chromium lokal atau menempel ke Aloha via DevTools).

## Prasyarat
- Python 3.9+
- `pip install -r requirements.txt`
- `python -m playwright install chromium`
- Untuk m3u8: butuh `ffmpeg` tersedia di PATH (digunakan untuk mengunduh playlist m3u8).

## Cara pakai
```bash
cd R:\Proscraw
.venv\Scripts\activate
python app.py
# buka http://localhost:5000
```
Isikan URL video, opsi headless (untuk Chromium lokal), dan opsional Remote WS DevTools jika ingin menempel ke Aloha (contoh `http://127.0.0.1:9222` atau `ws://.../devtools/browser/<id>`). Klik Start.

Alur Sniffing:
1) Bypass age-gate (jika ada) dan paksa video play.
2) Cari `video.currentSrc` berdurasi >=60s; unduh progresif jika ada (requests).
3) Jika ada response m3u8, unduh dengan ffmpeg (segmen otomatis digabung); response mp4/video besar juga diunduh. Segmen `.ts` individu diabaikan agar tidak terpisah-pisah.

## Catatan
- File disimpan di `hasil/<judul>.ext`.
- Situs yang hanya punya HLS/DASH (m3u8) mungkin tidak memberi URL mp4 progresif; unduhan bisa gagal jika tidak ada sumber langsung.
