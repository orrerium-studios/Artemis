# The finance domain's own state (issue 77): for each day whose spend on Artemis's model runs is higher than the median of the 7 days before it,
# the runs that made it, their kind and their cause, read from the runs table and each run's prompt (FinOps Framework, "Inform" phase: cost
# allocation and anomaly detection). No spending cap is built (StudioPolicy docs/DECISIONS.md:68). Budget against actual from ERPNext waits on
# orrerium-studios/FrappeStack#9, and pricing from dated rates on orrerium-studios/Artemis#210.
import datetime
import os
import statistics

# The days before a day its spend is compared with, and the days the report looks back over.
BEFORE = 7
SHOWN = 7
CAUSE_CHARS = 120


def day_of(run):
    return str(run.get("at") or "")[:10]


def totals(runs):
    # The spend of each day the runs fall on, in US dollars as the SDK counts it.
    found = {}
    for run in runs:
        found[day_of(run)] = found.get(day_of(run), 0.0) + float(run.get("cost_usd") or 0)
    return found


def cause(run, runs_folder):
    # What a run was for: its kind, and the first words of the prompt it was given, which name the question or the task.
    try:
        with open(os.path.join(runs_folder, run["id"], "prompt.md"), encoding="utf-8") as source:
            words = " ".join(source.read().split())
    except OSError:
        words = ""
    return f"{run['kind']}: {words[:CAUSE_CHARS]}" if words else f"{run['kind']}: its prompt is not kept"


def high_days(runs, today, runs_folder):
    # Each of the shown days whose spend is higher than the median of the 7 days before it, with that median and each of its runs, costliest first,
    # with its kind, its cost and its cause.
    spend = totals(runs)
    out = []
    for back in range(SHOWN - 1, -1, -1):
        day = today - datetime.timedelta(days=back)
        before = [spend.get((day - datetime.timedelta(days=n)).isoformat(), 0.0) for n in range(1, BEFORE + 1)]
        median = statistics.median(before)
        total = spend.get(day.isoformat(), 0.0)
        if total > median:
            made = sorted((run for run in runs if day_of(run) == day.isoformat()), key=lambda run: -(run.get("cost_usd") or 0))
            out.append({"day": day.isoformat(), "total": total, "median": median, "runs": [{"id": run["id"], "kind": run["kind"], "cost_usd": float(run.get("cost_usd") or 0), "cause": cause(run, runs_folder)} for run in made]})
    return out


def problems(days):
    # Each day above the median reported with no run or with a run that has no cause: empty when every high day is explained.
    found = []
    for day in days:
        if not day["runs"]:
            found.append(f"{day['day']} is above the median with no run named")
        found += [f"{day['day']}: run {run['id']} has no cause" for run in day["runs"] if not run.get("cause")]
    return found


def lines(days, shown=3):
    # The report lines: 1 per day above its median, with its costliest runs and their causes.
    if not days:
        return [f"- **Spend:** no day of the last {SHOWN} spent more than the median of the {BEFORE} days before it (runs table)."]
    out = []
    for day in days:
        named = "; ".join(f"{run['id']} ({run['kind']}, ${run['cost_usd']:.2f}): {run['cause']}" for run in day["runs"][:shown])
        more = f"; and {len(day['runs']) - shown} more" if len(day["runs"]) > shown else ""
        out.append(f"- **Spend above the median:** {day['day']}: ${day['total']:.2f} against a median of ${day['median']:.2f} over the {BEFORE} days before, made by {named}{more} (runs table; runs/<id>/prompt.md).")
    return out
