"""A1 受控反演面板浏览器验收：1280×800 与 390×844，通过案例和负例。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def open_panel(page):
    page.locator('summary').filter(has_text='受控反演实验').click()
    page.wait_for_selector('.inverse-experiment select', timeout=30000)
    page.wait_for_function(
        "() => document.querySelectorAll('.inverse-experiment select option').length >= 4",
        timeout=30000,
    )


def read_result(page):
    return page.evaluate("""() => {
      const panel = document.querySelector('.inverse-experiment');
      const badge = document.querySelector('.ie-badge');
      return {
        badge: badge?.textContent?.trim() || '',
        truth: document.querySelector('.ie-truth')?.innerText || '',
        peaks: document.querySelector('.ie-peaks')?.innerText || '',
        estimate: !!document.querySelector('.ie-result-grid'),
        panelOverflow: panel ? panel.scrollWidth - panel.clientWidth : -1,
        pageOverflow: document.documentElement.scrollWidth - window.innerWidth,
        visible: !!panel?.getClientRects().length,
      };
    }""")


def run_case(page, label=None):
    if label:
        page.select_option('.inverse-experiment select', label=label)
    page.get_by_role('button', name='运行受控反演').click()
    page.wait_for_function(
        "() => { const t = document.querySelector('.ie-badge')?.textContent || '';"
        " return t.includes('识别') || t.includes('拒绝'); }",
        timeout=30000,
    )
    return read_result(page)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:5191/river')
    parser.add_argument('--out', default='docs/validation/inverse_web_20261201')
    parser.add_argument('--channel', default='', help='例如 msedge 或 chrome；留空用 Playwright 自带 Chromium')
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report = {'url': args.url, 'checks': {}, 'screenshots': []}

    launch = {'channel': args.channel} if args.channel else {}
    with sync_playwright() as browser:
        chromium = browser.chromium.launch(**launch)
        page = chromium.new_page(viewport={'width': 1280, 'height': 800})
        page.goto(args.url, wait_until='domcontentloaded')
        page.wait_for_selector('.model-guide', timeout=30000)
        open_panel(page)
        default = page.locator('.inverse-experiment select').input_value()
        passed = run_case(page)
        passed['pass'] = (passed['badge'].startswith('情景内识别')
                          and passed['estimate'] and '0.5' in passed['truth']
                          and '600 m' in passed['peaks']
                          and passed['panelOverflow'] <= 1 and passed['pageOverflow'] <= 1)
        report['checks']['pass_1280'] = passed
        page.locator('.inverse-experiment').screenshot(path=str(out / 'inverse_pass_1280x800.png'))
        report['screenshots'].append(str(out / 'inverse_pass_1280x800.png'))

        negative = run_case(page, '600 m 错误流速负例')
        negative['pass'] = (negative['badge'].startswith('拒绝')
                            and not negative['estimate'] and not negative['peaks']
                            and negative['panelOverflow'] <= 1 and negative['pageOverflow'] <= 1)
        report['checks']['negative_1280'] = negative
        page.locator('.inverse-experiment').screenshot(path=str(out / 'inverse_negative_1280x800.png'))
        report['screenshots'].append(str(out / 'inverse_negative_1280x800.png'))
        chromium.close()

        chromium = browser.chromium.launch(**launch)
        mobile = chromium.new_page(viewport={'width': 390, 'height': 844})
        mobile.goto(args.url, wait_until='domcontentloaded')
        mobile.wait_for_selector('.model-guide', timeout=30000)
        open_panel(mobile)
        mobile_result = run_case(mobile)
        mobile_result['pass'] = (mobile_result['badge'].startswith('情景内识别')
                                 and mobile_result['estimate']
                                 and mobile_result['panelOverflow'] <= 1
                                 and mobile_result['pageOverflow'] <= 1)
        report['checks']['pass_390'] = mobile_result
        mobile.locator('.inverse-experiment').screenshot(path=str(out / 'inverse_pass_390x844.png'))
        report['screenshots'].append(str(out / 'inverse_pass_390x844.png'))
        chromium.close()

    report['default_scenario'] = default
    report['passed'] = all(item.get('pass') for item in report['checks'].values())
    (out / 'browser_inverse_20261201.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'passed': report['passed'],
                      **{key: item.get('pass') for key, item in report['checks'].items()}},
                     ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
