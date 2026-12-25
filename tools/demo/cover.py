"""A 4:3 cover for a portfolio form, made from the approval-page still: python tools/demo/cover.py

Needs Playwright and an installed Chrome. Writes docs/images/cover-4x3.png (2000 x 1500).
"""
import asyncio
import base64
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[2]
shot = base64.b64encode((ROOT / "docs/images/cover-score-and-draft.png").read_bytes()).decode()
HTML = f"""<!doctype html><meta charset=utf-8><style>
html,body{{margin:0;width:1000px;height:750px;background:#F4F4F2;font-family:"Noto Sans","Segoe UI",sans-serif;color:#17202A;overflow:hidden}}
header{{background:#17202A;color:#fff;height:150px;box-sizing:border-box;padding:30px 40px 0}}
h1{{margin:0;font-size:44px;letter-spacing:-.015em;font-weight:700}}
header p{{margin:6px 0 0;font-size:21px;color:#C5CDD6}}
.shot{{margin:28px 40px 0;width:920px;height:472px;overflow:hidden;border:1px solid #D8DDE2;background:#fff}}
.shot img{{width:920px;display:block;margin-top:-46px}}
footer{{margin:22px 40px 0;font-size:18px;color:#5B6673}}
</style><header><h1>Lead Intake Automation</h1><p>n8n flow: scored leads, drafted replies, a person approves every email</p></header>
<div class=shot><img src="data:image/png;base64,{shot}"></div>
<footer>Personal demo project on synthetic data. Every company and person is invented.</footer>"""
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome", headless=True)
        page = await b.new_page(viewport={"width": 1000, "height": 750}, device_scale_factor=2)
        await page.set_content(HTML); await page.wait_for_timeout(400)
        await page.screenshot(path=str(ROOT / "docs/images/cover-4x3.png"))
        await b.close()
asyncio.run(main())
