import argparse

from proscraw.config import DEFAULT_MAX_VIDEOS, DEFAULT_START_URL
from proscraw.crawler import Proscraw


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bot unduh video YouTube + pindah rekomendasi otomatis.")
    parser.add_argument(
        "--start-url",
        default=DEFAULT_START_URL,
        help="URL awal (watch/shorts). Default: YouTube homepage.",
    )
    parser.add_argument(
        "--max",
        type=int,
        dest="max_videos",
        default=DEFAULT_MAX_VIDEOS,
        help="Jumlah video yang akan diunduh.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Jalankan browser tanpa UI.",
    )
    parser.add_argument(
        "--remote-ws-url",
        default=None,
        help="WebSocket DevTools untuk menempel ke browser lain (mis. Aloha jika mendukung).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not args.remote_ws_url:
        raise SystemExit("Harus isi --remote-ws-url Aloha (DevTools), contoh: http://localhost:9222")
    crawler = Proscraw(
        start_url=args.start_url,
        max_videos=args.max_videos,
        headless=args.headless,
        remote_ws_url=args.remote_ws_url,
    )
    crawler.run()


if __name__ == "__main__":
    main()
