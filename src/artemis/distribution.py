# The distribution plans of the marketing and distribution domain (issue 92): each product's steps with their dates, read from
# distribution/plans.json on working. Artemis plans, drafts and tracks; every public step waits for JP's approval (docs/DECISIONS.md:32), so a
# public step is never done before it is approved. The morning report names each slipped step, each public step waiting for JP and each step with
# no date, each with the record it comes from.
import datetime
import json
import re

PLANS = "distribution/plans.json"
ROW = re.compile(r"^\S+ docs/DECISIONS\.md:\d+$")


def problems(plans):
    # Each way the plans break their own rules: a step with no id, no step or no record, a date that is not YYYY-MM-DD, an approval that names no
    # decision log row, a public step done before it was approved, and an id used twice. Empty when the plans hold.
    found, seen = [], set()
    for product in plans.get("products") or []:
        for step in product.get("steps") or []:
            name = f"{product.get('product')} {step.get('id')}"
            if not step.get("id") or not step.get("step") or not step.get("record"):
                found.append(f"{name} lacks its id, its step or its record")
            if step.get("id") in seen:
                found.append(f"{name} uses an id already used")
            seen.add(step.get("id"))
            if step.get("due") is not None:
                try:
                    datetime.date.fromisoformat(step["due"])
                except (TypeError, ValueError):
                    found.append(f"{name} has the date {step['due']!r}, not YYYY-MM-DD")
            if step.get("approved") is not None and not ROW.match(str(step["approved"])):
                found.append(f"{name} is approved by {step['approved']!r}, which names no decision log row")
            if step.get("public") and step.get("done") and not step.get("approved"):
                found.append(f"{name} is a public step done with no approval from JP")
    return found


def lines(plans, today):
    # The report lines of the plans on the day: slipped, waiting for JP and undated, each with the plan and the step's own record.
    out = []
    for product in plans.get("products") or []:
        for step in product.get("steps") or []:
            if step.get("done"):
                continue
            where = f"distribution/plans.json, {step['id']}; {step['record']}"
            due = step.get("due")
            if due and datetime.date.fromisoformat(due) < today:
                out.append(f"- **Slipped:** {product['product']}: {step['step']}, due {due}, not done ({where}).")
            if step.get("public") and not step.get("approved"):
                out.append(f"- **Waits for JP:** {product['product']}: {step['step']} is public and waits for his approval ({where}).")
            if not due:
                out.append(f"- **Undated:** {product['product']}: {step['step']} has no date yet ({where}).")
    return out or ["- **Slipped:** nothing (distribution/plans.json)."]


def read(text):
    return json.loads(text)
