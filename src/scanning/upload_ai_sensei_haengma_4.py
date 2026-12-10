#!/usr/bin/env python3
"""
Upload the one-problem-per-file SGFs to AI Sensei (https://ai-sensei.com).

AI Sensei has no public upload API, so this script drives Google Chrome
(through Playwright) on the site's upload page, one file at a time.

Setup (once):
    python -m pip install playwright

Chrome opens with its own profile folder (Chrome doesn't let scripts drive the
profile you have open). By default that is ~/.ai-sensei-sugeundaesajeon/chrome-browser,
the profile your earlier Sugeundaesajeon uploader used, so if you signed in there
you are already signed in here. Otherwise sign in to AI Sensei in the window that
opens; the script continues by itself once the upload page shows its file picker.
On macOS the profile uses the Keychain like normal Chrome, so the sign-in sticks.

Tags: after each upload the script adds the tags "Books" and "Haengma" through the
game page's Menu > Game Tags (change with --tags). The tags must already exist in
AI Sensei. Failures are reported, and `--retag` revisits uploaded games to try again.
Tagged games are remembered in uploaded_tagged.txt.

Usage:
    python upload_ai_sensei.py "Haengma 4 - problems (flat)"
    python upload_ai_sensei.py ROOT --chapters 1 2 3      # only some chapters
    python upload_ai_sensei.py ROOT --limit 3             # try a few first
    python upload_ai_sensei.py ROOT --dry-run             # list what would be uploaded
    python upload_ai_sensei.py ROOT --retag --debug-tags  # (re)try tags on uploaded games

ROOT is either the flat folder (files named CHAPTER-PROBLEM.sgf, e.g. 11-72.sgf)
or the folder with the chapter folders 1..11 (each holding 1.sgf, 2.sgf, ...).

Progress is written to uploaded.csv (file, url, time). Files already listed
there are skipped, so you can stop with Ctrl+C and rerun to continue.

The AI Sensei links are also written as a Markdown table to ai_sensei_links.md
(rebuilt from uploaded.csv after every upload, sorted by chapter and problem).
"""
import argparse, csv, re, sys, time
from pathlib import Path

UPLOAD_URL = "https://ai-sensei.com/upload"
GAME_URL = r"https://ai-sensei\.com/game/[^/?#]+/[^/?#]+(?:[?#].*)?$"
SGF_INPUT = 'input[type="file"][accept*=".sgf"]'
OLD_PROFILE = Path.home() / ".ai-sensei-sugeundaesajeon" / "chrome-browser"
DEFAULT_PROFILE = OLD_PROFILE if OLD_PROFILE.exists() else Path.home() / ".ai-sensei" / "chrome-browser"


class RateLimited(RuntimeError):
    pass

CHAPTERS = {
    1: "응수하는 방법 (How to respond)",
    2: "넘어가는 방법 (How to cross over)",
    3: "모양의 급소 (Vital points of shape)",
    4: "돌을 잡는 방법 (How to capture stones)",
    5: "수순의 묘 (The subtlety of move order)",
    6: "반격하는 방법 (How to counterattack)",
    7: "모양을 수비하는 방법 (How to defend your shape)",
    8: "모양을 정비하는 방법 (How to put your shape in order)",
    9: "돌을 공격하는 방법 (How to attack stones)",
    10: "돌의 엷음을 추궁하는 방법 (How to exploit thinness)",
    11: "돌을 수습하는 방법 (How to settle stones)",
}


def write_markdown(log: Path, md: Path):
    """Rebuild the Markdown table of links from the CSV log."""
    if not log.exists():
        return
    rows = []
    with log.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            cp = chapter_problem(Path(row["file"]))
            if cp:
                rows.append((cp[0], cp[1], row["url"]))
    rows.sort()
    lines = ["# 행마와 맥 4 (Haengma and Maek 4) - AI Sensei links", "",
             "| Chapter | Problem | AI Sensei |", "| --- | ---: | --- |"]
    for ch, n, url in rows:
        name = f"{ch} - {CHAPTERS[ch]}" if ch in CHAPTERS else str(ch)
        lines.append(f"| {name} | {n} | [{ch}.{n}]({url}) |")
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")


FLAT_NAME = re.compile(r"^(\d+)-(\d+)$")


def chapter_problem(path: Path):
    """(chapter, problem) from 'ROOT/11/72.sgf' or from a flat 'ROOT/11-72.sgf'."""
    m = FLAT_NAME.match(path.stem)
    if m:
        return int(m[1]), int(m[2])
    if path.stem.isdigit() and path.parent.name.isdigit():
        return int(path.parent.name), int(path.stem)
    return None


def find_files(root: Path, chapters):
    files = []
    for f in root.rglob("*.sgf"):
        cp = chapter_problem(f)
        if cp and (not chapters or cp[0] in chapters):
            files.append((cp[0], cp[1], f))
    return sorted(files)


def load_done(log: Path):
    if not log.exists():
        return set()
    with log.open(newline="", encoding="utf-8") as fh:
        return {row["file"] for row in csv.DictReader(fh)}


def upload_one(page, path: Path, timeout_s: float, upload_url: str, game_url: str):
    """Upload one SGF; return (review URL, whether AI Sensei already had it)."""
    from urllib.parse import urlsplit
    game_re = re.compile(game_url)
    limited = []

    def track_limit(response):
        if "/user/game-uploads/" in urlsplit(response.url).path and response.status == 429:
            ra = response.headers.get("retry-after")
            limited.append("AI Sensei rate-limited the upload (HTTP 429)." + (f" Retry-After: {ra}." if ra else ""))

    page.goto(upload_url, wait_until="domcontentloaded")
    page.locator(SGF_INPUT).wait_for(state="attached", timeout=30_000)
    page.on("response", track_limit)
    try:
        page.locator(SGF_INPUT).set_input_files({
            "name": path.name, "mimeType": "application/x-go-sgf", "buffer": path.read_bytes()})
        upload = page.get_by_role("button", name="Upload", exact=True).filter(visible=True)
        duplicate = page.get_by_text("Game Already Analyzed", exact=True).filter(visible=True)
        existing = page.get_by_role("button", name="Go to game", exact=True).or_(
            page.get_by_role("link", name="Go to game", exact=True)).filter(visible=True)
        error = page.locator(".alert-danger:visible")
        submitted = opened_existing = False
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if limited:
                raise RateLimited(limited[0])
            if game_re.fullmatch(page.url):
                return page.url, opened_existing
            try:
                if duplicate.count() and not opened_existing and existing.count() == 1:
                    existing.click(timeout=5000); opened_existing = True
                elif not submitted and not duplicate.count() and upload.count() == 1 and upload.is_enabled():
                    upload.click(timeout=5000); submitted = True
                elif error.count():
                    raise RuntimeError(error.first.inner_text(timeout=2000))
            except RuntimeError:
                raise
            except Exception:
                # the dialog re-rendered under us (e.g. "element was detached"): look again
                if game_re.fullmatch(page.url):
                    return page.url, opened_existing
                opened_existing = submitted = False
            page.wait_for_timeout(250)
        raise RuntimeError("timed out waiting for the review page" if submitted or opened_existing
                           else "could not find the Upload button")
    finally:
        page.remove_listener("response", track_limit)


# ---------------------------------------------------------------- tagging
# On a game page AI Sensei has a "Menu" button (#sidebar-menu-button) whose item
# "Game Tags" opens a dialog (.game-tags-editor) listing every tag you have as a
# pill (.tag-wrapper); a pill is assigned when it has the class "active", and a
# click toggles it. The dialog can open partly above the window, so pills are
# clicked with DOM events instead of the mouse.
TOGGLE_PILL = r"""
(name) => {
  const ed = document.querySelector('.game-tags-editor');
  if (!ed) return 'no-editor';
  const pill = [...ed.querySelectorAll('.tag-wrapper')].find(t => t.innerText.trim() === name);
  if (!pill) return 'missing';
  if (pill.classList.contains('active')) return 'already';
  const el = pill.querySelector('.tag') || pill, r = el.getBoundingClientRect();
  const o = {bubbles: true, cancelable: true, view: window, clientX: r.x + 5, clientY: r.y + 5, button: 0};
  for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
    el.dispatchEvent(new (t.startsWith('pointer') ? PointerEvent : MouseEvent)(t, o));
  return 'clicked';
}
"""
IS_ACTIVE = r"""
(name) => { const ed = document.querySelector('.game-tags-editor');
  const p = ed && [...ed.querySelectorAll('.tag-wrapper')].find(t => t.innerText.trim() === name);
  return !!(p && p.classList.contains('active')); }
"""


def tag_game(page, tags):
    """Add `tags` to the game open in `page`. Returns '' on success or an error text."""
    menu = page.locator("#sidebar-menu-button").filter(visible=True)
    menu.first.wait_for(state="visible", timeout=30_000)   # game page fully loaded
    item = page.locator('button[title="Edit the assigned tags for this game"]').filter(visible=True)
    pills = page.locator(".game-tags-editor .tag-wrapper")
    for attempt in range(3):
        if not item.count():
            menu.first.click(timeout=5000)      # the menu toggles, so re-click if it didn't open
            try:
                item.first.wait_for(state="visible", timeout=2000)
            except Exception:
                continue
        item.first.evaluate("b => b.click()")
        try:   # the dialog opens empty and fills in its tag list a moment later
            pills.first.wait_for(state="attached", timeout=10_000)
            break
        except Exception:
            page.keyboard.press("Escape")
            page.wait_for_timeout(500)
    else:
        return "could not open Menu > Game Tags"
    page.wait_for_timeout(300)
    problems = []
    for tag in tags:
        res = page.evaluate(TOGGLE_PILL, tag)
        if res == "missing":
            problems.append(f"no tag named '{tag}' in AI Sensei (create it under Manage Tags)")
        elif res == "no-editor":
            problems.append("the Game Tags dialog closed unexpectedly")
        elif res == "clicked":
            for _ in range(20):                 # wait until AI Sensei shows it as assigned
                if page.evaluate(IS_ACTIVE, tag):
                    break
                page.wait_for_timeout(200)
            else:
                problems.append(f"'{tag}' did not stay selected")
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    return "; ".join(problems)


def debug_dump(page, folder: Path, name: str):
    folder.mkdir(exist_ok=True)
    page.screenshot(path=str(folder / f"{name}.png"), full_page=True)
    items = page.evaluate("""() => [...document.querySelectorAll('button,a,[role=button],[title],[aria-label],i,svg')]
        .filter(e => e.getBoundingClientRect().width > 0)
        .map(e => [e.tagName, e.getAttribute('aria-label')||'', e.getAttribute('title')||'',
                   (e.className && e.className.baseVal !== undefined ? e.className.baseVal : e.className)||'',
                   (e.innerText||'').trim().slice(0,40)].join(' | '))""")
    (folder / f"{name}.txt").write_text("\n".join(items), encoding="utf-8")


def load_tagged(path: Path):
    return set(path.read_text(encoding="utf-8").split()) if path.exists() else set()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", type=Path, help="flat folder (11-72.sgf) or folder with chapter folders 1..11")
    ap.add_argument("--chapters", type=int, nargs="*", help="only these chapter numbers")
    ap.add_argument("--limit", type=int, help="upload at most this many files in this run")
    ap.add_argument("--delay", type=float, default=5.0, help="seconds to wait between uploads (default 5)")
    ap.add_argument("--retries", type=int, default=2, help="extra attempts per file before giving up (default 2)")
    ap.add_argument("--timeout", type=float, default=60.0, help="seconds to wait for each upload (default 60)")
    ap.add_argument("--log", type=Path, default=Path("uploaded.csv"), help="progress log (default uploaded.csv)")
    ap.add_argument("--md", type=Path, default=Path("ai_sensei_links.md"), help="Markdown table of links (default ai_sensei_links.md)")
    ap.add_argument("--profile", type=Path, default=DEFAULT_PROFILE,
                    help=f"Chrome profile folder (default {DEFAULT_PROFILE})")
    ap.add_argument("--browser", choices=["chrome", "chromium", "msedge"], default="chrome",
                    help="browser to launch (default: your installed Google Chrome)")
    ap.add_argument("--cdp", help="attach to an already running Chrome at this address, e.g. http://localhost:9222")
    ap.add_argument("--headless", action="store_true", help="hide the browser (only after you have logged in once)")
    ap.add_argument("--tags", nargs="*", default=["Books", "Haengma"],
                    help='tags to add to each game (default: Books Haengma); "--tags" alone adds none')
    ap.add_argument("--retag", action="store_true",
                    help="don't upload; open the games in uploaded.csv that aren't tagged yet and tag them")
    ap.add_argument("--debug-tags", action="store_true",
                    help="when tagging fails, save a screenshot and the page's buttons to tag_debug/")
    ap.add_argument("--dry-run", action="store_true", help="only list the files that would be uploaded")
    ap.add_argument("--url", default=UPLOAD_URL, help=argparse.SUPPRESS)          # for testing
    ap.add_argument("--game-url", default=GAME_URL, help=argparse.SUPPRESS)      # for testing
    args = ap.parse_args()

    if not args.root.is_dir():
        sys.exit(f"Folder not found: {args.root}")
    done = load_done(args.log)
    tagged_path = args.log.with_name(args.log.stem + "_tagged.txt")
    tagged = load_tagged(tagged_path)
    if args.retag:
        urls = {}
        if args.log.exists():
            with args.log.open(newline="", encoding="utf-8") as fh:
                urls = {r["file"]: r["url"] for r in csv.DictReader(fh)}
        todo = [(ch, n, f) for ch, n, f in find_files(args.root, args.chapters)
                if urls.get(str(f.relative_to(args.root))) and urls[str(f.relative_to(args.root))] not in tagged]
    else:
        todo = [(ch, n, f) for ch, n, f in find_files(args.root, args.chapters)
                if str(f.relative_to(args.root)) not in done]
    if args.limit:
        todo = todo[: args.limit]
    if args.retag:
        print(f"{len(todo)} uploaded game(s) to tag with {args.tags}.")
    else:
        print(f"{len(todo)} file(s) to upload ({len(done)} already in {args.log}).")
    if args.dry_run or not todo:
        for ch, n, f in todo:
            print(f"  chapter {ch}, problem {n}: {f}")
        if not args.dry_run:
            write_markdown(args.log, args.md)
        return

    from playwright.sync_api import sync_playwright

    new_log = not args.log.exists()
    with sync_playwright() as p, args.log.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["file", "url", "time"])
        if new_log:
            writer.writeheader()
        browser = None
        if args.cdp:
            browser = p.chromium.connect_over_cdp(args.cdp)
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
            page = ctx.new_page()
        else:
            kw = {} if args.browser == "chromium" else {"channel": args.browser}
            if args.browser != "chromium" and sys.platform == "darwin":
                # use the macOS Keychain like normal Chrome, so the AI Sensei sign-in is kept
                kw["ignore_default_args"] = ["--use-mock-keychain", "--password-store=basic"]
            args.profile.mkdir(parents=True, exist_ok=True)
            try:
                ctx = p.chromium.launch_persistent_context(str(args.profile), headless=args.headless,
                                                           locale="en-US", **kw)
            except Exception as e:
                sys.exit(f"Could not start {args.browser}: {e}\n"
                         "Is Google Chrome installed? Otherwise use --browser chromium "
                         "(after: python -m playwright install chromium).")
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
        print(f"Chrome profile: {args.cdp or args.profile}")
        print("If AI Sensei asks you to sign in, do it in the browser window; the script waits up to 5 minutes.")
        page.goto(args.url, wait_until="domcontentloaded")
        try:
            page.locator(SGF_INPUT).wait_for(state="attached", timeout=300_000)
        except Exception:
            sys.exit("AI Sensei's upload page never showed its file picker. Are you signed in?")

        failures = []
        tag_fail = []
        for k, (ch, n, f) in enumerate(todo, 1):
            rel = str(f.relative_to(args.root))
            if args.retag:
                url, existed = urls[rel], False
                page.goto(url, wait_until="domcontentloaded")
            else:
                url = err = None
                limited = False
                for attempt in range(args.retries + 1):
                    try:
                        url, existed = upload_one(page, f, args.timeout, args.url, args.game_url)
                        break
                    except RateLimited as e:
                        err, limited = e, True
                        break
                    except Exception as e:
                        err = str(e).splitlines()[0]
                        if attempt < args.retries:
                            print(f"[{k}/{len(todo)}] chapter {ch}, problem {n}: {err} - retrying")
                            time.sleep(args.delay)
                if limited:
                    print(f"[{k}/{len(todo)}] STOPPED at chapter {ch}, problem {n}: {err}")
                    print("Wait a while, then rerun the same command (maybe with a larger --delay).")
                    failures.append(rel)
                    break
                if url is None:  # keep going; report at the end
                    print(f"[{k}/{len(todo)}] FAILED chapter {ch}, problem {n} after {args.retries + 1} attempts: {err}")
                    failures.append(rel)
                    continue
                writer.writerow({"file": rel, "url": url, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
                fh.flush()
                write_markdown(args.log, args.md)
            note = ""
            if args.tags and url not in tagged:
                try:
                    page.wait_for_timeout(1000)
                    err = tag_game(page, args.tags)
                except Exception as e:
                    err = str(e).splitlines()[0]
                if err:
                    note = f"  [tags not added: {err}]"; tag_fail.append(rel)
                    if args.debug_tags:
                        debug_dump(page, Path("tag_debug"), f"{ch}-{n}")
                else:
                    note = "  [tagged]"; tagged.add(url)
                    with tagged_path.open("a", encoding="utf-8") as tf:
                        tf.write(url + "\n")
            print(f"[{k}/{len(todo)}] chapter {ch}, problem {n} -> {url}"
                  + ("  (already on AI Sensei)" if existed else "") + note)
            time.sleep(args.delay)
        if browser:      # attached with --cdp: leave the user's Chrome open, close only our tab
            page.close()
        else:
            ctx.close()

    write_markdown(args.log, args.md)
    print(f"Links saved to {args.md}")
    if tag_fail:
        print(f"\nTags could not be added to {len(tag_fail)} game(s). Fix the cause (e.g. create the tags"
              " once in AI Sensei), then run the same command with --retag. Add --debug-tags to save"
              " screenshots of the game page to tag_debug/ if you want to send them to me.")
    if failures:
        print(f"\n{len(failures)} upload(s) failed; rerun the same command to retry them:")
        for r in failures:
            print("  ", r)


if __name__ == "__main__":
    main()
