#!/usr/bin/env python3
"""
Turn IslamicFinder monthly prayer-time screenshots into prayer-times/json/<year>.json.

macOS only: OCR is done by the system Vision framework via a small inline Swift
script (no pip dependencies, no API key, no network).

    python3 tools/extract_prayer_times.py ~/Downloads/Athan/*.PNG

Every row is validated against the real calendar (weekday + day-of-month + row
count), so a misread digit in the date columns fails loudly instead of silently
shifting a month. Times are additionally checked for day-to-day continuity.
"""
import argparse
import calendar
import collections
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

JSON_DIR = Path(__file__).resolve().parent.parent / "prayer-times" / "json"

# Inline Swift: prints "file<TAB>text<TAB>xmin<TAB>xmax<TAB>y_from_top" per token.
OCR_SWIFT = r"""
import Foundation
import Vision
import AppKit

for path in CommandLine.arguments.dropFirst() {
    guard let img = NSImage(contentsOfFile: path),
          let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        FileHandle.standardError.write("cannot load \(path)\n".data(using: .utf8)!); continue
    }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = false
    req.recognitionLanguages = ["en-US"]
    try? VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
    for obs in (req.results ?? []) {
        guard let c = obs.topCandidates(1).first else { continue }
        let b = obs.boundingBox
        print("\(path)\t\(c.string)\t\(b.minX)\t\(b.maxX)\t\(1.0 - b.midY)")
    }
}
"""

# Column x-boundaries of the IslamicFinder table (normalized image width).
BOUNDS = [0.13, 0.22, 0.32, 0.44, 0.56, 0.69, 0.82]
COLS = ["day", "greg", "hijri", "Fajr", "Dhuhr", "Asr", "Maghrib", "Isha"]
PRAYERS = COLS[3:]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = {m: i for i, m in enumerate(calendar.month_name) if m}
Y_TABLE = (0.075, 0.755)  # table body, excluding title banner and app-store footer
ROW_GAP = 0.008  # y distance that separates two table rows
TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(AM|PM)$")


def column(x):
    i = 0
    while i < len(BOUNDS) and x > BOUNDS[i]:
        i += 1
    return COLS[i]


def ocr(paths):
    """Run Vision OCR, returning {image: [(y, column, text), ...]}."""
    proc = subprocess.run(
        ["swift", "-", *paths], input=OCR_SWIFT, capture_output=True, text=True
    )
    if proc.returncode != 0:
        sys.exit(f"OCR failed:\n{proc.stderr}")
    tokens = collections.defaultdict(list)
    for line in proc.stdout.splitlines():
        path, text, x0, x1, y = line.split("\t")
        y = float(y)
        if Y_TABLE[0] < y < Y_TABLE[1]:
            tokens[path.rsplit("/", 1)[-1]].append(
                (y, column((float(x0) + float(x1)) / 2), text)
            )
    return tokens


def to24(raw):
    """'1:47 PM' -> '13:47'. Returns None if the cell isn't a clean time."""
    s = re.sub(r"[^0-9:APM]", "", raw.upper().replace("Р", "P").replace("М", "M")
               .replace("•", ":").replace("·", ":"))
    m = TIME_RE.match(s)
    if not m:
        return None
    h, minute, ampm = int(m.group(1)), int(m.group(2)), m.group(3)
    if h > 12 or minute > 59:
        return None
    if ampm == "PM" and h != 12:
        h += 12
    if ampm == "AM" and h == 12:
        h = 0
    return f"{h:02d}:{minute:02d}"


def table_rows(tokens):
    """Group OCR tokens into table rows: [{column: text}, ...]."""
    rows, current, prev_y = [], [], None
    for y, col, text in sorted(tokens):
        if prev_y is not None and y - prev_y > ROW_GAP:
            rows.append(current)
            current = []
        current.append((col, text))
        prev_y = y
    rows.append(current)
    out = []
    for row in rows:
        cells = {}
        for col, text in row:
            cells[col] = f"{cells[col]} {text}" if col in cells else text
        out.append(cells)
    return out


def read_month(rows):
    """Return (gregorian month name, [day rows]) for one screenshot."""
    month, days = None, []
    for cells in rows:
        if cells.get("day") == "Day":  # header, repeated at each hijri month change
            month = cells.get("greg", month) if cells.get("greg") in MONTHS else month
        elif cells.get("day") in WEEKDAYS:
            days.append(cells)
    return month, days


def extract(tokens, year):
    """Build {iso_date: {prayer: 'HH:MM'}}, collecting validation errors."""
    times, errors = {}, []
    for image in sorted(tokens):
        month, days = read_month(table_rows(tokens[image]))
        if month is None:
            errors.append(f"{image}: no month header found")
            continue
        month_num = MONTHS[month]
        expected = calendar.monthrange(year, month_num)[1]
        if len(days) != expected:
            errors.append(f"{image} {month}: {len(days)} rows, expected {expected}")
        for day, cells in enumerate(days[:expected], start=1):
            date = datetime.date(year, month_num, day)
            if WEEKDAYS[date.weekday()] != cells["day"]:
                errors.append(f"{image} {month} {day}: weekday {cells['day']!r}"
                              f" != {WEEKDAYS[date.weekday()]}")
            printed = re.sub(r"\D", "", cells.get("greg", ""))
            if printed and int(printed) != day:
                errors.append(f"{image} {month} row {day}: date column reads {printed}")
            for prayer in PRAYERS:
                value = to24(cells.get(prayer, ""))
                if value is None:
                    errors.append(f"{image} {month} {day} {prayer}:"
                                  f" unreadable {cells.get(prayer, '')!r}")
                times.setdefault(date.isoformat(), {})[prayer] = value
    return times, errors


def guess_year(tokens):
    """Pick the year whose calendar matches every screenshot's weekday column."""
    this_year = datetime.date.today().year
    for year in range(this_year - 1, this_year + 3):
        if not extract(tokens, year)[1]:
            return year
    return None


def check_continuity(times):
    """Warn on day-to-day jumps that look like a misread digit."""
    def minutes(t):
        h, m = t.split(":")
        return int(h) * 60 + int(m)

    warnings = []
    dates = sorted(times)
    for today, tomorrow in zip(dates, dates[1:]):
        # A DST switch legitimately moves every time by an hour.
        limit = 65 if datetime.date.fromisoformat(tomorrow).month in (3, 10) else 6
        for prayer in PRAYERS:
            a, b = times[today][prayer], times[tomorrow][prayer]
            if a and b and abs(minutes(b) - minutes(a)) > limit:
                warnings.append(f"{prayer} jumps {a} -> {b} on {tomorrow}")
        ordered = [minutes(t) for t in times[tomorrow].values() if t]
        if ordered != sorted(ordered):
            warnings.append(f"{tomorrow}: prayers out of order {times[tomorrow]}")
    return warnings


def write(path, times, location, method, source):
    """Write a prayer-times JSON file, one day per line."""
    with open(path, "w") as f:
        f.write('{\n"location": %s,\n"method": %s,\n"source": %s,\n"times": {\n'
                % (json.dumps(location), json.dumps(method), json.dumps(source)))
        f.write(",\n".join(f'  {json.dumps(d)}: {json.dumps(times[d])}'
                           for d in sorted(times)))
        f.write("\n}\n}\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("images", nargs="+", help="IslamicFinder monthly screenshots")
    ap.add_argument("-o", "--out", help="default: prayer-times/json/<year>.json")
    ap.add_argument("--year", type=int, help="Gregorian year (default: auto-detect)")
    ap.add_argument("--location", default="Berlin")
    ap.add_argument("--method", default="Muslim World League")
    args = ap.parse_args()

    tokens = ocr(args.images)
    year = args.year or guess_year(tokens)
    if year is None:
        sys.exit("Could not determine the year: no candidate matches the weekdays.")
    times, errors = extract(tokens, year)
    if errors:
        sys.exit("Validation failed:\n  " + "\n  ".join(errors))
    for warning in check_continuity(times):
        print(f"⚠️  {warning} (verify against the screenshot)", file=sys.stderr)

    out = args.out or JSON_DIR / f"{year}.json"
    write(out, times, args.location, args.method, "IslamicFinder")
    print(f"✅ {len(times)} days ({year}) → {out}")


if __name__ == "__main__":
    main()
