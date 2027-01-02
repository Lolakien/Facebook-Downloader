"""Inspect only the requested media grid and persist IDs as they appear."""

import asyncio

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
    const bottom = Math.max(...tiles.map(a => a.getBoundingClientRect().bottom));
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


async def initial_grid(page, kind, limit, delay):
    """Let late tiles settle before committing the first IDs to history."""
    previous = None
    stable = 0
    for attempt in range(13):
        await checkpoint()
        await check_access(page)
        snapshot = await page.evaluate(GRID, kind)
        ids = dict.fromkeys(
            item
            for link in snapshot["links"]
            if (item := parse_link(link)) and item.kind == kind
        )
        current = tuple(ids)[:limit]
        stable = stable + 1 if current and current == previous else 0
        if stable >= 4 and not snapshot["busy"]:
            break
        previous = current
        if attempt < 12:
            await asyncio.sleep(min(delay, 0.25))
    return snapshot


async def collect(context, source, history, limit=None, name=None, *, delay=1.0, idle_limit=6):
    if source.kind not in TABS:
        raise ValueError("Expected a profile tab")
    guard(context)
    page = await context.new_page()
    watch_access(page)
    seen = {}
    idle = stalled = 0
    was_busy = new_since_scroll = False
    previous_edge = None
    furthest_scroll = 0
    try:
        response = await page.goto(target_url(source), wait_until="domcontentloaded")
        await check_access(page, response)
        await page.locator('[role="main"],main').first.wait_for(timeout=20000)
        kind = TABS[source.kind]
        snapshot = await initial_grid(page, kind, limit, delay)
        title = name or snapshot["title"] or f"Profile_{source.id}"
        while True:
            current = parse_link(page.url)
            guard(context)
            if current != source:
                # A numeric profile may redirect to a handle. Require a
                # matching canonical tab URL before accepting that alias.
                if (
                    not current
                    or current.kind != source.kind
                    or current.id.isdecimal() == source.id.isdecimal()
                ):
                    raise ValueError("Cannot confirm requested profile tab after redirect")
                canonical = await page.evaluate(
                    """() => document.querySelector('link[rel="canonical"]')?.href || ''"""
                )
                if parse_link(canonical) != source or parse_link(page.url) != current:
                    raise ValueError("Cannot confirm profile identity after redirect")
            guard(context)
            fresh = []
            for link in snapshot["links"]:
                item = parse_link(link)
                if item and item.kind == kind and item not in seen:
                    seen[item] = title
                    fresh.append(item)
                    if limit and len(seen) >= limit:
                        break
            if fresh:
                history.add(source, title, fresh)
                report("found", fresh)
                print(f"{source.kind}: {len(seen)} unique (+{len(fresh)})", flush=True)
            if limit and len(seen) >= limit:
                return list(seen.items()), "limit"
            # A delay after scroll alone may expire while the grid is loading.
            # Wait another full interval after new IDs or the end of a busy
            # period, then check access and the grid again before scrolling.
            new_since_scroll = new_since_scroll or bool(fresh)
            # Do not carry idle observations across a moving or replaced edge.
            edge = (
                snapshot["marker"], snapshot["boundary"],
                snapshot["links"][-1:], round(snapshot["bottom"]),
            )
            # Only count forward progress toward a known row. Layout jitter
            # or a growing unrelated feed must not reset the stall limit.
            advancing = snapshot["bottom"] >= 0 and snapshot["scrollY"] > furthest_scroll + 5
            furthest_scroll = max(furthest_scroll, snapshot["scrollY"])
            if edge != previous_edge:
                idle = 0
            previous_edge = edge
            if fresh or snapshot["busy"] or was_busy:
                idle = 0
            else:
                at_end = (
                    await page.evaluate(
                        SCROLL,
                        {
                            "bottom": snapshot["bottom"],
                            "boundary": snapshot["boundary"],
                        },
                    )
                    if snapshot["links"] and (new_since_scroll or snapshot["bottom"] >= 0)
                    else True
                )
                new_since_scroll = False
                idle = idle + 1 if at_end else 0
            was_busy = snapshot["busy"]
            stalled = 0 if fresh or advancing else stalled + 1
            # A footer may be rendered before the next batch. Allow a second
            # quiet window before stopping there, still bounded by the stall cap.
            quiet_limit = idle_limit * (2 if snapshot["boundary"] else 1)
            if idle >= quiet_limit or stalled >= 5 * idle_limit:
                if not seen:
                    raise ValueError(
                        "No matching links in the main grid. Check tab, login and visibility."
                    )
                if idle >= quiet_limit and snapshot["marker"]:
                    return list(seen.items()), "grid-end"
                return list(seen.items()), "idle" if idle >= quiet_limit else "stalled"
            await asyncio.sleep(delay)
            await checkpoint()
            await check_access(page)
            snapshot = await page.evaluate(GRID, kind)
    finally:
        await page.close()
