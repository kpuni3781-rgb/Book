#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
codibook.net/codi 1페이지의 코디 게시물을 수집해 outfit/codibook.json 을 만든다.

- 외부 의존성 없음 (표준 라이브러리 urllib 만 사용)
- 결과: outfit/codibook.json
  {
    "updated_at": "2026-12-01T23:40:00+09:00",
    "source": "https://codibook.net/codi",
    "count": 24,
    "posts": [
      {
        "id": "8776984",
        "url": "https://codibook.net/codi/8776984",
        "title": "데님,코트,부츠 코디",
        "tags": ["데님", "코트", "부츠"],
        "author": "kokomo",
        "likes": 6,
        "img": "https://i3.codibook.net/files/.../212750871.jpg?class=medium",
        "img_full": "https://i3.codibook.net/files/.../78406604.jpg",
        "items": [{"brand": "modimood", "name": "겨울기획 고능한 부츠컷 팬츠"}]
      }
    ]
  }

사용:  python3 outfit/scripts/fetch_codibook.py [--out outfit/codibook.json] [--limit N]
"""

import argparse
import datetime
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

LIST_URL = "https://codibook.net/codi"
SITE = "https://codibook.net"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 한국어·대한민국 기준으로 응답 받기 위한 쿠키
COOKIE = "locale=ko; country=KR"

_pw_browser = None
_pw_ctx = None
_pw_instance = None


def _get_via_urllib(url, timeout=25):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
        "Cookie": COOKIE,
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _get_via_curl(url, timeout=25):
    if not shutil.which("curl"):
        raise RuntimeError("curl 없음")
    cmd = [
        "curl", "-fsSL", "--max-time", str(timeout),
        "-A", UA,
        "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "-H", "Accept-Language: ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
        "-H", f"Cookie: {COOKIE}",
        url,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"curl 실패({res.returncode}): {res.stderr.strip()}")
    return res.stdout


def _ensure_playwright_page():
    global _pw_browser, _pw_ctx, _pw_instance
    if _pw_ctx is not None:
        return _pw_ctx
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "playwright"], check=True)
        subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
        from playwright.sync_api import sync_playwright
    _pw_instance = sync_playwright().start()
    _pw_browser = _pw_instance.chromium.launch(headless=True)
    _pw_ctx = _pw_browser.new_context(
        user_agent=UA,
        locale="ko-KR",
        extra_http_headers={"Accept-Language": "ko-KR,ko;q=0.9"},
    )
    _pw_ctx.add_cookies([
        {"name": "locale", "value": "ko", "domain": ".codibook.net", "path": "/"},
        {"name": "country", "value": "KR", "domain": ".codibook.net", "path": "/"},
    ])
    return _pw_ctx


def _get_via_playwright(url, timeout=30):
    ctx = _ensure_playwright_page()
    page = ctx.new_page()
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
        if resp and resp.status >= 400:
            # WAF JS 챌린지가 있으면 잠깐 대기 후 재확인
            page.wait_for_timeout(3000)
        return page.content()
    finally:
        page.close()


_use_playwright = False


def get(url, retries=3, timeout=25):
    global _use_playwright
    if _use_playwright:
        return _get_via_playwright(url, timeout=timeout)
    last = None
    for attempt in range(retries):
        try:
            return _get_via_urllib(url, timeout=timeout)
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt == 0:
                try:
                    return _get_via_curl(url, timeout=timeout)
                except Exception:  # noqa: BLE001
                    pass
            time.sleep(1.5 * (attempt + 1))
    # urllib·curl 모두 실패하면 브라우저(Playwright)로 전환
    try:
        html_text = _get_via_playwright(url, timeout=timeout)
        if html_text and "codi" in html_text:
            _use_playwright = True
            return html_text
    except Exception as pe:  # noqa: BLE001
        last = f"{last} / playwright: {pe}"
    raise RuntimeError("GET 실패 %s: %s" % (url, last))


def strip_tags(s):
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


# ---------- 1페이지 목록 ----------

CARD_RE = re.compile(r'<div class="set codi" data-codi_id="(\d+)">(.*?)(?=<div class="grid set_wrapper|</div></div></div>\s*<div class="pagination)', re.S)


def parse_list(page):
    """목록 HTML 에서 코디 카드(썸네일·좋아요·구성 아이템)를 뽑는다."""
    cards = []
    # 카드 사이를 안전하게 나누기: data-codi_id 앵커 기준
    parts = re.split(r'<div class="grid set_wrapper codi">', page)
    for part in parts:
        m = re.search(r'<div class="set codi" data-codi_id="(\d+)">', part)
        if not m:
            continue
        cid = m.group(1)
        body = part

        thumb = re.search(r'<img class="thumb" src="([^"]+)"', body)
        if not thumb:
            continue

        likes = 0
        lm = re.search(r'liked_cnt">([\d,]+)<', body)
        if lm:
            likes = int(lm.group(1).replace(",", ""))

        items = []
        for im in re.finditer(
            r'<div class="codi_item_info">\s*'
            r'<div class="codi_brand_name">(.*?)</div>\s*'
            r'<div class="codi_item_title">(.*?)</div>',
            body, re.S,
        ):
            brand = strip_tags(im.group(1))
            name = strip_tags(im.group(2))
            # 가격은 접속 국가(IP)에 따라 통화가 달라져($/원) 싣지 않는다.
            if name:
                items.append({"brand": brand, "name": name})

        cards.append({
            "id": cid,
            "url": "%s/codi/%s" % (SITE, cid),
            "img": thumb.group(1),
            "likes": likes,
            "items": items,
        })
    return cards


# ---------- 상세 페이지 ----------

def parse_detail(page):
    title = ""
    m = re.search(r'<meta property="og:title" content="([^"]*)"', page)
    if m:
        title = html.unescape(m.group(1)).strip()

    tags = []
    m = re.search(r'<meta property="og:description" content="([^"]*)"', page)
    if m:
        desc = html.unescape(m.group(1))
        tags = [t for t in re.findall(r"#([^\s#]+)", desc) if t]

    img_full = ""
    m = re.search(r'<meta property="og:image" content="([^"]*)"', page)
    if m:
        img_full = html.unescape(m.group(1)).strip()

    author = ""
    m = re.search(r'<title>.*?코디 by ([^-<]+?)\s*-\s*코디북</title>', page)
    if m:
        author = html.unescape(m.group(1)).strip()

    return {"title": title, "tags": tags, "img_full": img_full, "author": author}


def main():
    ap = argparse.ArgumentParser()
    here = os.path.dirname(os.path.abspath(__file__))
    default_out = os.path.join(os.path.dirname(here), "codibook.json")
    ap.add_argument("--out", default=default_out)
    ap.add_argument("--limit", type=int, default=0, help="상세 조회할 코디 수 제한(0=전체)")
    ap.add_argument("--delay", type=float, default=0.4, help="상세 요청 간 대기(초)")
    args = ap.parse_args()

    print("목록 수집:", LIST_URL)
    cards = parse_list(get(LIST_URL))
    if not cards:
        print("코디 카드를 찾지 못했습니다. 페이지 구조가 바뀌었을 수 있습니다.", file=sys.stderr)
        return 1

    if args.limit:
        cards = cards[: args.limit]

    posts = []
    for i, c in enumerate(cards, 1):
        try:
            d = parse_detail(get(c["url"]))
        except Exception as e:  # noqa: BLE001
            print("  상세 실패 %s: %s" % (c["url"], e), file=sys.stderr)
            d = {"title": "", "tags": [], "img_full": "", "author": ""}

        post = {
            "id": c["id"],
            "url": c["url"],
            "title": d["title"] or ", ".join([it["name"] for it in c["items"][:3]]) or "코디북 코디",
            "tags": d["tags"],
            "author": d["author"],
            "likes": c["likes"],
            "img": c["img"],
            "img_full": d["img_full"] or c["img"].split("?")[0],
            "items": c["items"],
        }
        posts.append(post)
        print("  [%d/%d] %s %s" % (i, len(cards), post["id"], post["title"][:40]))
        if args.delay:
            time.sleep(args.delay)

    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    data = {
        "updated_at": now.isoformat(timespec="seconds"),
        "source": LIST_URL,
        "count": len(posts),
        "posts": posts,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("저장:", args.out, "(%d개)" % len(posts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
