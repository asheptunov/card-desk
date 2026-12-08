"""Exercise the embedded renderer and Python bridge using a temporary card."""
import io
import json
import os
import shutil
import statistics
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from intake_settings import Preferences


def run_smoke(api_type, create_window, engine):
    import webview
    failures = []
    with tempfile.TemporaryDirectory(prefix="card-desk-trial-") as temp:
        root = Path(temp)
        source, dest = root / "Card", root / "Library"
        dest.mkdir()
        for n in range(4):
            (source / "DCIM" / str(n)).mkdir(parents=True)
        with io.BytesIO() as data:
            Image.new("RGB", (64, 48), "#177568").save(data, "JPEG")
            jpeg = data.getvalue()
        for n in range(1200):
            path = source / "DCIM" / str(n % 4) / f"{n:04}.jpg"
            path.write_bytes(jpeg + n.to_bytes(4, "big"))
            stamp = 1767261600 + (n // 200) * 86400 + (n % 200) * 30
            os.utime(path, (stamp, stamp))
        staged = dest / "Photos to cull" / "Earlier shoot"
        staged.mkdir(parents=True)
        shutil.copyfile(path, staged / path.name)
        api = api_type(Preferences(source=str(source), destination=str(dest)))
        window = create_window(api)

        def test():
            js = window.evaluate_js

            def until(expression, timeout=30):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    value = js(expression)
                    if value:
                        return value
                    time.sleep(.05)
                raise AssertionError(f"{expression} timed out. {js('document.body.innerText.slice(0, 1500)')}")

            try:
                until("document.querySelector('#scan')?.disabled === false && !!document.querySelector('.shoot')")
                js("document.querySelector('#measure').click()")
                time.sleep(2)  # Keep bridge polling out of the high-refresh timing pass.
                stats = json.loads(until("document.querySelector('#report').dataset.result"))
                assert stats["readback"]["n"] == 60 and stats["interval"]["n"] == 180
                print("Embedded sample:", json.dumps(stats), flush=True)
                js("""
                    window.earlyPhotos = false;
                    const obs = new MutationObserver(() => {
                      if (document.querySelector('#files img') && document.querySelector('#scan').disabled)
                        window.earlyPhotos = true;
                    });
                    obs.observe(document.querySelector('#files'), {subtree:true, childList:true});
                    let selectedFirst = false;
                    window.scanFrames = [];
                    let previousFrame;
                    function sweep() {
                      const now = performance.now();
                      if (previousFrame !== undefined) window.scanFrames.push(now - previousFrame);
                      previousFrame = now;
                      const map = document.querySelector('#map');
                      const box = map.getBoundingClientRect();
                      map.dispatchEvent(new PointerEvent('pointermove', {bubbles:true,
                        clientX:box.left + box.width*.18, clientY:box.top + 1 + window.scanFrames.length*9 % (box.height-2)}));
                      if (document.querySelector('#scan').disabled) requestAnimationFrame(sweep);
                    }
                    document.addEventListener('carddesk-scene', () => {
                      const b = document.querySelector('.source');
                      if (b && !selectedFirst) { selectedFirst = true; b.click(); requestAnimationFrame(sweep); }
                    });
                    document.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', ctrlKey:true}));
                """)
                until("document.querySelector('#scanMessage').textContent.startsWith('Scan complete')")
                until("document.querySelector('#files img')?.naturalWidth")
                assert "1,199 to copy" in js("document.querySelector('#scanMessage').textContent")
                assert js("document.querySelector('.source').getAttribute('aria-pressed')") == "true"
                intervals = sorted(js("window.scanFrames"))
                if intervals:
                    print(f"Scan and thumbnail frame intervals ({len(intervals)} samples): "
                          f"median {statistics.median(intervals):.2f} ms, "
                          f"p95 {intervals[(95*len(intervals)-1)//100]:.2f} ms", flush=True)
                js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight',altKey:true}))")
                until("document.querySelector('#pageCount').textContent.startsWith('2 /')")
                js("""
                    const t = document.querySelector('#timeline');
                    t.focus();
                    for (const key of ['ArrowRight','Enter']) t.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));
                """)
                until("document.querySelector('.shoot[aria-pressed=true]') && document.querySelector('#files img')?.naturalWidth")
                print("Thumbnail visible during scan:", js("window.earlyPhotos"), flush=True)
                js("""
                    const timeline = document.querySelector('#timeline');
                    window.originalTimes = document.querySelector('#times').innerText;
                    timeline.dispatchEvent(new KeyboardEvent('keydown',{key:'+',ctrlKey:true,bubbles:true}));
                """)
                until("document.querySelector('#times').innerText !== window.originalTimes")
                js("""
                    const map = document.querySelector('#map');
                    const bands = document.querySelector('#folders');
                    window.originalHeight = bands.offsetHeight;
                    map.dispatchEvent(new KeyboardEvent('keydown',{key:'+',ctrlKey:true,bubbles:true}));
                """)
                until("document.querySelector('#folders').offsetHeight > window.originalHeight")
                js("document.querySelector('#timeline').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
                until("!document.querySelector('#files li')")
                (source / "DCIM").rename(source / "held")
                js("document.querySelector('#scan').click()")
                until("document.querySelector('#scanMessage').textContent.startsWith('Scan stopped')")
                (source / "DCIM").mkdir()
                js("document.querySelector('#scan').click()")
                until("document.querySelector('#scanMessage').textContent.startsWith('No supported captures')")
                assert js("document.querySelector('#charts').hidden")
            except Exception as error:
                failures.append(error)
            finally:
                window.destroy()

        with patch("comparison_cache.cache_file", return_value=root / "checks.sqlite3"):
            webview.start(test, gui=engine)
        if failures:
            raise failures[0]
