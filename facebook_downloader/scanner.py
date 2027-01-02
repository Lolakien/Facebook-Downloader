"""Inspect only the requested media grid and persist IDs as they appear."""

import asyncio
from dataclasses import dataclass
from functools import lru_cache

from .browser import check_access, guard, watch_access
from .events import checkpoint, report
from .model import TABS, parse_link, target_url

# Re-evaluate the tab on every pass because React can replace its grid nodes.
GRID = r"""kind => {
    const root = document.querySelector('[role="main"],main');
    const empty = {links: [], busy:false, title:'', boundary:false, marker:'', bottom:0, scrollY:window.scrollY};
    if (!root) return empty;
    const excluded = '[role="navigation"],[role="complementary"],[role="dialog"],header,aside,footer,[hidden],[aria-hidden="true"],[role="banner"]';
    const visible = n => !n.closest(excluded) && n.getClientRects().length > 0;
    const label = n => (n.getAttribute('aria-label') || n.innerText || '')
        .trim().toLowerCase().replace(/\s+/g,' ');
    const photo = kind === 'photo';
    const target = photo ? /^(?:photos?|ảnh|hình ảnh|tất cả ảnh|all photos)(?:$|\s|[(:])/ :
        /^(?:reels?|thước phim|video reels)(?:$|\s|[(:])/;
    const other = photo ? /^(?:reels?|thước phim|video|videos)(?:$|\s|[(:])/ :
        /^(?:photos?|ảnh|hình ảnh)(?:$|\s|[(:])/;
    const suggested = /^(?:friends|mutual friends|people you may know|suggested|recommended|more reels|related reels|you may also like|explore|discover|bạn bè|bạn chung|những người bạn có thể quen biết|những người bạn có thể biết|có thể bạn quen|người bạn có thể biết|những người bạn có thể quen|gợi ý|đề xuất|có thể bạn thích|khám phá|reels khác|reels gợi ý|thước phim khác)(?:$|\s|[(:])/;
    const after = (node, ref) => !!(ref.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING);
    const headings = [...root.querySelectorAll('h2,h3,h4,[role="heading"]:not(h1),[role="region"][aria-label],section[aria-label],[role="grid"][aria-label],[role="tabpanel"][aria-label]')]
        .filter(n => visible(n) && !n.closest('a,[role="tablist"]'));
    const start = headings.find(n => target.test(label(n)) && !suggested.test(label(n)));
    const headingBreak = n => n.matches('h2,h3,[role="heading"]') &&
        !target.test(label(n)) && !n.closest('[role="gridcell"]');
    const end = headings.find(n => (!start || after(n,start)) &&
        (suggested.test(label(n)) || other.test(label(n))));
    const matches = a => {
        let u;
        try { u = new URL(a.href); } catch { return false; }
        if (!['facebook.com','www.facebook.com','m.facebook.com'].includes(u.hostname)) return false;
        return photo ? (/^\/photo(?:\.php)?\/?$/.test(u.pathname) && u.searchParams.has('fbid')) ||
            /^\/[^/]+\/photos\/(?:[^/]+\/)?\d+\/?$/.test(u.pathname) :
            /^\/reels?\/\d+\/?$/.test(u.pathname);
    };
    const candidates = [...root.querySelectorAll('a[href]')].filter(a =>
        visible(a) && matches(a) && (!start || after(a,start)) &&
        (!end || after(end,a)) && !a.closest('[role="article"],article,[role="feed"]'));
    if (!candidates.length) return empty;
    const first = candidates[0];
    if (!start && !first.closest('[role="grid"],[role="tabpanel"]')) return empty;
    // A section/region may be just one batch inside a larger gallery.
    // Prefer the explicit gallery, even when its first tile is nested.
    const gallery = first.closest('[role="grid"]') || first.closest('[role="tabpanel"]');
    let grid = gallery;
    if (!grid || !root.contains(grid)) {
        if (!start) return empty;
        // Facebook also renders plain div grids. Find the smallest wrapper
        // containing the tab heading and its first tile.
        grid = start;
        while (grid !== root && !grid.contains(first)) grid = grid.parentElement;
    }
    const gridLabel = (grid.getAttribute('aria-label') || '').trim().toLowerCase();
    if (suggested.test(gridLabel) || other.test(gridLabel)) return empty;
    if (grid === root && !gallery) {
        // A heading can be a sibling of the actual gallery.
        let group = first;
        while (group.parentElement !== root && !group.parentElement.contains(start))
            group = group.parentElement;
        if (group === first && !end) return empty;
        if (group !== first) grid = group;
    }
    // Date headings within a grid are not footers. An unrelated sibling
    // or an unknown heading can bound the search, but cannot confirm an end.
    const dateGroup = /^(?:20\d\d|tháng \d{1,2}|january|february|march|april|may|june|july|august|september|october|november|december)(?:\s+20\d\d)?$/;
    const nextHeading = headings.find(n => after(n,first) && headingBreak(n) &&
        !(grid.contains(n) && dateGroup.test(label(n))));
    const tiles = candidates.filter(a => grid.contains(a) && (!nextHeading || after(nextHeading,a)));
    const next = candidates.find(a => !grid.contains(a) && after(a,grid));
    const boundary = !!(end || next || nextHeading);
    const marker = end && !next && (!nextHeading || nextHeading === end) ? label(end) : '';
    // Avoid the argument limit of Math.max(...array) for very large galleries.
    const bottom = tiles.reduce((max, a) => Math.max(max, a.getBoundingClientRect().bottom), -Infinity);
    // The loader can be a sibling of the grid, just before the next section.
    const busy = grid.matches('[aria-busy="true"]') ||
        [...root.querySelectorAll('[role="progressbar"],[aria-busy="true"]')].some(n =>
            visible(n) && (grid.contains(n) || after(n,first)) &&
            (!end || after(end,n)) && (!nextHeading || after(nextHeading,n)) &&
            (!next || after(next,n)));
    return {links:tiles.map(a=>a.href), busy, bottom, boundary, marker, scrollY:window.scrollY,
            title:root.querySelector('h1')?.innerText?.split('\n')[0] || ''};
}"""
SCROLL = r"""({bottom,boundary}) => {
    const doc = document.scrollingElement;
    const atEnd = doc.scrollTop + innerHeight >= doc.scrollHeight - 5;
    const step = Math.floor(innerHeight * 0.8);
    // Bring the last row into view far enough to trigger lazy loading
    // without advancing through the following recommendations.
    const remaining = Math.ceil(bottom - innerHeight * 0.8);
    if (boundary && remaining <= 5) return true;
    window.scrollBy(0, boundary ? Math.min(step, remaining) : step);
    return atEnd;
}"""


class GridLinks:
    """Keep URL parsing local to one tab. Never cache the DOM or access state."""

    def __init__(self, kind):
        self.kind = kind
        self.parse = lru_cache(maxsize=8192)(parse_link)

    def new_items(self, links, seen, limit):
        """Return unseen IDs in DOM order, stopping at the requested total."""
        if limit and len(seen) >= limit:
            return []
        fresh = {}
        for url in links:
            item = self.parse(url)
            if item and item.kind == self.kind and item not in seen:
                fresh[item] = None
                if limit and len(seen) + len(fresh) >= limit:
                    break
        return list(fresh)


@dataclass
class ScanProgress:
    """Track a stationary edge separately from the overall lack of progress."""

    idle_limit: int
    idle: int = 0
    stalled: int = 0
    furthest_scroll: float = 0
    previous_edge: tuple | None = None
    was_busy: bool = False
    new_since_scroll: bool = False

    async def observe(self, page, snapshot, *, fresh):
        bottom = snapshot["bottom"]
        boundary = snapshot["boundary"]
        links = snapshot["links"]
        edge = (
            snapshot["marker"],
            boundary,
            links[-1] if links else None,
            round(bottom),
        )
        if edge != self.previous_edge:
            self.idle = 0
        self.previous_edge = edge

        # A growing unrelated feed or layout jitter must not defeat the stall cap.
        position = snapshot["scrollY"]
        advancing = bottom >= 0 and position > self.furthest_scroll + 5
        self.furthest_scroll = max(self.furthest_scroll, position)
        self.stalled = 0 if fresh or advancing else self.stalled + 1

        # After a busy period or new IDs, allow another full settling interval.
        self.new_since_scroll = self.new_since_scroll or fresh
        if fresh or snapshot["busy"] or self.was_busy:
            self.idle = 0
        else:
            at_end = True
            if links and (self.new_since_scroll or bottom >= 0):
                at_end = await page.evaluate(
                    SCROLL, {"bottom": bottom, "boundary": boundary}
                )
            self.new_since_scroll = False
            self.idle = self.idle + 1 if at_end else 0
        self.was_busy = snapshot["busy"]

        # A footer can appear before the last batch. Wait twice as long there.
        quiet_limit = self.idle_limit * (2 if boundary else 1)
        if self.idle >= quiet_limit:
            return "grid-end" if snapshot["marker"] else "idle"
        if self.stalled >= 5 * self.idle_limit:
            return "stalled"
        return None


async def read_grid(page, kind):
    await checkpoint()
    await check_access(page)
    return await page.evaluate(GRID, kind)


async def initial_grid(page, parser, limit, delay):
    """Let late tiles settle before committing the first IDs to history."""
    previous = None
    stable = 0
    for attempt in range(13):
        snapshot = await read_grid(page, parser.kind)
        current = parser.new_items(snapshot["links"], (), limit)
        stable = stable + 1 if current and current == previous else 0
        if stable >= 4 and not snapshot["busy"]:
            break
        previous = current
        if attempt < 12:
            await asyncio.sleep(min(delay, 0.25))
    return snapshot


async def confirm_source(context, page, source):
    """Only accept a numeric ID / handle redirect confirmed by the canonical tab."""
    guard(context)
    current = parse_link(page.url)
    if current == source:
        return
    if (
        not current
        or current.kind != source.kind
        or current.id.isdecimal() == source.id.isdecimal()
    ):
        raise ValueError("Cannot confirm requested profile tab after redirect")
    canonical = await page.evaluate(
        """() => document.querySelector('link[rel="canonical"]')?.href || ''"""
    )
    guard(context)
    if parse_link(canonical) != source or parse_link(page.url) != current:
        raise ValueError("Cannot confirm profile identity after redirect")


async def collect(
    context, source, history, limit=None, name=None, *, delay=1.0, idle_limit=6
):
    if source.kind not in TABS:
        raise ValueError("Expected a profile tab")
    guard(context)
    parser = GridLinks(TABS[source.kind])
    progress = ScanProgress(idle_limit)
    seen = {}
    page = await context.new_page()
    try:
        watch_access(page)
        response = await page.goto(target_url(source), wait_until="domcontentloaded")
        await check_access(page, response)
        await page.locator('[role="main"],main').first.wait_for(timeout=20000)
        snapshot = await initial_grid(page, parser, limit, delay)
        title = name or snapshot["title"] or f"Profile_{source.id}"
        while True:
            await confirm_source(context, page, source)
            fresh = parser.new_items(snapshot["links"], seen, limit)
            if fresh:
                history.add(source, title, fresh)
                seen.update(dict.fromkeys(fresh, title))
                report("found", fresh)
                print(f"{source.kind}: {len(seen)} unique (+{len(fresh)})", flush=True)
            if limit and len(seen) >= limit:
                return list(seen.items()), "limit"
            reason = await progress.observe(page, snapshot, fresh=bool(fresh))
            if reason:
                if not seen:
                    raise ValueError(
                        "No matching links in the main grid. Check tab, login and visibility."
                    )
                return list(seen.items()), reason
            await asyncio.sleep(delay)
            snapshot = await read_grid(page, parser.kind)
    finally:
        await page.close()
