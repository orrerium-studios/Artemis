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


# The days the rate of a product's work is measured over.
RATE_DAYS = 28


def estimate(rate, today):
    # The date the open issues of a product close at the measured rate, with the words that say how it was measured, or None and why not.
    if not rate:
        return None, "its issues could not be read"
    weekly = rate["closed"] * 7 / RATE_DAYS
    said = f"{rate['open']} open issues closing at {weekly:.1f} a week, the {rate['closed']} closed in the {RATE_DAYS} days to {today.isoformat()}"
    if not rate["closed"]:
        return None, f"no issue closed in the {RATE_DAYS} days to {today.isoformat()}, so no rate is measured"
    return today + datetime.timedelta(days=round(rate["open"] * RATE_DAYS / rate["closed"])), said


def lines(plans, today, rates=None):
    # The report lines of the plans on the day: slipped, waiting for JP, and the steps with no date, as an estimate from the measured rate of the
    # product's work or as date not set (docs/DECISIONS.md:43), each with the plan and the step's own record.
    out = []
    rates = rates or {}
    for product in plans.get("products") or []:
        how = (product.get("dates") or {}).get("how")
        for step in product.get("steps") or []:
            if step.get("done"):
                continue
            where = f"distribution/plans.json, {step['id']}; {step['record']}"
            due = step.get("due")
            if due and datetime.date.fromisoformat(due) < today:
                out.append(f"- **Slipped:** {product['product']}: {step['step']}, due {due}, not done ({where}).")
            if step.get("public") and not step.get("approved"):
                out.append(f"- **Waits for JP:** {product['product']}: {step['step']} is public and waits for his approval ({where}).")
            if due:
                continue
            if how == "measured":
                when, said = estimate(rates.get(product["repository"]), today)
                rule = product["dates"]["record"]
                if when:
                    out.append(f"- **Estimate:** {product['product']}: {step['step']}, {when.isoformat()} at the earliest, an estimate from {said} ({where}; {rule}).")
                else:
                    out.append(f"- **Undated:** {product['product']}: {step['step']} has no estimate: {said} ({where}; {rule}).")
            else:
                out.append(f"- **Undated:** {product['product']}: {step['step']}, date not set; its dates go to JP as 1 question ({where}).")
    return out or ["- **Slipped:** nothing (distribution/plans.json)."]


def unset(plans):
    # The products whose dates are not set and that still have a step with no date: their dates go to JP as 1 question each (docs/DECISIONS.md:43).
    return [product for product in plans.get("products") or [] if (product.get("dates") or {}).get("how") != "measured" and any(not step.get("due") and not step.get("done") for step in product.get("steps") or [])]


def ask_dates(plans):
    # Puts to JP, once per product, the 1 question of its dates, keyed in the marketing and distribution domain, and journals it; returns the ids asked.
    from artemis import domains, producer, producer_store
    store, asked = producer.store(), []
    for product in unset(plans):
        key = domains.keyed("marketing and distribution", f"distribution.dates.{producer_store.norm_key(product['product'])}")
        if store.rows("select id from questions where fact_key = ?", (key,)):
            continue
        steps = "; ".join(step["step"] for step in product["steps"] if not step.get("due") and not step.get("done"))
        question = f"{product['product']}'s distribution plan has no dates, and no record sets them (docs/DECISIONS.md:43). What date does each step have: {steps}?"
        one = store.ask({"fact_key": key, "question": question, "choices": [], "why": "The dates of a distribution plan (issue 92)", "decisions": [f"distribution/plans.json, {product['product']}"], "score": producer_store.SESSION_SCORE, "status": "open"}, producer.stamp())
        producer.journal([{"at": producer.stamp(), "kind": "question", "id": one, "product": product["product"], "question": question, "choices": []}])
        asked.append(one)
    return asked


def read(text):
    return json.loads(text)
