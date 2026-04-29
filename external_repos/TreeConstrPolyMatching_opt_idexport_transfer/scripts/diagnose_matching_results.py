import argparse
import csv
from collections import Counter
from pathlib import Path


def split_pipe(value):
    value = (value or "").strip()
    if not value:
        return []
    return [item for item in value.split("|") if item != ""]


def to_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def write_rows(path, fieldnames, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description="Diagnose TreeConstrPolyMatching group-level results.")
    parser.add_argument("--groups", required=True, help="Path to *_data_NtoM_groups.csv")
    parser.add_argument("--details", default="", help="Optional path to *_data_NtoM.csv")
    parser.add_argument("--out-dir", required=True, help="Output diagnostics directory")
    parser.add_argument("--low-weight", type=float, default=0.1, help="Threshold for low positive match weight")
    parser.add_argument("--top-n", type=int, default=200, help="Rows to keep for ranked diagnostic reports")
    args = parser.parse_args()

    groups_path = Path(args.groups)
    out_dir = Path(args.out_dir)
    rows = []
    with groups_path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            set1_ids = split_pipe(row.get("set1_poly_ids"))
            set2_ids = split_pipe(row.get("set2_poly_ids"))
            weight = to_float(row.get("weight"))
            n1 = len(set1_ids)
            n2 = len(set2_ids)
            row["n_set1"] = n1
            row["n_set2"] = n2
            row["group_size"] = n1 + n2
            row["weight_float"] = weight
            rows.append(row)

    type_counts = Counter(row["type"] for row in rows)
    matched = [row for row in rows if row["type"] != "unmatched"]
    unmatched = [row for row in rows if row["type"] == "unmatched"]
    complex_rows = [row for row in matched if row["type"] != "1to1"]
    low_weight = [row for row in matched if 0.0 < row["weight_float"] < args.low_weight]

    total_set1 = sum(row["n_set1"] for row in rows)
    total_set2 = sum(row["n_set2"] for row in rows)
    matched_set1 = sum(row["n_set1"] for row in matched)
    matched_set2 = sum(row["n_set2"] for row in matched)
    unmatched_set1 = sum(row["n_set1"] for row in unmatched)
    unmatched_set2 = sum(row["n_set2"] for row in unmatched)

    weights = [row["weight_float"] for row in matched]
    summary = [
        {"metric": "total_groups", "value": len(rows)},
        {"metric": "matched_groups", "value": len(matched)},
        {"metric": "unmatched_groups", "value": len(unmatched)},
        {"metric": "groups_1to1", "value": type_counts.get("1to1", 0)},
        {"metric": "groups_1toN", "value": type_counts.get("1toN", 0)},
        {"metric": "groups_MtoN", "value": type_counts.get("MtoN", 0)},
        {"metric": "total_set1_polygons", "value": total_set1},
        {"metric": "total_set2_polygons", "value": total_set2},
        {"metric": "matched_set1_polygons", "value": matched_set1},
        {"metric": "matched_set2_polygons", "value": matched_set2},
        {"metric": "unmatched_set1_polygons", "value": unmatched_set1},
        {"metric": "unmatched_set2_polygons", "value": unmatched_set2},
        {"metric": "matched_set1_rate", "value": matched_set1 / total_set1 if total_set1 else 0},
        {"metric": "matched_set2_rate", "value": matched_set2 / total_set2 if total_set2 else 0},
        {"metric": "avg_matched_weight", "value": sum(weights) / len(weights) if weights else 0},
        {"metric": "max_group_size", "value": max((row["group_size"] for row in rows), default=0)},
        {"metric": "max_matched_group_size", "value": max((row["group_size"] for row in matched), default=0)},
        {"metric": "low_weight_threshold", "value": args.low_weight},
        {"metric": "low_weight_groups", "value": len(low_weight)},
    ]

    summary_path = out_dir / "summary.csv"
    write_rows(summary_path, ["metric", "value"], summary)

    report_fields = [
        "match_id",
        "type",
        "weight",
        "n_set1",
        "n_set2",
        "group_size",
        "set1_poly_ids",
        "set1_source_ids",
        "set2_poly_ids",
        "set2_source_ids",
    ]

    def trim_for_report(report_rows):
        return [
            {field: row.get(field, "") for field in report_fields}
            for row in report_rows[: args.top_n]
        ]

    complex_ranked = sorted(complex_rows, key=lambda row: (row["group_size"], row["weight_float"]), reverse=True)
    low_ranked = sorted(low_weight, key=lambda row: row["weight_float"])
    large_unmatched = sorted(unmatched, key=lambda row: row["group_size"], reverse=True)

    write_rows(out_dir / "complex_groups_top.csv", report_fields, trim_for_report(complex_ranked))
    write_rows(out_dir / "low_weight_groups.csv", report_fields, trim_for_report(low_ranked))
    write_rows(out_dir / "large_unmatched_groups.csv", report_fields, trim_for_report(large_unmatched))

    type_distribution = [{"type": key, "groups": value} for key, value in sorted(type_counts.items())]
    write_rows(out_dir / "type_distribution.csv", ["type", "groups"], type_distribution)

    print(f"Wrote diagnostics to {out_dir}")
    print(f"Matched groups: {len(matched)}; unmatched groups: {len(unmatched)}; max group size: {summary[15]['value']}")


if __name__ == "__main__":
    main()
