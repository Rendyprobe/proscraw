import re
import hashlib
import string
from typing import Optional, Tuple, Callable
from urllib.parse import parse_qs, urljoin, urlparse
from threading import Event
from pathlib import Path

from playwright.sync_api import (
    TimeoutError as PlaywrightTimeoutError,
    Browser,
    BrowserContext,
    Page,
    sync_playwright,
)

from .config import (
    DEFAULT_MAX_VIDEOS,
    DEFAULT_START_URL,
    DOWNLOAD_DIR,
    RECOMMENDATION_SELECTORS,
    STATE_FILE,
)
from .state import DownloadState
from .remote import resolve_ws_endpoint


def extract_video_id(url: str) -> Optional[str]:
    parsed = urlparse(url)
    netloc = parsed.netloc or ""
    if "youtube" in netloc or "youtu.be" in netloc:
        if parsed.path.startswith("/shorts/"):
            return parsed.path.split("/shorts/")[1].split("/")[0] or None

        if "youtu.be" in netloc:
            slug = parsed.path.lstrip("/").split("/")[0]
            return slug or None

        query = parse_qs(parsed.query)
        if "v" in query:
            return query["v"][0]

        match = re.search(r"([a-zA-Z0-9_-]{11})", url)
        return match.group(1) if match else None

    if "pornhub" in netloc:
        query = parse_qs(parsed.query)
        if "viewkey" in query:
            return f"ph-{query['viewkey'][0]}"

    return None


def normalize_link(href: str, base_url: str = "https://www.youtube.com") -> str:
    if href.startswith("http://") or href.startswith("https://"):
        return href
    return urljoin(base_url, href)


def find_next_recommendation(page: Page, already_seen: set) -> Tuple[Optional[str], Optional[str]]:
    """
    Cari rekomendasi (ambil kandidat pertama yang belum pernah dikunjungi).
    Urutan DOM dipertahankan supaya "paling atas/kiri" yang dipilih.
    """
    selectors = RECOMMENDATION_SELECTORS + [
        # fallback ekstra
        ".recommendedVideos a[href*='viewkey']",
        "li.videoBox a[href*='viewkey']",
    ]

    def collect_hrefs() -> list[str]:
        hrefs: list[str] = []
        for sel in selectors:
            for el in page.query_selector_all(sel):
                href = el.get_attribute("href")
                if href and href not in hrefs:
                    hrefs.append(href)
        try:
            extra = page.evaluate(
                """
() => {
  const selectors = %s;
  const hrefs = [];
  selectors.forEach(sel => {
    document.querySelectorAll(sel).forEach(el => {
      const h = el.getAttribute('href');
      if (h && !hrefs.includes(h)) hrefs.push(h);
    });
  });
  return hrefs;
}
"""
                % repr(selectors)
            )
            for h in extra or []:
                if h not in hrefs:
                    hrefs.append(h)
        except Exception:
            pass
        return hrefs

    for attempt in range(3):
        try:
            page.locator("#secondary").scroll_into_view_if_needed(timeout=2000)
        except Exception:
            try:
                page.evaluate("window.scrollTo(0, document.body.scrollHeight * 0.6);")
            except Exception:
                pass
        page.wait_for_timeout(800)

        hrefs = collect_hrefs()
        for href in hrefs:
            url = normalize_link(href, page.url)
            vid = extract_video_id(url)
            if vid and vid not in already_seen:
                return url, vid
        # jika belum dapat, coba scroll lagi
    return None, None


DOWNLOAD_BUTTON_SELECTORS = [
    "button[aria-label*='Download']",
    "button[aria-label*='download']",
    "button[aria-label*='Unduh']",
    "button[aria-label*='unduh']",
    "button:has-text('Download')",
    "button:has-text('Unduh')",
    "ytd-download-button-renderer button",
    "tp-yt-paper-button:has-text('Download')",
    "tp-yt-paper-button:has-text('Unduh')",
]

LINK_DOWNLOAD_SELECTORS = [
    "a[download]",
    "button[download]",
    "a[href$='.mp4']",
    "a[href$='.m4v']",
    "a[href$='.webm']",
    "a[href*='download']",
    "a:has-text('Download')",
    "a:has-text('Unduh')",
    "button:has-text('Download')",
    "button:has-text('Unduh')",
]

AGE_CONFIRM_SELECTORS = [
    "button:has-text('Yes')",
    "button:has-text('I am over 18')",
    "button:has-text('I understand and wish to proceed')",
    "button:has-text('Saya')",
    "button:has-text('Sudah cukup umur')",
    "button:has-text('I am 18 or older')",
    "button:has-text('I am 18 or older - Enter')",
    "tp-yt-paper-button:has-text('Yes')",
    "tp-yt-paper-button:has-text('Sudah cukup umur')",
]

PLAY_BUTTON_SELECTORS = [
    "button.ytp-large-play-button",
    "button[aria-label*='Play']",
    "button[aria-label*='play']",
    ".vjs-big-play-button",
    ".jw-icon-playback",
    "div.icon-play",
    "button:has-text('Play')",
]


def trigger_download(page: Page) -> Optional[Path]:
    """
    Coba beberapa strategi:
    1) Klik tombol download (YouTube/Aloha jika ada).
    2) Klik link/anchor yang punya atribut download atau ekstensi video umum.
    3) Fallback: injeksi anchor ke src video (<video>) dan klik.
    """

    def sanitize_name(name: str) -> str:
        table = str.maketrans("", "", ''.join(c for c in map(chr, range(32)) if c not in "\t\n\r"))
        safe = name.translate(table)
        allowed = "-_.() %s%s" % (string.ascii_letters, string.digits)
        return "".join(ch if ch in allowed else "_" for ch in safe) or "video"

    def current_title() -> str:
        try:
            return sanitize_name(page.title())
        except Exception:
            return "video"

    def show_controls() -> None:
        try:
            vid = page.query_selector("video")
            if vid:
                box = vid.bounding_box()
                if box:
                    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        except Exception:
            pass

    def strategy_click_buttons() -> bool:
        show_controls()
        for selector in DOWNLOAD_BUTTON_SELECTORS:
            el = page.query_selector(selector)
            if el:
                try:
                    el.click()
                    return True
                except Exception:
                    continue
        return False

    def strategy_click_links() -> bool:
        show_controls()
        for selector in LINK_DOWNLOAD_SELECTORS:
            el = page.query_selector(selector)
            if el:
                try:
                    el.click()
                    return True
                except Exception:
                    continue
        return False

    def strategy_click_attr_match() -> bool:
        try:
            return bool(
                page.evaluate(
                    """
() => {
  const keywords = ['download', 'unduh'];
  const nodes = Array.from(document.querySelectorAll('*'));
  for (const n of nodes) {
    const attrs = [n.getAttribute('aria-label'), n.getAttribute('title'), n.getAttribute('data-tooltip'), n.getAttribute('data-tip')].filter(Boolean).map(x => x.toLowerCase());
    const text = (n.innerText || '').toLowerCase();
    const cls = (n.className || '').toString().toLowerCase();
    if ([...attrs, text, cls].some(t => keywords.some(k => t.includes(k)))) {
      n.click();
      return true;
    }
  }
  return false;
}
"""
                )
            )
        except Exception:
            return False

    def strategy_click_video_src() -> bool:
        try:
            return bool(
                page.evaluate(
                    """
() => {
  const v = document.querySelector('video');
  if (!v) return false;
  const src = v.currentSrc || v.src;
  if (!src) return false;
  const a = document.createElement('a');
  a.href = src;
  a.download = document.title || 'video';
  document.body.appendChild(a);
  a.click();
  a.remove();
  return true;
}
"""
                )
            )
        except Exception:
            return False

    strategies: list[Callable[[], bool]] = [
        strategy_click_buttons,
        strategy_click_links,
        strategy_click_attr_match,
        strategy_click_video_src,
    ]

    for strategy in strategies:
        try:
            with page.expect_download(timeout=45000) as download_info:
                clicked = strategy()
            if not clicked:
                continue
            download = download_info.value
            title_name = current_title()
            suggested = download.suggested_filename
            # Ganti nama file sesuai judul jika memungkinkan
            ext = Path(suggested).suffix or ".mp4"
            target_path = DOWNLOAD_DIR / f"{title_name}{ext}"
            download.save_as(target_path)
            return target_path
        except PlaywrightTimeoutError:
            continue
        except Exception as err:
            print(f"[download] strategi gagal: {err}")
            continue

    print("[download] tidak menemukan cara memicu unduhan")
    return None


def handle_age_gate(page: Page) -> None:
    """Jika muncul layar verifikasi umur, klik konfirmasi kiri/Yes."""
    labels = [
        "I am 18 or older - Enter",
        "I am 18 or older",
        "I am over 18",
        "Sudah cukup umur",
        "I understand and wish to proceed",
        "Yes",
    ]

    def try_in_frame(frame: Page) -> bool:
        # 1) selector pass
        for selector in AGE_CONFIRM_SELECTORS:
            try:
                btn = frame.query_selector(selector)
                if btn:
                    btn.click(force=True)
                    frame.wait_for_timeout(600)
                    print(f"[age] klik verifikasi umur (selector: {selector})")
                    return True
            except Exception:
                continue

        # 2) text locator
        for text in labels:
            try:
                btn = frame.get_by_text(text, exact=False)
                btn.click(timeout=800)
                frame.wait_for_timeout(600)
                print(f"[age] klik verifikasi umur (text: {text})")
                return True
            except Exception:
                continue

        # 3) JS scan
        try:
            clicked = frame.evaluate(
                """
() => {
  const labels = ['I am 18 or older - Enter', 'I am 18 or older', 'I am over 18', 'Sudah cukup umur', 'I understand and wish to proceed', 'Yes'];
  const nodes = Array.from(document.querySelectorAll('button, a, tp-yt-paper-button, yt-button-shape, div, span'));
  for (const node of nodes) {
    const text = (node.innerText || '').replace(/\\s+/g, ' ').trim();
    if (!text) continue;
    if (labels.some(lbl => text.includes(lbl))) {
      node.click();
      return true;
    }
  }
  return false;
}
"""
            )
            if clicked:
                frame.wait_for_timeout(600)
                print("[age] klik verifikasi umur (eval)")
                return True
        except Exception:
            pass
        return False

    # Coba di main frame dan seluruh iframe
    for _ in range(3):
        try:
            if try_in_frame(page):
                return
            for frame in page.frames:
                if frame is page:
                    continue
                if try_in_frame(frame):
                    return
        except Exception:
            continue


def ensure_video_playing(page: Page) -> None:
    """Pastikan video mulai play agar tombol/fitur download muncul di Aloha."""
    # 1) Klik tombol play yang terlihat
    for selector in PLAY_BUTTON_SELECTORS:
        try:
            btn = page.query_selector(selector)
            if btn:
                btn.click(force=True)
                page.wait_for_timeout(600)
                print(f"[play] klik tombol play ({selector})")
                return
        except Exception:
            continue

    # 2) Klik area tengah elemen video (kadang overlay segitiga)
    try:
        vid = page.wait_for_selector("video", timeout=3000)
        box = vid.bounding_box()
        if box:
            cx = box["x"] + box["width"] / 2
            cy = box["y"] + box["height"] / 2
            page.mouse.move(cx, cy)
            page.mouse.click(cx, cy)
            page.wait_for_timeout(600)
            print("[play] klik tengah elemen video")
            return
    except Exception:
        pass

    # 3) Shortcut keyboard (YouTube: k/space)
    try:
        page.keyboard.press("k")
        page.wait_for_timeout(400)
        print("[play] tekan keyboard k")
        return
    except Exception:
        pass

    # 4) Fallback pakai JS play()
    try:
        played = page.evaluate(
            """
() => {
  const v = document.querySelector('video');
  if (!v) return false;
  v.muted = true;
  const p = v.play && v.play();
  return true;
}
"""
        )
        if played:
            page.wait_for_timeout(500)
            print("[play] pakai video.play()")
            return
    except Exception:
        pass


class Proscraw:
    """Menjelajah YouTube dan mengunduh video yang diputar."""

    def __init__(
        self,
        start_url: str = DEFAULT_START_URL,
        max_videos: int = DEFAULT_MAX_VIDEOS,
        headless: bool = False,
        remote_ws_url: Optional[str] = None,
        stop_event: Optional[Event] = None,
    ):
        self.start_url = start_url
        self.max_videos = max_videos
        self.headless = headless
        self.remote_ws_url = remote_ws_url
        self.stop_event = stop_event
        self.state = DownloadState(STATE_FILE)
        DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

    def run(self) -> None:
        with sync_playwright() as playwright:
            browser, context = self._launch_browser(playwright)
            page = context.new_page()
            page.set_default_timeout(15000)
            self._crawl(page)

    def _launch_browser(self, playwright) -> Tuple[Browser, BrowserContext]:
        if not self.remote_ws_url:
            raise RuntimeError("Harus memakai Aloha via remote debugging (isi --remote-ws-url).")
        resolved = resolve_ws_endpoint(self.remote_ws_url) or self.remote_ws_url
        if "localhost" in resolved:
            resolved = resolved.replace("localhost", "127.0.0.1")
        print(f"[browser] hubungkan ke remote DevTools: {resolved}")
        browser = playwright.chromium.connect_over_cdp(resolved)
        context = browser.contexts[0] if browser.contexts else browser.new_context(accept_downloads=True)
        return browser, context

    def _crawl(self, page: Page) -> None:
        current_url = self.start_url
        processed = 0
        navigation_guard = 0
        seen_ids = set(self.state.ids)

        while processed < self.max_videos and navigation_guard < self.max_videos * 3:
            if self.stop_event and self.stop_event.is_set():
                print("[stop] diminta berhenti, keluar loop")
                break
            navigation_guard += 1
            print(f"[nav] buka: {current_url}")
            try:
                page.goto(current_url, wait_until="networkidle")
            except PlaywrightTimeoutError:
                print("[nav] timeout membuka halaman, lanjut ke rekomendasi berikutnya")
            page.wait_for_timeout(2000)
            handle_age_gate(page)
            try:
                page.wait_for_selector("video", timeout=5000)
            except Exception:
                pass
            ensure_video_playing(page)
            ensure_video_playing(page)

            video_id = extract_video_id(page.url)
            if not video_id:
                # fallback untuk situs non-YouTube: gunakan hash URL agar tetap bisa lanjut
                video_id = "url-" + hashlib.md5(page.url.encode("utf-8")).hexdigest()[:12]
            if video_id in seen_ids:
                print(f"[info] sudah pernah: {video_id}")
            else:
                if self.stop_event and self.stop_event.is_set():
                    print("[stop] diminta berhenti, keluar sebelum unduh")
                    break
                file_path = trigger_download(page)
                if file_path:
                    print(f"[download] selesai -> {file_path}")
                    self.state.add(video_id)
                    self.state.save()
                    processed += 1
                else:
                    print("[download] gagal, lanjut ke rekomendasi lain")
                seen_ids.add(video_id)

            next_url, next_id = find_next_recommendation(page, seen_ids)
            if not next_url or not next_id:
                print("[done] tidak ada rekomendasi baru yang ditemukan")
                break

            current_url = next_url
