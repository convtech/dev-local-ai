"""เครื่องมือจัดการรายชื่อลูกค้าและดูผลการโทร — รันในคอนเทนเนอร์ ai-agent:
  docker exec fitness-ai-agent python leads_cli.py import /import/leads.csv   นำเข้า/อัปเดตรายชื่อ (phone, name, spoken_name)
  docker exec fitness-ai-agent python leads_cli.py leads                      รายชื่อลูกค้า + สถานะ
  docker exec fitness-ai-agent python leads_cli.py appointments               นัดที่ยืนยันแล้ว (CSV)
  docker exec fitness-ai-agent python leads_cli.py callbacks                  สายที่ต้องโทรกลับ (CSV)
"""
import argparse
import csv
import sys
from pathlib import Path

import leads


def _write_csv(rows) -> None:
    if not rows:
        print("(ไม่มีรายการ)", file=sys.stderr)
        return
    w = csv.writer(sys.stdout)
    w.writerow(rows[0].keys())
    for r in rows:
        w.writerow(tuple(r))


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import", help="นำเข้ารายชื่อจากไฟล์ CSV")
    imp.add_argument("file", type=Path)
    sub.add_parser("leads", help="รายชื่อลูกค้า + สถานะ")
    sub.add_parser("appointments", help="นัดที่ยืนยันแล้ว")
    sub.add_parser("callbacks", help="สายที่ต้องโทรกลับ")
    args = ap.parse_args(argv)

    if args.cmd == "import":
        try:
            n, errors = leads.import_csv(args.file)
        except (OSError, ValueError) as e:
            print(f"นำเข้าไม่สำเร็จ: {e}", file=sys.stderr)
            return 1
        print(f"นำเข้า {n} แถว, ข้าม {len(errors)} แถว")
        for e in errors:
            print(f"  {e}", file=sys.stderr)
        return 1 if errors else 0
    rows = {"leads": leads.list_leads, "appointments": leads.list_appointments, "callbacks": leads.list_callbacks}[args.cmd]()
    _write_csv(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
