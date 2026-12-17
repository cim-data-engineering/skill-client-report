#!/usr/bin/env python3
"""Energy and water: the site's electricity and water use by month against the year before,
by meter group, and electricity by the hour. See
references/single-site/energy-and-water/energy-and-water.md.

The site total is the sum of the meters PEAK marks reportable, and the groups are PEAK's
virtual meters, so every figure can be found in PEAK. A reading is placed at the middle of the
period it covers, since PEAK stamps it at the end: a month's bill is stamped on the 1st after it.
"""
import os
import re
import statistics
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "scripts"))
import peak_io as io  # noqa: E402

DIR = "usage"
UTILITIES = ["electricity", "water"]
UNIT = {"electricity": "kWh", "water": "kL"}
READINGS_PER_CALL = 55000    # about 3 MB, well inside the gateway's 30 seconds
DAY = 86400.0
FULL = 0.95                  # a month or day holding less than this share of its readings is part
DEAD_DAYS = 7                # a meter reading zero this many days running while the rest read is worth checking
MAIN = 0.1                   # ... when it carries this share of the use
THIN = 0.2                   # categories covering less of the use than this leave a chart of mostly Other
MAX_GROUPS = 5               # the category colours; smaller groups past them are summed
# Use a square metre a year outside these is more likely the wrong unit than the building
LIKELY = {"electricity": (5, 1500), "water": (0.02, 10)}


def utilities(ctx):
    """The utilities picked, both where the section was asked for by name."""
    return [u for u in UTILITIES if u in ctx["picked"]] or UTILITIES


# ── meters ──────────────────────────────────────────────────────────────────
def label(m):
    name = (m.get("display_name") or m.get("nmi_number") or "").strip()
    return re.sub(r"^VM[-_ ]+", "", name).replace("_", " ").strip() or "Meter %d" % m["nmi_id"]


def streams(m):
    return [s["stream_id"] for s in m.get("nmi_streams") or [] if s.get("reportable")]


def parts(m, meters):
    """The ids of the physical meters a virtual meter sums, through any virtual meter inside it. PEAK
    lists them on the meter, or only as the meters whose parent it is."""
    out, todo, seen = set(), [m["nmi_id"]], set()
    while todo:
        i = todo.pop()
        if i in seen:
            continue
        seen.add(i)
        x = meters.get(i) or {}
        kids = []
        if x.get("meter_type") == "Virtual":
            kids = x.get("virtual_meter_calculation_entities") or [
                k for k, v in meters.items() if v.get("parent_nmi_id") == i]
        todo += kids
        if not kids:
            out.add(i)
    return out


def above(m, meters):
    """The ids of every meter upstream of one, nearest first."""
    out, i = [], m.get("parent_nmi_id")
    while i and i not in out:
        out.append(i)
        i = (meters.get(i) or {}).get("parent_nmi_id")
    return out


def counted(meters, utility):
    """(the meters that make the site total, those left out because another one already counts them)."""
    rep = {i: m for i, m in meters.items() if (m.get("utility_type") or "").lower() == utility and streams(m)}
    inside = {p for i, m in rep.items() if m.get("meter_type") == "Virtual" for p in parts(m, meters) - {i}}
    twice = [m for i, m in rep.items() if i in inside or set(above(m, meters)) & set(rep)]
    return [m for m in rep.values() if m not in twice], twice


def groups(ctx, meters, utility):
    """(the virtual meters that split a utility, {left off: the one it shares meters with}). The ids the
    user chose, else every virtual meter that shares no meter with a smaller one."""
    total = {m["nmi_id"] for m in counted(meters, utility)[0]}
    vms = [m for m in meters.values() if m.get("meter_type") == "Virtual" and m["nmi_id"] not in total
           and (m.get("utility_type") or "").lower() == utility]
    chosen = ctx.get("meter_groups")
    if chosen is not None:
        return [m for m in vms if m["nmi_id"] in chosen], {}
    keep, off = [], {}
    for m in sorted(vms, key=lambda m: (len(parts(m, meters)), m["nmi_id"])):
        # a virtual meter made by subtraction shares its meters by design
        summed = m.get("virtual_meter_calculation_type") == "SELECTED_CHILDREN_SUMMED"
        clash = next((k for k in keep if summed and parts(m, meters) & parts(k, meters)), None)
        if clash:
            off[m["nmi_id"]] = clash
        else:
            keep.append(m)
    return keep, off


# ── windows and calls ───────────────────────────────────────────────────────
def year_before(d):
    return date(d.year - 1, d.month, min(d.day, 28) if d.month == 2 else d.day)


def spans(ctx):
    """The days pulled, ends exclusive: the trend window to today, and the same days a year earlier with a
    day over, so a bill stamped just after midnight is in."""
    start, today = io.d(ctx["trend_months"][0]), io.d(ctx["today"])
    return (start, today), (year_before(start), year_before(today) + timedelta(days=1))


def interval(m):
    """A meter's reading interval in seconds, 15 minutes where PEAK holds none."""
    got = re.fullmatch(r"P(?:(\d+)M)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", m.get("data_interval") or "")
    mo, d, h, mi = (int(x or 0) for x in got.groups()) if got else (0, 0, 0, 0)
    return (mo * 30 + d) * DAY + h * 3600 + mi * 60 or 900.0


def midnight(ctx, day):
    t = datetime(day.year, day.month, day.day, tzinfo=io.zone(ctx["site"].get("timezone")))
    return t.astimezone(timezone.utc)


def stamp(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def pull(ctx, name, meters, span):
    """The history calls for some meters over a span, each as many meters and days as one call carries."""
    rate = {m["nmi_id"]: max(1, len(m.get("nmi_streams") or [])) * DAY / interval(m) for m in meters}
    batches = []
    for i in rate:
        if batches and sum(rate[x] for x in batches[-1] + [i]) * 31 <= READINGS_PER_CALL:
            batches[-1].append(i)
        else:
            batches.append([i])
    out = []
    for ids in batches:
        step = timedelta(days=max(1, int(READINGS_PER_CALL / sum(rate[i] for i in ids))))
        a, end = span
        while a < end:
            b = min(a + step, end)
            out.append(io.gql("%s/%s-%d.json" % (DIR, name, len(out) + 1), "platform.nmi_numbers",
                              {"nmi_ids": ids, "limit": len(ids)},
                              ["nmi_id", {"path": "history",
                                          "args": {"data_type": "active_net", "start_ts": stamp(midnight(ctx, a)),
                                                   "end_ts": stamp(midnight(ctx, b))},
                                          "sub_fields": ["stream_id", {"path": "data", "sub_fields": ["ts", "data"]}]}]))
            a = b
    return out


def calls(ctx):
    return [io.gql(DIR + "/meters.json", "platform.nmi_numbers",
                   {"site_ids": [ctx["site"]["site_id"]], "limit": 500},
                   ["nmi_id", "nmi_number", "display_name", "meter_type", "utility_type", "data_interval",
                    "parent_nmi_id", "virtual_meter_calculation_type", "virtual_meter_calculation_entities",
                    {"path": "nmi_streams", "sub_fields": ["stream_id", "reportable"]}])]


def load_meters(work):
    return {m["nmi_id"]: m for m in io.rows(work, DIR + "/meters.json")}


def more(ctx, work):
    due = io.pages_due(work, calls(ctx))
    if due:
        return due
    meters, (now, before), out = load_meters(work), spans(ctx), []
    for u in utilities(ctx):
        total, _ = counted(meters, u)
        if not total:
            continue
        out += pull(ctx, u + "-now", total, now) + pull(ctx, u + "-before", total, before)
        for g in groups(ctx, meters, u)[0]:
            out += pull(ctx, "group-%d" % g["nmi_id"], [g], now)
    return [c for c in out if not work.has(c["file"])]


def confirm(ctx, work):
    """What to ask before the history is fetched: whether the virtual meters PEAK holds are the split to show."""
    if ctx.get("meter_groups") is not None or io.pages_due(work, calls(ctx)):
        return None
    meters, lines, seen = load_meters(work), [], False
    for u in utilities(ctx):
        keep, off = groups(ctx, meters, u)
        if not keep or not counted(meters, u)[0]:
            continue
        seen = seen or any(work.has("%s/group-%d-1.json" % (DIR, g["nmi_id"])) for g in keep)
        lines.append("%s: %s." % (u.capitalize(), ", ".join("%s (%d)" % (label(g), g["nmi_id"]) for g in keep)))
        if off:
            lines.append("Left off, since each shares meters with one above: %s." % ", ".join(
                "%s (%d)" % (label(meters[i]), i) for i in off))
    if not lines or seen:
        return None
    return ("Before these calls, confirm how use is split by category, with one AskUserQuestion call, header \"Meter "
            "groups\", naming these groups in the question; options \"Use these groups\" and \"No split\".\n  %s\n"
            "Use these: go on. No split, or other groups the user names: plan again with --meter-groups none, or the "
            "ids with commas between, then run next." % "\n  ".join(lines))


# ── readings ────────────────────────────────────────────────────────────────
class Series:
    """One meter stream: {site-local day: [use, readings]}, its reading interval in seconds, and the days the
    whole site read zero, which count as days with no reading."""

    def __init__(self, points, tz, every):
        ts = sorted(points)
        gaps = [(b - a).total_seconds() for a, b in zip(ts, ts[1:])]
        self.step = statistics.median(gaps) if gaps else every
        self.days, self.hours, self.stopped = {}, {}, set()
        half = timedelta(seconds=self.step / 2)
        for t in ts:
            at = (t - half).astimezone(tz)
            day = self.days.setdefault(at.date(), [0.0, 0])
            day[0] += points[t]
            day[1] += 1
            if self.step <= 3600:
                hour = self.hours.setdefault((at.date(), at.hour), [0.0, 0])
                hour[0] += points[t]
                hour[1] += 1
        used = [abs(v) for v, _ in self.days.values() if v]
        self.mean = sum(used) / len(used) if used else 0.0       # use on a day it read something
        self.working = len(used) * 2 > len(self.days)

    def stop(self, dark):
        """Mark the days the whole site read zero."""
        if self.step <= DAY:
            self.stopped = {d for d, (v, _) in self.days.items() if not v} & dark

    def quiet(self, dark):
        """[(first, last)] of each run of DEAD_DAYS or more it read zero while the rest of the site read. A
        supply that switches over reads like a meter that stopped, so these count as zero, not as missing.
        A meter that reads zero most of its life, such as a fire main, has none."""
        if not self.working or self.step > DAY:
            return []
        zero = sorted(d for d, (v, _) in self.days.items() if not v and d not in dark)
        return [(a, b) for a, b in runs(zero) if (b - a).days + 1 >= DEAD_DAYS]

    def cover(self, first, last):
        """The share of the days first to last this stream has readings for."""
        n = sum(c for d, (_, c) in self.days.items() if first <= d <= last and d not in self.stopped)
        return min(1.0, n * self.step / (((last - first).days + 1) * DAY))

    def use(self, first, last):
        return sum(v for d, (v, _) in self.days.items() if first <= d <= last)


class Total:
    """Streams added up. Its cover weighs each stream by its share of the use, so a small meter's gap
    does not make a month part and a main meter's does."""

    def __init__(self, series, dark=None):
        """dark: the days the whole site read zero, for a category judged against the site's total."""
        self.series = series
        zero = [{d for d, (v, _) in s.days.items() if not v} for s in series.values() if s.step <= DAY]
        self.dark = dark if dark is not None else set.intersection(*zero) if zero else set()
        for s in series.values():
            s.stop(self.dark)
        whole = sum(s.mean for s in series.values())
        self.share = {k: s.mean / whole if whole else 0 for k, s in series.items()}

    def cover(self, first, last):
        return sum(self.share[k] * s.cover(first, last) for k, s in self.series.items())

    def use(self, first, last):
        """The use over first to last, None where next to nothing was read."""
        return sum(s.use(first, last) for s in self.series.values()) if self.cover(first, last) > 0.05 else None


def read(ctx, work, names, meters, only=None):
    """{(meter id, stream id): Series} from the saved history calls named. Each file is checked against its
    own call, since one holding another call's readings would show as a gap rather than an error."""
    tz, pts = io.zone(ctx["site"].get("timezone")), {}
    pat = re.compile(re.escape(DIR) + r"/(?:%s)-\d+\.json" % "|".join(map(re.escape, names)))
    for c in work.calls:
        if not pat.fullmatch(c["file"]):
            continue
        win = c["args"]["fields"][1]["args"]
        a, b = io.utc(win["start_ts"]), io.utc(win["end_ts"])
        rows = work.get(c["file"]).rows
        wrong = {r["nmi_id"] for r in rows} != set(io.call_args(c)["nmi_ids"])
        for r in rows:
            for h in r.get("history") or []:
                key = (r["nmi_id"], h["stream_id"])
                if only and key not in only:
                    continue
                got = {io.utc(x["ts"]): x["data"] for x in h.get("data") or [] if x.get("data") is not None}
                wrong = wrong or any(not a <= t <= b for t in got)
                pts.setdefault(key, {}).update(got)
        if wrong:
            raise SystemExit("%s holds another call's readings: save it again from the response to its own call, "
                             "then bundle again." % c["file"])
    return {k: Series(p, tz, interval(meters[k[0]])) for k, p in pts.items() if p}


# ── figures ─────────────────────────────────────────────────────────────────
def month_end(m):
    return io.add_months(m, 1) - timedelta(days=1)


class Months:
    """The trend window's months, and the last day the month to date is read to. A month to date the
    utility holds too few full days of readings for stays on its charts, empty, so they line up with the
    report's others; stops is then its last full day of readings."""

    def __init__(self, ctx, total):
        self.months = [io.d(m) for m in io.whole(ctx, ctx["trend_months"])]
        self.to_date = self.last = self.stops = None
        if ctx["to_date"]:
            first, day = io.d(ctx["to_date"]), io.d(ctx["today"]) - timedelta(days=1)
            self.to_date = first
            while day >= self.months[0] and total.cover(day, day) < FULL:
                day -= timedelta(days=1)
            if (day - first).days + 1 >= io.PART_MONTH_DAYS:
                self.last = day
            elif day >= self.months[0]:
                self.stops = day
            self.months.append(first)

    @property
    def end(self):
        """The last day its charts draw."""
        if self.to_date:
            return self.last or self.to_date - timedelta(days=1)
        return month_end(self.months[-1])

    def use(self, total, m, back=False):
        """The use over a month of the window, or the same days a year earlier; None for an empty month to date."""
        return None if m == self.to_date and not self.last else total.use(*self.days(m, back))

    def cover(self, total, m, back=False):
        return 0.0 if m == self.to_date and not self.last else total.cover(*self.days(m, back))

    def days(self, m, back=False):
        """(first day, last day) of a month of the window, or of the same days a year earlier."""
        end = (self.last or m) if m == self.to_date else month_end(m)
        if not back:
            return m, end
        first = year_before(m)
        full = month_end(first)
        return first, full.replace(day=min(end.day, full.day)) if m == self.to_date else full


def number(v, dp):
    return "{:,.{dp}f}".format(v, dp=dp)


def scale(utility, top):
    """(unit, divisor, decimals) a chart prints in, from its highest figure."""
    if utility == "electricity" and top >= 10000:
        return "MWh", 1000.0, 1 if top < 1e6 else 0
    return UNIT[utility], 1.0, 1 if top < 100 else 0


def meters_link(ctx, utility, meters, first, last, period, tail):
    """PEAK's meters page for these meters over first to last."""
    return ("%s/meters?utilityType=%s&aggregatePeriod=%s&siteId=%s%s&consumptionTypes=Usage&startDate=%s&endDate=%s"
            "&groupBy=Meter%s" % (io.host(ctx["site"]), utility.capitalize(), period, ctx["site"]["site_id"],
                                  "".join("&meterIds=%d" % m["nmi_id"] for m in meters),
                                  midnight(ctx, first).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                  midnight(ctx, last + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z"), tail))


def name_of(m):
    return "%s %d" % (io.month(m.isoformat()), m.year)


def named(months):
    """'June – September 2026 and December 2026': each run of months in a row as a span."""
    out = []
    for m in months:
        if out and io.add_months(out[-1][1], 1) == m:
            out[-1][1] = m
        else:
            out.append([m, m])
    return io.listing(name_of(a) if a == b else io.span(a.isoformat(), b.isoformat()) for a, b in out)


def short_note(gaps):
    """'Readings are missing for 6 days of July 2026 and 16 days of August 2026, so ...', from [(month, cover, days)]."""
    if not gaps:
        return ""
    said = io.listing("%s of %s" % (io.plural(max(1, round((1 - c) * n)), "day"), name_of(m)) for m, c, n in gaps)
    return "Readings are missing for %s, so %s low." % (said, "that month reads" if len(gaps) == 1 else "those months read")


def monthly(ctx, utility, total, win, meters):
    """The month by month chart against the year before, and its figures."""
    now, before, gaps, part = [], [], [], []
    for i, m in enumerate(win.months):
        for back, into in ((True, before), (False, now)):
            first, last = win.days(m, back)
            use, cover = win.use(total, m, back), win.cover(total, m, back)
            into.append(use)
            if use is not None and cover < FULL:
                gaps.append((first, cover, (last - first).days + 1))
                if not back:            # the axis marks this year's month; the note names both years
                    part.append(i)
    shown = [v for v in now + before if v is not None]
    unit, by, dp = scale(utility, max(shown))
    conv = lambda vs: [None if v is None else v / by for v in vs]
    text = lambda vs: ["" if v is None else number(v, dp) for v in conv(vs)]
    has_before = any(v is not None for v in before)
    notes = []
    if win.last:
        notes.append("%s runs from the 1st to the %s%s." % (io.month(win.to_date.isoformat()), ordinal(win.last.day),
                                                           " in both years" if before[-1] is not None else ""))
    elif win.to_date:
        notes.append("%s to date is left empty: PEAK holds %s." % (
            io.month(win.to_date.isoformat()), "%s readings only to %s" % (utility, io.day_long(win.stops.isoformat()))
            if win.stops else "no full day of %s readings in it" % utility))
    notes.append(short_note(sorted(gaps)))
    whole = [m for m in win.months if m != win.to_date or win.last]
    lost = [named([m for m, v in zip(win.months, now) if v is None and m in whole])]
    if not has_before:
        lost.append("the year before")
    else:
        lost.append(named([year_before(m) for m, v in zip(win.months, before) if v is None and m in whole]))
    lost = [w for w in lost if w]
    if lost:
        notes.append("PEAK holds no readings for %s." % " or for ".join(lost))
    say = lambda vs: ", ".join("no reading" if v is None else number(v, dp) for v in conv(vs))
    months = io.span(win.months[0].isoformat(), win.months[-1].isoformat(), sep=" to ")
    return {"kind": "bars", "title": "Monthly %s use" % utility, "unit": unit,
            "legend": [["sw-primary", "This year"]] + ([["sw-benchmark", "A year earlier"]] if has_before else []),
            "months": [io.mon(m.isoformat()) for m in win.months], "to_date": bool(win.to_date),
            "part": [i for i in part if win.months[i] != win.to_date],
            "a": conv(before), "b": conv(now), "labels_a": text(before), "labels_b": text(now),
            "alt": "Bar chart of monthly %s use in %s, %s: %s.%s%s" % (
                utility, unit, months, say(now), " A year earlier: %s." % say(before) if has_before else "",
                io.to_date_note(ctx, [win.to_date.isoformat()]) if win.to_date else ""),
            "note": " ".join(n for n in notes if n),
            "link": meters_link(ctx, utility, meters, win.months[0], win.end, "1%20month",
                                "&comparePrevious=Year")}


def ordinal(n):
    return "%d%s" % (n, "th" if 10 < n % 100 < 14 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


def card(ctx, utility, total, win, chat):
    """The latest full month against the month before it."""
    full = [m for m in win.months if m != win.to_date and total.cover(*win.days(m)) >= FULL]
    if not full:
        chat.append("%s has no card: no month in the last six holds %d%% of its readings." % (
            utility.capitalize(), FULL * 100))
        return None
    m, prev = full[-1], io.add_months(full[-1], -1)
    if m != [x for x in win.months if x != win.to_date][-1]:
        chat.append("The %s card shows %s, the latest month with a full set of readings." % (utility, name_of(m)))
    v = total.use(*win.days(m))
    dp = 1 if v < 100 else 0
    out = {"name": "%s use" % utility.capitalize(), "fig": number(v, dp), "unit": UNIT[utility],
           "sub": name_of(m)}
    if prev in full:
        was = total.use(*win.days(prev))
        c = round(v, dp) - round(was, dp)
        out.update(sub="%s against %s" % (name_of(m), name_of(prev)),
                   delta={"dir": "up" if c > 0 else "down" if c < 0 else "flat",
                          "amount": "%s %s" % (number(abs(c), dp), UNIT[utility]), "from": number(was, dp)})
    return out


def by_group(ctx, work, utility, total, win, meters, chat):
    """Monthly use stacked by virtual meter. What the groups leave of the site total is Other, only where
    PEAK puts every group's meters under the meters the total counts; elsewhere they are metered apart."""
    keep = groups(ctx, meters, utility)[0]
    if not keep:
        if ctx.get("meter_groups") is None:
            chat.append("%s is not split by category: PEAK holds no virtual meter for it at this site. Set one up per "
                        "category in PEAK, then build again." % utility.capitalize())
        return None
    got = read(ctx, work, ["group-%d" % g["nmi_id"] for g in keep], meters)
    rows = []
    for g in keep:
        t = Total({k: s for k, s in got.items() if k[0] == g["nmi_id"]}, total.dark)
        use = [win.use(t, m) for m in win.months]
        if any(use):
            rows.append({"meter": g, "name": label(g), "use": use,
                         "part": [win.cover(t, m) < FULL for m in win.months]})
    blank = [label(g) for g in keep if g not in [r["meter"] for r in rows]]
    if blank:
        chat.append("%s left out of the %s categories, with no use read in the window: %s." % (
            io.plural(len(blank), "virtual meter"), utility, io.listing(blank)))
    if not rows:
        return None
    rows.sort(key=lambda r: -sum(v or 0 for v in r["use"]))
    tops, rest = rows[:MAX_GROUPS], rows[MAX_GROUPS:]
    n = range(len(win.months))
    series = [{"name": r["name"], "use": r["use"]} for r in tops]
    other = [sum(r["use"][i] or 0 for r in rest) for i in n]
    sure = {m["nmi_id"] for m in counted(meters, utility)[0]}
    inside = all(p in sure or set(above(meters.get(p) or {}, meters)) & sure
                 for r in rows for p in parts(r["meter"], meters))
    site = [win.use(total, m) for m in win.months]
    notes = []
    if inside:
        left = [(site[i] or 0) - sum(r["use"][i] or 0 for r in rows) for i in n]
        if min(left) < -0.01 * max(v or 0 for v in site):
            chat.append("The %s categories add up to more than the site total, so a meter is likely in two of them, or "
                        "outside the total. Check the virtual meters in PEAK before sending." % utility)
        elif sum(left) > 0.01 * sum(v or 0 for v in site):
            other = [o + max(0, v) for o, v in zip(other, left)]
            notes.append("Other is the site total less the categories shown.")
            if sum(left) > (1 - THIN) * sum(v or 0 for v in site):
                chat.append("The %s categories cover %d%% of its use, so the chart is mostly Other. Set up virtual meters "
                            "for the rest in PEAK, or plan again with --meter-groups none to leave the chart out." % (
                                utility, round(100 * (1 - sum(left) / sum(v or 0 for v in site)))))
    else:
        notes.append("The categories are metered apart from the site total, so they may not add up to it.")
    if any(other):
        series.append({"name": "Other", "use": other, "other": True})
    part = [i for i in n if any(r["part"][i] for r in rows) and win.months[i] != win.to_date]
    if part:
        notes.append("Months marked part are missing readings.")
    top = max(sum(s["use"][i] or 0 for s in series) for i in n)
    unit, by, dp = scale(utility, top)
    for s in series:
        s["use"] = [(v or 0) / by for v in s["use"]]
    return {"kind": "stack", "title": "Monthly %s use by category" % utility, "unit": unit, "dp": dp,
            "months": [io.mon(m.isoformat()) for m in win.months], "to_date": bool(win.to_date), "part": part,
            "series": series,
            "alt": "Stacked bar chart of monthly %s use by category in %s. %s." % (
                utility, unit, "; ".join("%s: %s" % (s["name"], ", ".join(number(v, dp) for v in s["use"]))
                                         for s in series)),
            "note": " ".join(notes),
            "link": meters_link(ctx, utility, [r["meter"] for r in rows], win.months[0], win.end,
                                "1%20month", "&chartType=stackedColumn&split=METER")}


def by_hour(ctx, total, meters, chat):
    """Electricity hour by hour over the last seven full days, on the seven before."""
    if any(s.step > 3600 for s in total.series.values()):
        chat.append("There is no hourly electricity chart: not every meter in the site total reads hourly or finer.")
        return None
    day, first = io.d(ctx["today"]) - timedelta(days=1), io.d(ctx["quarter"][0]) + timedelta(days=14)
    while day >= first and total.cover(day, day) < FULL:
        day -= timedelta(days=1)
    if day < first:
        chat.append("There is no hourly electricity chart: no day since %s has a full set of readings." %
                    io.day_long(first.isoformat()))
        return None
    if (io.d(ctx["today"]) - day).days > 4:
        chat.append("The hourly electricity chart ends on %s, the last day with a full set of readings." %
                    io.day_long(day.isoformat()))

    def at(d, h):
        """The site's use in one hour, None where its readings are missing. The hour repeated when daylight
        saving ends holds twice the readings, so it is averaged back to one."""
        if total.cover(d, d) < FULL:
            return None
        out = 0.0
        for s in total.series.values():
            v, n = s.hours.get((d, h), (0.0, 0))
            if not n and s.mean:
                return None
            out += v / max(1, round(n * s.step / 3600))
        return out
    weeks = [[day - timedelta(days=back - i) for i in range(7)] for back in (6, 13)]
    now, prev = ([at(d, h) for d in w for h in range(24)] for w in weeks)
    wh, bands = ctx["site"].get("working_hours") or {}, []
    for d in weeks[0] if not ctx.get("hours") else []:      # hours the user gave are the run hours chart's
        key = d.strftime("%A").lower()
        a, b = ([int(x) for x in (wh.get(key + k) or "0:0").split(":")[:2]] for k in ("Start", "End"))
        a, b = a[0] + a[1] / 60, b[0] + b[1] / 60
        bands.append([a, b] if wh.get(key + "Enabled") and b > a else None)
    peak = max((v, i) for i, v in enumerate(now) if v is not None)
    when = weeks[0][peak[1] // 24]
    return {"kind": "week", "title": "Hourly electricity use, last seven days", "unit": "kWh",
            "legend": [["sw-primary", "Last seven days"], ["sw-benchmark", "The seven days before"]]
            + ([["sw-hours", "Working hours"]] if any(bands) else []),
            "days": ["%s %d" % (d.strftime("%a"), d.day) for d in weeks[0]], "now": now, "before": prev, "bands": bands,
            "alt": "Line chart of hourly electricity use, %s, against the seven days before. The highest hour is %s kWh "
                   "at %02d:00 on %s." % (io.period(weeks[0][0].isoformat(), day.isoformat(), dash="to"),
                                          number(peak[0], 0), peak[1] % 24, io.day_long(when.isoformat())),
            "note": "%s, against %s." % (io.period(weeks[0][0].isoformat(), day.isoformat()),
                                         io.period(weeks[1][0].isoformat(), weeks[1][-1].isoformat())),
            "link": meters_link(ctx, "electricity", meters, weeks[0][0], day, "1%20hour",
                                "&comparePrevious=Week&chartType=line")}


def runs(days):
    """[(first, last)] of each run of consecutive days."""
    out = []
    for d in days:
        if out and (d - out[-1][1]).days == 1:
            out[-1] = (out[-1][0], d)
        else:
            out.append((d, d))
    return out


def doubts(ctx, utility, total, win, meters, shared, chat):
    """What to check in PEAK before the report is sent."""
    def when(spans_):
        return io.listing(("on %s" % io.day_long(a.isoformat())) if a == b else
                          "from %s" % io.period(a.isoformat(), b.isoformat(), dash="to") for a, b in spans_)

    ids = sorted({k[0] for k in total.series})
    for k, s in sorted(total.series.items()):
        if not s.mean:
            chat.append("%s is reportable and reads zero throughout, so it adds nothing to the total." % label(meters[k[0]]))
    if total.dark:
        chat.append("%s read zero %s, so those days count as missing. Check the %s." % (
            io.listing([label(meters[i]) for i in ids]) if len(ids) <= 3 else
            "All %d %s meters in the total" % (len(ids), utility), when(runs(sorted(total.dark))),
            "meter or its logger" if len(ids) == 1 else "meters or their loggers"))
    for k, s in sorted(total.series.items()):
        quiet = s.quiet(total.dark) if total.share[k] >= MAIN else []
        if quiet:
            streams = sum(1 for j in total.series if j[0] == k[0])
            chat.append("%s%s read zero %s while the rest of the site's %s read. If it should have read, check the "
                        "meter or its logger: the totals count those days as zero." % (
                            label(meters[k[0]]), " stream %s" % k[1] if streams > 1 else "", when(quiet), utility))
    sums = {}
    for k, s in total.series.items():
        use = tuple(round(s.use(*win.days(m)), 1) for m in win.months)
        if any(use):
            sums.setdefault(use, []).append(label(meters[k[0]]))
    for same in sums.values():
        if len(same) > 1:
            chat.append("%s read exactly the same every month, so one is likely a copy and counted twice." % io.listing(same))
    size = (shared.get("site_facts") or {}).get("building_size")
    full = [m for m in win.months if m != win.to_date and total.cover(*win.days(m)) >= FULL]
    if size and full:
        year = sum(total.use(*win.days(m)) for m in full) / len(full) * 12 / size
        lo, hi = LIKELY[utility]
        if not lo <= year <= hi:
            chat.append("%s works out at %s %s a square metre a year, which is unlikely for a building: check the "
                        "meter's unit in PEAK before sending." % (utility.capitalize(), number(year, 2 if year < 10 else 0),
                                                                  UNIT[utility]))


def build(ctx, work, shared):
    meters, chat, cards, charts, shown, partial, to_date = load_meters(work), [], [], [], [], [], False
    for u in utilities(ctx):
        mains, twice = counted(meters, u)
        if not mains:
            n = sum((m.get("utility_type") or "").lower() == u for m in meters.values())
            chat.append("%s is left out: PEAK holds %s for this site%s." % (
                u.capitalize(), io.plural(n, "%s meter" % u) if n else "no %s meter" % u,
                ", none marked reportable. Mark the meter that measures the site as reportable in PEAK" if n else ""))
            continue
        if twice:
            chat.append("%s reportable in PEAK but already counted by another reportable meter, so left out of the %s "
                        "total: %s." % ("One meter is" if len(twice) == 1 else "%d meters are" % len(twice), u,
                                        io.listing(label(m) for m in twice)))
        only = {(m["nmi_id"], s) for m in mains for s in streams(m)}
        got = read(ctx, work, [u + "-now", u + "-before"], meters, only)
        blank = sorted({label(meters[i]) for i, s in only if not any(k[0] == i for k in got)})
        if blank:
            chat.append("No readings since %s for %s, so the %s total leaves %s out." % (
                name_of(spans(ctx)[1][0]), io.listing(blank), u, "it" if len(blank) == 1 else "them"))
        total = Total(got)
        win = Months(ctx, total)
        if not any(win.use(total, m) for m in win.months):
            chat.append("%s is left out: its reportable meters hold no use since %s." % (
                u.capitalize(), name_of(win.months[0])))
            continue
        shown.append(u)
        cards.append(card(ctx, u, total, win, chat))
        charts.append(monthly(ctx, u, total, win, mains))
        charts.append(by_group(ctx, work, u, total, win, meters, chat))
        if u == "electricity":
            charts.append(by_hour(ctx, total, mains, chat))
        doubts(ctx, u, total, win, meters, shared, chat)
        to_date = to_date or bool(win.to_date)
        if win.last:
            partial.append(u)
    if partial:
        shared.setdefault("partial", []).append("%s use figures" % io.listing(partial))
    if not shown:
        return {"drop": True, "chat": chat}
    what = io.listing(shown)
    return {
        "usage": {"cards": [c for c in cards if c], "charts": [c for c in charts if c]},
        "statements": {"Energy and water": "How much %s the building used" % what},
        "datelines": {"Energy and water": "%s, against the same months a year earlier." %
                      io.months_text(ctx, ctx["trend_months"] if to_date else io.whole(ctx, ctx["trend_months"]))},
        "notes": {"Electricity and water use":
                  "<strong>%s use.</strong> The sum of the meters marked reportable in PEAK. A month with under %d%% of "
                  "its readings is marked part, and the cards compare full months only." % (what.capitalize(), FULL * 100)},
        "chat": chat,
    }
