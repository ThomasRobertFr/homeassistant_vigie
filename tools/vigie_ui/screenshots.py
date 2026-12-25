# /// script
# dependencies = ["playwright", "pillow"]
# ///
"""The docs' screenshots, taken from the demo: `docs/images/{panel,llm-check,incident,overview,messages,cards,hazard,footage}.png`.

    uv run tools/vigie_ui/serve.py              # in another terminal
    uv run tools/vigie_ui/screenshots.py        # into custom_components/vigie_alarm/docs/images/
    uv run tools/vigie_ui/screenshots.py --out <dir>

Light mode, 1280 px wide at 2x, saved as PNG at most 1600 px wide. Uses the installed Google Chrome; the cards
page (web/cards.html) loads its icons from jsDelivr.
"""
import argparse
import asyncio
import io
from pathlib import Path

from PIL import Image
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "custom_components/vigie_alarm/docs/images"


def save(png: bytes, out: Path, name: str, width: int = 1600) -> None:
    im = Image.open(io.BytesIO(png)).convert("RGB")
    if im.width > width:
        im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
    path = out / f"{name}.png"
    im.save(path, "PNG", optimize=True)
    print(f"{path}: {im.width}x{im.height}, {path.stat().st_size // 1024} KB")


async def open_page(browser, base: str, query: str, height: int = 800):
    """The demo page, embedded (no demo tabs), light, with its pictures loaded."""
    ctx = await browser.new_context(viewport={"width": 1280, "height": height}, device_scale_factor=2)
    await ctx.add_init_script("localStorage.setItem('ha-demo-mode', 'light')")
    page = await ctx.new_page()
    await page.goto(base + "?embed=1" + query)
    await page.wait_for_load_state("networkidle")
    await page.wait_for_timeout(2500)
    return page, page.frame_locator("#panel")


async def main(base: str, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome")

        # panel: the calm evening, down to the first row of the journal
        page, frame = await open_page(browser, base, "")
        box = await page.locator("#panel").bounding_box()
        first = await frame.locator("div.journal button.sess").first.bounding_box()
        h = first["y"] + first["height"] + 10 - box["y"]
        save(await page.screenshot(clip={**box, "height": h}), out, "panel")
        await page.context.close()

        # llm-check: the garden walk-past (fast model, then the strong one) and the two checks before it
        page, frame = await open_page(browser, base, "")
        await frame.locator("button.sess", has_text="Sat 12 Dec · 9h").click()
        await page.wait_for_timeout(1500)
        row = frame.locator("div.tl-item", has=frame.locator("time", has_text="17:46:00"))
        await row.evaluate("e => e.scrollIntoView({block: 'end'})")  # below the sticky header
        await page.wait_for_timeout(1500)
        rows = row.locator("xpath=preceding-sibling::div[contains(@class,'tl-item')][position()<=2]")
        boxes = [await rows.nth(i).bounding_box() for i in range(await rows.count())] + [await row.bounding_box()]
        x0, y0 = min(b["x"] for b in boxes), min(b["y"] for b in boxes)
        x1, y1 = max(b["x"] + b["width"] for b in boxes), max(b["y"] + b["height"] for b in boxes)
        save(await page.screenshot(clip={"x": x0 - 8, "y": y0 - 8, "width": x1 - x0 + 16, "height": y1 - y0 + 16}),
             out, "llm-check", 1500)
        await page.context.close()

        # incident: the break-in, down to the cameras' timelines
        page, frame = await open_page(browser, base, "&moment=alarm")
        box = await page.locator("#panel").bounding_box()
        title = await frame.locator("h2", has_text="Journal").bounding_box()
        save(await page.screenshot(clip={**box, "height": title["y"] - box["y"] - 6}), out, "incident")
        await page.context.close()

        # overview: Vigie tools > Overview, down to the end of the first two zone cards
        page, frame = await open_page(browser, base, "&view=tools", height=1600)
        box = await page.locator("#panel").bounding_box()
        cards = frame.locator("div.zones > div.zcard")
        bottom = max([(b := await cards.nth(i).bounding_box())["y"] + b["height"] for i in range(2)])
        save(await page.screenshot(clip={**box, "height": bottom + 16 - box["y"]}), out, "overview")
        await page.context.close()

        # messages: Vigie tools > Settings > messages, visit_ending open, down to the end of the Visits group
        page, frame = await open_page(browser, base, "&view=tools", height=2000)
        await frame.locator("nav#tabs button[data-tab=settings]").click()
        card = frame.locator('details[data-sec="messages"]')
        await card.locator("summary").click()
        await card.locator('.mg-row[data-mg="visit_ending"]').click()
        await card.locator('.mg-row[data-mg="arming"]').evaluate("e => e.scrollIntoView({block: 'center'})")
        await page.wait_for_timeout(800)
        top = await card.locator(".mg-bar").bounding_box()
        end = await card.locator('.mg-row[data-mg="visit_over"]').bounding_box()
        box = await card.bounding_box()
        save(await page.screenshot(clip={"x": box["x"], "y": top["y"] - 10, "width": box["width"],
                                         "height": end["y"] + end["height"] + 10 - top["y"]}), out, "messages")
        await page.context.close()

        # footage: a camera recorded by Frigate, on a past moment of its timeline (▶ plays it)
        page, frame = await open_page(browser, base, "")
        card = frame.locator('.card.cam[data-room="living_room"]')
        tl = card.locator(".tl")
        size = await tl.bounding_box()
        await tl.click(position={"x": size["width"] * 0.42, "y": size["height"] / 2})
        await page.wait_for_timeout(1500)
        save(await card.screenshot(), out, "footage")
        await page.context.close()

        # cards: the keypad (armed away, a window bypassed), the row card and the sensors card
        ctx = await browser.new_context(viewport={"width": 800, "height": 900}, device_scale_factor=2)
        page = await ctx.new_page()
        await page.goto(base + "cards.html")
        await page.wait_for_selector("body[data-ready]")
        await page.wait_for_timeout(1000)
        save(await page.locator("#cards").screenshot(), out, "cards")

        # hazard: the keypad while disarmed, with a leak and its "I've seen it"
        await page.goto(base + "cards.html?hazard")
        await page.wait_for_selector("body[data-ready]")
        await page.wait_for_timeout(1000)
        save(await page.locator("vigie-alarm-keypad-card").screenshot(), out, "hazard", 720)
        await ctx.close()

        await browser.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://127.0.0.1:4014/", help="the demo (serve.py)")
    ap.add_argument("--out", type=Path, default=IMAGES)
    args = ap.parse_args()
    asyncio.run(main(args.url, args.out))
