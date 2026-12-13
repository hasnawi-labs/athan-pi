#!/usr/bin/env python3
"""
Turn a mosque's yearly Mawaqit calendar PDF (e.g. Seituna Moschee) into
prayer-times/json/<year>.json.

macOS only: the PDF's embedded text is read with the system PDFKit framework via
a small inline Swift script (no OCR, no pip dependencies, no network).

    python3 tools/extract_mawaqit_pdf.py prayer-times/pdf/2027.pdf

Each page is one month: a row per day with a YYYY-MM-DD date and six times
(Fajr, Shuruq, Dhuhr, Asr, Maghrib, Isha), in either column direction. A row
dated outside its page's month is dropped (the February page carries a stray
1 March). The result must cover every day from its first to its last date, with
the six times in order, or nothing is written.
"""
import argparse
import collections
import datetime
import re
import subprocess
import sys

from extract_prayer_times import JSON_DIR, check_continuity, write

# Inline Swift: prints "page<TAB>x<TAB>y<TAB>text" per text line.
PDF_SWIFT = r"""
import PDFKit

guard let doc = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])) else {
    FileHandle.standardError.write("cannot open PDF\n".data(using: .utf8)!); exit(1)
}
for i in 0..<doc.pageCount {
    let page = doc.page(at: i)!
    for line in page.selection(for: page.bounds(for: .mediaBox))?.selectionsByLine() ?? [] {
        let b = line.bounds(for: page)
        let text = (line.string ?? "").replacingOccurrences(of: "\n", with: " ")
        print("\(i)\t\(b.minX)\t\(b.midY)\t\(text)")
    }
}
"""
DATE_RE = re.compile(r"\d{4}-\d\d-\d\d")
TIME_RE = re.compile(r"\d\d:\d\d")


def pdf_rows(path):
    """Return {(page, y): {"date": str, "times": [(x, 'HH:MM'), ...]}}."""
    proc = subprocess.run(["swift", "-", path], input=PDF_SWIFT,
                          capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f"PDF read failed:\n{proc.stderr}")
    rows = collections.defaultdict(lambda: {"times": []})
    for line in proc.stdout.splitlines():
        page, x, y, text = line.split("\t", 3)
        row = rows[(int(page), round(float(y)))]
        text = text.strip()
        if DATE_RE.fullmatch(text):
            row["date"] = text
        elif TIME_RE.fullmatch(text):
            row["times"].append((float(x), text))
    return rows


def extract(rows):
    """Build {iso_date: {prayer: 'HH:MM'}}, collecting validation errors."""
    times, errors, page_month = {}, [], {}
    for (page, _), row in sorted(rows.items(), key=lambda kv: (kv[0][0], -kv[0][1])):
        if "date" not in row:
            continue
        date = row["date"]
        if page_month.setdefault(page, date[:7]) != date[:7]:
            continue
        ts = [t for _, t in sorted(row["times"])]
        if len(ts) != 6:
            errors.append(f"{date}: {len(ts)} times {ts}")
            continue
        if ts[0] > ts[-1]:  # Arabic layout runs Isha ... Fajr left to right
            ts.reverse()
        if ts != sorted(ts):
            errors.append(f"{date}: times out of order {ts}")
        if date in times:
            errors.append(f"{date}: appears twice")
        fajr, _sunrise, dhuhr, asr, maghrib, isha = ts
        times[date] = {"Fajr": fajr, "Dhuhr": dhuhr, "Asr": asr,
                       "Maghrib": maghrib, "Isha": isha}
    if times:
        first = datetime.date.fromisoformat(min(times))
        span = (datetime.date.fromisoformat(max(times)) - first).days + 1
        missing = [d for d in (str(first + datetime.timedelta(i)) for i in range(span))
                   if d not in times]
        if missing:
            errors.append(f"missing days: {', '.join(missing)}")
    else:
        errors.append("no dated rows found")
    return times, errors


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pdf", help="Mawaqit yearly calendar PDF")
    ap.add_argument("-o", "--out", help="default: prayer-times/json/<year>.json")
    ap.add_argument("--location", default="Berlin")
    ap.add_argument("--method", default="Seituna Moschee (Mawaqit)")
    ap.add_argument("--source", default="Seituna Moschee annual calendar PDF")
    args = ap.parse_args()

    times, errors = extract(pdf_rows(args.pdf))
    if errors:
        sys.exit("Validation failed:\n  " + "\n  ".join(errors))
    for warning in check_continuity(times):
        print(f"⚠️  {warning} (verify against the PDF)", file=sys.stderr)
    out = args.out or JSON_DIR / f"{min(times)[:4]}.json"
    write(out, times, args.location, args.method, args.source)
    print(f"✅ {len(times)} days ({min(times)} → {max(times)}) → {out}")


if __name__ == "__main__":
    main()
