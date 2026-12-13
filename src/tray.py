"""Small status icon (Windows notification area / macOS menu bar) while the tunnel runs."""
import sys
import threading

try:
    import pystray
    from PIL import Image, ImageDraw
except Exception:  # pragma: no cover - headless fallback keeps the tunnel working
    pystray = None

def on_main(action):
    """AppKit is not thread-safe: on macOS hand UI changes to the main run loop."""
    if sys.platform == 'darwin':
        from PyObjCTools import AppHelper
        AppHelper.callAfter(action)
    else:
        action()


COLORS = {'starting': (239, 68, 68), 'running': (34, 197, 94), 'error': (239, 68, 68), 'stopped': (239, 68, 68)}
BLURPLE = (88, 101, 242)


def make_logo(size=1024):
    """D-Tunnel logo: Discord-blue tile, tunnel arches, and at the end of the tunnel an
    original chat-bubble face (our own drawing, not Discord's mascot)."""
    s = 4  # supersample for smooth edges
    n = size * s
    k = n / 160
    image = Image.new('RGBA', (n, n), (0, 0, 0, 0))
    grad = Image.new('RGBA', (n, n))
    top, bottom = (114, 126, 255), (64, 78, 214)
    gd = ImageDraw.Draw(grad)
    for y in range(n):
        t = y / (n - 1)
        gd.line([(0, y), (n, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,))
    mask = Image.new('L', (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle((6 * k, 6 * k, 154 * k, 154 * k), 36 * k, fill=255)
    image.paste(grad, (0, 0), mask)

    def arch(r, width, alpha):
        layer = Image.new('RGBA', (n, n), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        cx, base, top_y, w = 80 * k, 128 * k, 82 * k, width * k
        white = (255, 255, 255, 255)
        # PIL strokes arcs inward from the box edge: grow the box by half a stroke to centre it on r.
        d.arc((cx - r * k - w / 2, top_y - r * k - w / 2, cx + r * k + w / 2, top_y + r * k + w / 2),
              180, 360, fill=white, width=int(w))
        for x in (cx - r * k, cx + r * k):
            d.rectangle((x - w / 2, top_y, x + w / 2, base), fill=white)
            d.ellipse((x - w / 2, base - w / 2, x + w / 2, base + w / 2), fill=white)
        layer.putalpha(layer.getchannel('A').point(lambda v: v * alpha // 255))
        image.alpha_composite(layer)
    arch(56, 10, 90)
    arch(41, 10, 170)
    draw = ImageDraw.Draw(image)
    # Chat-bubble face waiting at the end of the tunnel.
    draw.rounded_rectangle((55 * k, 70 * k, 105 * k, 108 * k), 15 * k, fill=(255, 255, 255, 255))
    draw.polygon([(66 * k, 104 * k), (63 * k, 120 * k), (80 * k, 106 * k)], fill=(255, 255, 255, 255))
    for ex in (70, 90):
        draw.ellipse(((ex - 5.5) * k, 82 * k, (ex + 5.5) * k, 95 * k), fill=BLURPLE + (255,))
    return image.resize((size, size), Image.LANCZOS)


def make_image(state):
    """Tray icon: the logo with a status dot — green: tunnel connected, red: not connected."""
    image = make_logo(256)
    draw = ImageDraw.Draw(image)
    draw.ellipse((158, 158, 252, 252), fill=COLORS.get(state, COLORS['starting']), outline=(255, 255, 255), width=12)
    return image.resize((64, 64), Image.LANCZOS)


class Tray:
    def __init__(self, version, actions, autostart_state, is_running):
        self.text = 'Bağlanıyor…'
        self.state = 'starting'
        self.icon = None
        if pystray is None:
            return
        try:
            self._build(version, actions, autostart_state, is_running)
        except Exception:
            self.icon = None

    def _build(self, version, a, autostart_state, is_running):
        item, menu = pystray.MenuItem, pystray.Menu
        on = lambda _: is_running()
        available = lambda: (a.get('update_available') or (lambda: None))()
        off = lambda _: not is_running()
        report_on = lambda: bool(a.get('report_on') and a['report_on']())
        self.icon = pystray.Icon('DTunnel', make_image('starting'), 'D-Tunnel', menu(
            item('D-Tunnel ' + version, None, enabled=False),
            item(lambda _: 'Durum: ' + self.text, None, enabled=False),
            item(lambda _: 'Yeni sürüm hazır: ' + str(available()) + ' (kurmak için tıklayın)',
                 lambda: self._safe(a['update_install']), visible=lambda _: bool(available())),
            menu.SEPARATOR,
            item("Discord'u göster", lambda: self._safe(a['show_discord']), enabled=on, visible=bool(a.get('mac'))),
            item("Discord'u gizle (arkada çalışır)", lambda: self._safe(a['hide_discord']), enabled=on,
                 visible=bool(a.get('mac'))),
            item(lambda _: ("Discord'u Dock'tan gizle (izin gerekli)" if a.get('dock_needs_permission', bool)()
                            else "Discord'u Dock'tan gizle (deneysel)"), lambda: self._safe(a['dock']),
                 checked=lambda _: a['dock_on'](), visible=bool(a.get('mac'))),
            menu.SEPARATOR,
            item('Tüneli başlat', lambda: self._safe(a['start']), enabled=off),
            item('Tüneli durdur (Discord açık kalır)', lambda: self._safe(a['stop']), enabled=on),
            item('Tünelli tarayıcı aç (Discord girişi / doğrulama)', lambda: self._safe(a['browser']), enabled=on),
            item('Kopyaladığım bağlantıyı tünelli aç', lambda: self._safe(a['copied']), enabled=on),
            item('Genel tünelli tarayıcı aç (tüm siteler)', lambda: self._safe(a['general']), enabled=on),
            item('Genel tarayıcı tünelini kapat', lambda: self._safe(a['general_off']),
                 enabled=lambda _: bool(a.get('general_on') and a['general_on']())),
            item('Tarayıcı seç', menu(*[
                item(name, (lambda chosen: (lambda: self._safe(lambda: a['choose_browser'](chosen))))(name),
                     checked=(lambda chosen: (lambda _: a['chosen_browser']() == chosen))(name), radio=True)
                for name in a.get('browsers') or []] or [item('Desteklenen tarayıcı bulunamadı', None, enabled=False)])),
            menu.SEPARATOR,
            item('Güncellemeler', menu(
                item('Güncellemeleri şimdi denetle', lambda: self._safe(a['update_check'])),
                item(lambda _: 'Güncellemeyi kur' + (' (' + str(available()) + ')' if available() else ''),
                     lambda: self._safe(a['update_install']), enabled=lambda _: bool(available())),
                item('Neler yeni? (sürüm notları)', lambda: self._safe(a['notes'])),
                item('Kendiliğinden denetle (günde bir)', lambda: self._safe(a['auto_update']),
                     checked=lambda _: a['auto_update_on']()))),
            item(lambda _: 'Sorun raporu gönder' if report_on() else 'Sorun raporu oluştur',
                 lambda: self._safe(a['report'])),
            item('Hata olunca rapor gönder', lambda: self._safe(a['auto_report']),
                 checked=lambda _: bool(a['auto_report_on']()), visible=lambda _: report_on()),
            item('Bilgisayar açılınca başlasın', lambda: self._safe(a['autostart']),
                 checked=lambda _: autostart_state()),
            menu.SEPARATOR,
            item("Discord'u ve tüneli kapat", lambda: self._safe(a['close_all'])),
            item('D-Tunnel uygulamasını kapat', lambda: self._safe(a['quit'])),
            item('Kaldır…', lambda: self._safe(a['uninstall']))))

    _busy = threading.Lock()

    def _safe(self, action):
        if not self._busy.acquire(blocking=False):
            return  # one menu action at a time (no double dialogs)

        def body():
            try:
                action()
            except Exception as error:
                from platform_support import show
                show(str(error), error=True)
            finally:
                self._busy.release()
        threading.Thread(target=body, daemon=True).start()

    def notify(self, message):
        """A quiet system notice (no window, no focus change)."""
        import os
        if os.environ.get('DT_HEADLESS') == '1':
            return
        try:
            if self.icon is not None and getattr(self.icon, 'HAS_NOTIFICATION', False):
                on_main(lambda: self.icon.notify(message, 'D-Tunnel'))
            elif sys.platform == 'darwin':
                import subprocess
                subprocess.run(['/usr/bin/osascript', '-e', 'on run argv\ndisplay notification (item 1 of argv) '
                                'with title "D-Tunnel"\nend run', message], capture_output=True, timeout=15)
        except Exception:
            pass

    def set(self, state, text):
        self.state, self.text = state, text
        if self.icon is not None:
            on_main(self._apply)

    def _apply(self):
        try:
            self.icon.icon = make_image(self.state)
            self.icon.title = 'D-Tunnel — ' + self.text
            self.icon.update_menu()
        except Exception:
            pass

    def run(self, worker):
        """Run worker in a thread; the icon owns the main thread (required on macOS)."""
        if self.icon is None:
            worker()
            return

        self._started = False

        def setup(icon):
            self._started = True
            icon.visible = True

            def body():
                try:
                    worker()
                finally:
                    on_main(icon.stop)
            threading.Thread(target=body, daemon=True).start()
        try:
            self.icon.run(setup=setup)
        except Exception:
            if not self._started:
                worker()
