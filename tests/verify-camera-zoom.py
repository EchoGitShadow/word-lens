#!/usr/bin/env python3
"""Camera picker and snapped-photo zoom/pan checks for Word Lens."""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "tests" / "sample-text.png"

DEVICES = [
    {"deviceId": "front", "kind": "videoinput", "label": "Front Camera"},
    {"deviceId": "wide", "kind": "videoinput", "label": "Back Camera"},
    {"deviceId": "ultra", "kind": "videoinput", "label": "Back Ultra Wide Camera"},
    {"deviceId": "dual", "kind": "videoinput", "label": "Back Dual Wide Camera"},
    {"deviceId": "triple", "kind": "videoinput", "label": "Back Triple Camera"},
    {"deviceId": "desk", "kind": "videoinput", "label": "Back Desk View Camera"},
]


def b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    failures = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}" + (f" — {detail}" if detail else ""), flush=True)
        if not ok:
            failures.append(name)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2).new_page()
        page.set_default_timeout(180000)
        page.goto(args.url, wait_until="domcontentloaded")
        page.wait_for_function("() => window.__wordLensTest && window.__wordLensTest.pickCameraDevice")

        default = page.evaluate(
            """({ devices }) => {
              const pick = window.__wordLensTest.pickCameraDevice;
              const all = pick(devices, { closeUp: false });
              const close = pick(devices, { closeUp: true });
              const noUltra = pick(devices.filter((d) => d.deviceId !== "ultra"), { closeUp: true });
              const virtualOnly = pick(devices.filter((d) => ["dual","triple","desk"].includes(d.deviceId)), { closeUp: false });
              const virtualClose = pick(devices.filter((d) => ["dual","triple","desk"].includes(d.deviceId)), { closeUp: true });
              const dualAndWide = pick(devices.filter((d) => d.deviceId !== "ultra"), { closeUp: false });
              return {
                defaultOn: window.__wordLensTest.getCloseUp(),
                all, close, noUltra, virtualOnly, virtualClose, dualAndWide,
                scores: devices.map((d) => ({
                  id: d.deviceId,
                  label: d.label,
                  photo: window.__wordLensTest.scoreCameraLabel(d.label, { closeUp: false }),
                  closeUp: window.__wordLensTest.scoreCameraLabel(d.label, { closeUp: true }),
                })),
              };
            }""",
            {"devices": DEVICES},
        )
        check("close_up_default_off", default["defaultOn"] is False, str(default["defaultOn"]))
        check(
            "photo_picks_back_camera",
            default["all"] and default["all"]["deviceId"] == "wide",
            json.dumps(default["all"]),
        )
        check(
            "close_up_picks_ultra_wide",
            default["close"] and default["close"]["deviceId"] == "ultra",
            json.dumps(default["close"]),
        )
        check(
            "close_up_fallback_to_1x",
            default["noUltra"] and default["noUltra"]["deviceId"] == "wide",
            json.dumps(default["noUltra"]),
        )
        check("never_picks_virtual_photo", default["virtualOnly"] is None, json.dumps(default["virtualOnly"]))
        check("never_picks_virtual_close", default["virtualClose"] is None, json.dumps(default["virtualClose"]))
        check(
            "photo_ignores_dual_when_1x_present",
            default["dualAndWide"] and default["dualAndWide"]["deviceId"] == "wide",
            json.dumps(default["dualAndWide"]),
        )
        virtual_scores = [s for s in default["scores"] if s["id"] in ("dual", "triple", "desk")]
        check(
            "virtual_scores_are_reject",
            all(s["photo"] <= -100 and s["closeUp"] <= -100 for s in virtual_scores),
            json.dumps(virtual_scores),
        )

        # Zoom / pan on a snapped OCR result
        js = """
        async (b64) => {
          const binary = atob(b64);
          const bytes = new Uint8Array(binary.length);
          for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
          const blob = new Blob([bytes], { type: "image/png" });
          window.__wordLensTest.setShowAll(true);
          await window.__wordLensTest.recognizeImageBlob(blob);
          return window.__wordLensTest.getState();
        }
        """
        state = page.evaluate(js, b64(SAMPLE))
        words = {w["word"].lower(): w for w in state["words"]}
        check("ocr_for_zoom_has_serendipity", "serendipity" in words, ",".join(words))

        def box_metrics(word: str) -> dict:
            return page.evaluate(
                """(word) => {
                  const el = [...document.querySelectorAll('.word-box')].find((n) =>
                    (n.getAttribute('aria-label') || '').toLowerCase().includes(word)
                  );
                  if (!el) return null;
                  const r = el.getBoundingClientRect();
                  const stage = document.getElementById('stage').getBoundingClientRect();
                  const view = window.__wordLensTest.getViewTransform();
                  const st = window.__wordLensTest.getState();
                  const item = st.words.find((w) => w.word.toLowerCase() === word);
                  const host = document.getElementById('view');
                  const sw = host.clientWidth, sh = host.clientHeight;
                  const natW = st.frame.width, natH = st.frame.height;
                  const fit = Math.min(sw / natW, sh / natH);
                  const width = natW * fit, height = natH * fit;
                  const left = (sw - width) / 2, top = (sh - height) / 2;
                  const localX = left + (item.cx / natW) * width;
                  const localY = top + (item.cy / natH) * height;
                  const expectX = stage.left + view.x + localX * view.scale;
                  const expectY = stage.top + view.y + localY * view.scale;
                  return {
                    box: { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height },
                    expect: { x: expectX, y: expectY },
                    view, word: item.word,
                  };
                }""",
                word,
            )

        before = box_metrics("serendipity")
        check("box_exists_at_1x", bool(before and before["box"]["w"] > 4), json.dumps(before))
        if before:
            dx = abs(before["box"]["x"] - before["expect"]["x"])
            dy = abs(before["box"]["y"] - before["expect"]["y"])
            check("box_aligned_at_1x", dx < 8 and dy < 8, f"dx={dx:.2f} dy={dy:.2f}")

        # Zoom in around the word and pan a bit
        zoomed = page.evaluate(
            """({ x, y }) => {
              window.__wordLensTest.zoomViewTo(2.4, x, y);
              const mid = window.__wordLensTest.getViewTransform();
              window.__wordLensTest.setViewTransform(mid.scale, mid.x - 40, mid.y - 30);
              return window.__wordLensTest.getViewTransform();
            }""",
            {"x": before["box"]["x"], "y": before["box"]["y"]} if before else {"x": 200, "y": 300},
        )
        check("zoom_scale_applied", zoomed["scale"] > 2, json.dumps(zoomed))
        after = box_metrics("serendipity")
        if after:
            dx = abs(after["box"]["x"] - after["expect"]["x"])
            dy = abs(after["box"]["y"] - after["expect"]["y"])
            check("box_aligned_after_zoom_pan", dx < 10 and dy < 10, f"dx={dx:.2f} dy={dy:.2f} view={after['view']}")
            # A tap at the zoomed box's screen position should still hit that word.
            opened = page.evaluate(
                """({ x, y }) => {
                  const hitEl = document.elementFromPoint(x, y);
                  const box = hitEl && hitEl.closest ? hitEl.closest('.word-box') : hitEl;
                  const hit = box && box.getAttribute('aria-label');
                  if (box && typeof box.click === 'function') box.click();
                  const sheet = document.getElementById('sheet');
                  return {
                    hit,
                    word: (document.getElementById('sheet-word') || {}).value || '',
                    shown: !!(sheet && !sheet.hidden),
                  };
                }""",
                {"x": after["box"]["x"], "y": after["box"]["y"]},
            )
            check(
                "tap_hits_word_after_zoom",
                opened["word"].lower() == "serendipity" and "serendipity" in (opened.get("hit") or "").lower() and opened["shown"],
                json.dumps(opened),
            )
        else:
            check("box_aligned_after_zoom_pan", False, "missing box")
            check("tap_hits_word_after_zoom", False, "missing box")

        page.evaluate("() => window.__wordLensTest.resetViewTransform()")
        reset = page.evaluate("() => window.__wordLensTest.getViewTransform()")
        check("reset_zoom", reset["scale"] == 1 and reset["x"] == 0 and reset["y"] == 0, json.dumps(reset))
        back = box_metrics("serendipity")
        if back and before:
            dx = abs(back["box"]["x"] - before["box"]["x"])
            dy = abs(back["box"]["y"] - before["box"]["y"])
            check("boxes_restore_after_reset", dx < 4 and dy < 4, f"dx={dx:.2f} dy={dy:.2f}")

        if args.out:
            Path(args.out).write_text(json.dumps({"ok": not failures, "failures": failures, "camera": default, "zoom": zoomed}, indent=2, default=str))
        browser.close()

    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
