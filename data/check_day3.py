import csv
from reconciler.parsers.csv_parser import parse_bank_csv

SRC = "data/output/bank_statement.csv"
BROKEN = "data/output/broken.csv"

# 1. Break a copy on purpose
rows = list(csv.reader(open(SRC, encoding="utf-8"), delimiter=";"))
rows[1][3] = "abc"          # bad amount
rows[2][1] = ""             # empty name
rows[3][0] = "31.02.2025"   # impossible date
with open(BROKEN, "w", encoding="utf-8", newline="") as f:
    csv.writer(f, delimiter=";").writerows(rows)

r = parse_bank_csv(BROKEN)
print("broken file:", len(r.transactions), "parsed,", len(r.rejects), "rejected")
for x in r.rejects:
    print("  row", x["row_number"], "->", x["error"])

# 2. Cross-check against the answer key
tx = parse_bank_csv(SRC).transactions
truth = list(csv.DictReader(open("data/output/ground_truth.csv", encoding="utf-8")))
bad = [t for t in truth
       if t["scenario"] == "exact"
       and t["invoice_number"] not in tx[int(t["tx_row"]) - 1].reference_text]
print("exact rows where the invoice number is not in the text:", len(bad))