"""Summarize the latest local copy profile, including a run still in progress."""
import argparse
import json
from collections import Counter
from pathlib import Path

from diagnostics import report_folder


def summarize(path):
    sums, peaks = Counter(), {}
    last = None
    with path.open(encoding="utf-8") as log:
        for line in log:
            if not line.endswith("\n"):  # The sampler may still be writing.
                break
            last = json.loads(line)
            for key, value in last.items():
                if key.endswith("_max_ms"):
                    stage = key.removesuffix("_max_ms")
                    if stage not in peaks or value > peaks[stage][0]:
                        peaks[stage] = value, last["elapsed_s"]
                elif key.endswith(("_ms", "_count")) or key in ("write_busy_s", "write_overlap_s"):
                    sums[key] += value
    if last is None:
        return "Waiting for the first sample."
    elapsed = last["elapsed_s"]
    rate = last["written_bytes"] / max(.001, elapsed) / 1e6
    status = "Final" if last["final"] else "Partial"
    files = f", {last['confirmed_files']} confirmed files" if "confirmed_files" in last else ""
    lines = [f"{status} sample at {elapsed:.1f} s, {rate:.1f} MB/s average, {sums['commit_count']} commits{files}",
             "Stages overlap. Peak times refer to the end of the sampling interval.",
             f"{'Stage':<20} {'Calls':>8} {'Total s':>10} {'Mean ms':>10} {'Peak ms':>10} {'At s':>10}"]
    if sums["write_busy_s"]:
        overlap = 100 * sums["write_overlap_s"] / sums["write_busy_s"]
        lines.insert(1, f"Write calls active for {sums['write_busy_s']:.1f} s, concurrent for {overlap:.1f}% of that time.")
    for stage in sorted(peaks, key=lambda name: sums[name+"_ms"], reverse=True):
        count = sums[stage+"_count"]
        ms = sums[stage+"_ms"]
        peak, at = peaks[stage]
        lines.append(f"{stage:<20} {count:8} {ms/1000:10.3f} {ms/count:10.2f} {peak:10.2f} {at:10.1f}")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", nargs="?", type=Path, default=report_folder()/"last-import.jsonl")
    args = parser.parse_args()
    try:
        print(summarize(args.log))
    except FileNotFoundError:
        parser.exit(1, "Enable scan and copy statistics in Settings and start a copy to record a profile.\n")
