"""Offline dashboard regression. Build the front end first. Requires Playwright and Chrome."""

import os
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
HTML = subprocess.check_output(
    [
        "node",
        "--input-type=module",
        "-e",
        "import {DASHBOARD_HTML} from './dist/dashboard/page.js';console.log(DASHBOARD_HTML)",
    ],
    cwd=ROOT,
    encoding="utf-8",
)

FIXTURE = """() => {
  window.EventSource = class { addEventListener() {} };
  window.fetch = async () => ({ok:true, json:async () => ({})});
}"""

START = """() => {
  const entries = Array.from({length:10000}, (_, i) => ({
    id:i, text:'check ' + i, detail:'pytest tests/test_session.py -k case_' + i, tone:'normal'
  }));
  const turn = {running:true, startedAt:1, objective:'检查会话恢复与审批流程', entries};
  const ready = {cwd:'demo / accounts', models:['demo/model']};
  window.update = (rev, extra = {}) => render({rev, state:{ready, transcript:[], turn, ...extra}});
  update(1);
  source.onopen();
}"""


def check(browser, width, height):
    page = browser.new_page(viewport={"width": width, "height": height})
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.evaluate(FIXTURE)
    page.set_content(HTML)
    page.evaluate(START)
    assert page.locator("#live li").count() == 0
    assert "还没有对话" not in page.inner_text("#transcript")
    if width == 1024:
        assert "执行中" in page.inner_text("#panel")
    page.click("#live summary")
    page.wait_for_selector("#live li")
    assert page.locator("#live li").count() == 40
    page.click("#live button:has-text('上一页')")
    first = page.locator("#live li").first
    assert first.inner_text().endswith("case_9920")
    page.evaluate("""() => {
      state.turn.entries.push({text:'next', detail:'new event'});
      update(2, {status:{steps:12}});
    }""")
    assert first.inner_text().endswith("case_9920")
    page.click("#live button:has-text('最早')")
    assert first.inner_text().endswith("case_0")
    page.click("#live button:has-text('最新')")
    assert first.inner_text() == "new event"
    page.click("#live button:has-text('上一页')")
    assert page.evaluate("""() => {
      const selectors = ['html','#live','.record-nav','#composer'];
      return selectors.every(s => {
        const el = document.querySelector(s);
        return el.scrollWidth <= el.clientWidth + 1;
      });
    }""")
    if width >= 1000:
        assert page.locator("#composer").evaluate(
            "e=>e.getBoundingClientRect().bottom<=innerHeight"
        )
    if os.environ.get("XENON_LAYOUT_SHOTS"):
        page.screenshot(
            path=Path(os.environ["XENON_LAYOUT_SHOTS"]) / f"records-{width}.png"
        )
    page.fill("#input", "draft")
    page.evaluate("""() => update(3, {turn:{...state.turn, approval:{
      id:'q', tool:'write_file', capability:'write', targets:['src/session.py'],
      risk:'HIGH', options:['once','deny']
    }}})""")
    page.locator('#cards [data-approval="deny"]').scroll_into_view_if_needed()
    assert page.locator('#cards [data-approval="deny"]').evaluate("""e=>{
      const r=e.getBoundingClientRect();
      return e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
    }""")
    page.evaluate("""() => update(4, {turn:{running:false}, transcript:[{
      id:7, kind:'turn', title:'Review', answer:'Done', alerts:['warning'],
      lines:state.turn.entries.map(e=>e.detail)
    }]})""")
    assert page.locator(".trace li").count() == 0
    assert page.locator(".alert-line").inner_text() == "warning"
    page.click(".trace summary")
    page.wait_for_selector(".trace li")
    assert page.locator(".trace li").last.inner_text() == "new event"
    assert page.input_value("#input") == "draft"
    assert not errors, errors
    print(f"{width}x{height} OK")
    page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        chrome = os.environ.get("CHROME_BIN")
        browser = (
            pw.chromium.launch(executable_path=chrome)
            if chrome
            else pw.chromium.launch(channel="chrome")
        )
        for viewport in [(1440, 900), (1024, 650), (390, 820), (320, 600)]:
            check(browser, *viewport)
        browser.close()
